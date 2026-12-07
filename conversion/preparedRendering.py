"""Prepare CEWE resources once and render independent document snapshots.

PDF creation stays in the converter. Rasterisation, UI scheduling and persistent
preview caches belong to the application using this interface.
"""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from io import BytesIO
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from conversion.ceweInfo import PdfProductStyle, ProductInfo
from conversion.cewePageResolver import getFullCoverPage
from conversion.cleanup import cleanUpTemporaryFiles
from conversion.conversionSetup import prepareConversion
from conversion.conversionState import ConversionState
from conversion.errors import ConversionError, PageFailure, raiseForPageFailures
from conversion.pageElements import processElements
from conversion.pageLabels import PdfPageLabel
from conversion.pageNumbering import PageNumberingInfo
from conversion.pageSelection import PageSelection, validatePageSelection
from conversion.pages import parseInputPage, processPages
from conversion.pageTypes import PageProcessingType
from conversion.renderContext import RenderContext
from decorations.passepartout import Passepartout
from indexing.albumindex import AlbumIndex
from images.utils import registerOptionalImageFormats


@dataclass(frozen=True)
class RenderedPdf:
    """PDF bytes and detached metadata; dictionaries belong to the caller."""

    pdf_bytes: bytes
    page_labels: tuple[PdfPageLabel, ...]
    index_entries: dict[int, list[str]]
    index_configuration: dict


class PreparedAlbum:
    """Own fixed fonts/resources and extracted MCFX data until explicitly closed.

    Use as a context manager, or call close(). One render may be active at a
    time. Configuration/resources are fixed: prepare another instance when they
    change. Optional state adopts a batch session's existing preparation state.
    """

    def __init__(
        self, album_name, *, mcfx_tmp_dir=None, app_data_dir=None,
        automatic_windows=False, state=None
    ):
        self.album_name = str(Path(album_name).resolve())
        self._resources = state if state is not None else ConversionState()
        self._active = False
        self.closed = False
        try:
            registerOptionalImageFormats()
            self.setup = prepareConversion(self.album_name, mcfx_tmp_dir, app_data_dir,
                self._resources, automatic_windows)
            self._anchorResourcePaths()
            self.context = RenderContext.from_setup(self.setup)
        except Exception:
            cleanUpTemporaryFiles(self._resources.temporary_files, self._resources.unpacked_folder)
            raise

    def _anchorResourcePaths(self):
        # Discovery follows existing cwd/album INI precedence. Once prepared,
        # changing the host's cwd must not redirect a later resource lookup.
        for name in ('background_locations', 'clipart_paths', 'passepartout_folders'):
            setattr(self.setup, name, tuple(str(Path(path).resolve()) for path in getattr(self.setup, name)))
        for mapping in (self.setup.clipart_files, self.setup.available_fonts):
            for key, path in mapping.items():
                mapping[key] = str(Path(path).resolve())

    def __enter__(self):
        self._ensureOpen()
        return self

    def __exit__(self, *_exception):
        self.close()

    def _ensureOpen(self):
        if self.closed:
            raise RuntimeError('The prepared album is closed.')

    def close(self):
        """Release owned preparation files; caller-provided extraction folders remain."""
        if not self.closed:
            if self._active:
                raise RuntimeError('Finish the active rendering operation before closing the album.')
            cleanUpTemporaryFiles(self._resources.temporary_files, self._resources.unpacked_folder)
            self._resources.unpacked_folder = None
            self.closed = True

    @property
    def passepartout_catalogue(self):
        """Return a detached catalogue, building it only when first needed."""
        self._ensureOpen()
        if self._resources.passepartout_files is None:
            self._resources.passepartout_files = Passepartout.buildElementIdIndex(self.setup.passepartout_folders)
        return dict(self._resources.passepartout_files)

    def _newState(self):
        resources = self._resources
        return ConversionState(
            missing_font_substitutions=dict(resources.missing_font_substitutions),
            character_replacements=dict(resources.character_replacements),
            character_font_overrides=dict(resources.character_font_overrides),
            show_all_unsupported_characters=resources.show_all_unsupported_characters,
            font_suggestion_provider=resources.font_suggestion_provider,
            font_character_maps=resources.font_character_maps,
            passepartout_files=resources.passepartout_files)

    @contextmanager
    def rendering(
        self, *, root=None, source_directory=None, keep_double_pages=False,
        context=None, output_file_name=None, state=None, process_elements=None
    ):
        """Own one drawing operation and its temporary files through PDF saving.

        root is an lxml fotobook snapshot; source_directory resolves its media.
        Neither is modified. Normal callers omit state and process_elements;
        batch conversion can supply its existing state and area callback.
        """
        self._ensureOpen()
        if self._active:
            raise RuntimeError('A rendering operation is already active for this album.')
        self._active = True
        drawingState = state if state is not None else self._newState()
        drawingState.output_file_name = str(output_file_name or (self.album_name + '.pdf'))
        rendering = None
        try:
            rendering = PreparedRender(self, drawingState, root, source_directory,
                keep_double_pages, context or self.context, process_elements or processElements)
            yield rendering
        finally:
            if rendering is not None:
                rendering.closed = True
            self._resources.passepartout_files = drawingState.passepartout_files
            try:
                cleanUpTemporaryFiles(drawingState.temporary_files, None)
            finally:
                self._active = False

    def render_pdf(self, page_numbers=None, **render_options):
        """Render selected pages to bytes without final album index/link merging."""
        with self.rendering(**render_options) as rendering:
            return rendering.pdf(page_numbers=page_numbers)

    def render_page(self, page_number, *, cover=None, **render_options):
        """Render one physical page, or 'front'/'back', including empty covers."""
        if render_options.get('keep_double_pages'):
            raise ValueError('Use render_pdf for double-page output.')
        with self.rendering(**render_options) as rendering:
            return rendering.pdf(page_number=page_number, cover=cover)


class PreparedRender:  # pylint: disable=too-many-instance-attributes
    """One snapshot's mutable drawing state, index and page interpretation.

    Created by PreparedAlbum.rendering(), not directly by applications. Save a
    caller-owned canvas before leaving that context so temporary images stay live.
    """

    def __init__(
        self, prepared, state, root, source_directory, keep_double_pages,
        context, process_elements
    ):  # pylint: disable=too-many-arguments
        self.setup = prepared.setup
        self.closed = False
        self.root = self.setup.fotobook if root is None else root
        if self.root.tag != 'fotobook':
            raise ValueError('The rendering snapshot must have a fotobook root.')
        self.product_style = ProductInfo.pdfStyleFromMcf(self.root)
        if self.product_style != self.setup.product_style:
            raise ValueError('Prepare another album when changing the product type.')
        if keep_double_pages and self.product_style == PdfProductStyle.AlbumSingleSide:
            self.product_style = PdfProductStyle.AlbumDoubleSide
        self.source_directory = str(Path(source_directory or self.setup.mcf_base_folder).resolve())
        self.state = state
        self.context = context
        self.process_elements = process_elements
        self.page_size = ProductInfo.ceweFormats.get(self.root.get('productname'), A4)
        article = self.root.find('articleConfig')
        if article is None:
            raise ConversionError('This album has no articleConfig. Open it in the CEWE editor '
                'and save before retrying the pdf conversion.')
        self.page_count = (int(article.get('normalpages')) + 2 if ProductInfo.isAlbumProduct(self.product_style)
            else int(article.get('totalpages')))
        configuration = self.setup.configuration
        self.index = AlbumIndex(configuration['INDEX'] if configuration.has_section('INDEX') else None)
        self.page_labels = []

    @property
    def index_configuration(self):
        """Return recognition settings using the same vocabulary as preview reports."""
        return {'configured': self.setup.configuration.has_section('INDEX'),
            'enabled': self.index.indexing, 'definitions': list(getattr(self.index, 'indexEntryDefs', [])),
            'title': getattr(self.index, 'outlineTitle', 'Contents')}

    def _callback(self):
        setup = self.setup
        return partial(self.process_elements, state=self.state, albumIndex=self.index,
            calendarSchemas=setup.calendar_schemas, calendarLayouts=setup.calendar_layouts,
            calendarEntries=setup.calendar_entries, calendarNames=setup.calendar_names,
            calendarEventImageFolders=setup.calendar_event_image_folders)

    def _ensureOpen(self):
        if self.closed:
            raise RuntimeError('The rendering operation is closed.')

    def _numbering(self, pdf):
        element = self.root.find('pagenumbering')
        if element is None or int(element.get('position')) == 0:
            return None
        return PageNumberingInfo(element, pdf, self.setup.available_fonts, self.state)

    def draw_pages(self, pdf, page_numbers=None, *, allow_partial=False):
        """Draw in native order; only batch saving should opt into partial output."""
        self._ensureOpen()
        selection = PageSelection.from_value(page_numbers)
        validatePageSelection(selection, self.product_style, self.page_count)
        labels = processPages(self.root, self.source_directory, self.root.get('imagedir'),
            self.product_style, pdf, self.page_count, selection, self.setup.available_fonts,
            self.setup.background_locations, self.state, self.context, self._numbering(pdf), self._callback())
        self.page_labels.extend(labels)
        if not allow_partial:
            raiseForPageFailures(self.state.failed_pages)
            if not labels:
                raise ConversionError('No requested PDF pages were rendered.')
        return labels

    def draw_page(self, pdf, page_number, *, cover=None):
        """Draw an explicit physical face, independently of batch cover selection."""
        self._ensureOpen()
        if page_number not in ('front', 'back'):
            if cover is not None:
                raise ValueError('A cover element can only be supplied for front or back.')
            labels = self.draw_pages(pdf, [page_number])
            if len(labels) != 1:
                raise ConversionError('Preview did not complete exactly one requested page.')
            return labels
        if self.product_style != PdfProductStyle.AlbumSingleSide:
            raise ValueError('Front/back face requests require a single-sided album.')
        coverPage = getFullCoverPage(self.root, include_empty=True) if cover is None else cover
        if coverPage is None:
            raise ValueError('No unambiguous cover record; supply the selected cover element.')
        if coverPage.get('type', '').casefold() != 'fullcover' or coverPage.getroottree().getroot() is not self.root:
            raise ValueError('The cover element must belong to this rendering snapshot.')
        front = page_number == 'front'
        number = 0 if front else self.page_count - 1
        try:
            parseInputPage(self.root, self.source_directory, self.setup.background_locations,
                self.root.get('imagedir'), pdf, coverPage, number, self.page_count,
                PageProcessingType.Cover, self.product_style, front, self.state,
                self.setup.available_fonts, False, self.context, self._callback())
            pdf.showPage()
        except Exception as error:  # pylint: disable=broad-exception-caught
            self.state.failed_pages.append(PageFailure(number, coverPage.get('pagenr'),
                str(PageProcessingType.Cover), type(error).__name__, str(error)))
            raiseForPageFailures(self.state.failed_pages)
        labels = [PdfPageLabel(prefix='Front cover' if front else 'Back cover')]
        self.page_labels.extend(labels)
        return labels

    def pdf(self, *, page_numbers=None, page_number=None, cover=None):
        """Save before context cleanup; return only a complete in-memory result."""
        with BytesIO() as buffer:
            pdf = canvas.Canvas(buffer, pagesize=self.page_size)
            pdf.setTitle(self.setup.pdf_title)
            if self.setup.pdf_author:
                pdf.setAuthor(self.setup.pdf_author)
            if page_number is None:
                self.draw_pages(pdf, page_numbers)
            else:
                self.draw_page(pdf, page_number, cover=cover)
            try:
                pdf.save()
            except Exception as error:  # pylint: disable=broad-exception-caught
                raise ConversionError(f'Could not save the in-memory PDF: {error}') from error
            return RenderedPdf(buffer.getvalue(), tuple(self.page_labels),
                deepcopy(self.index.indexEntries), self.index_configuration)
