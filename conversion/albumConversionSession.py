"""Managed lifetime of one CEWE album-to-PDF conversion."""

# A session coordinates the whole conversion and therefore naturally carries
# more construction data than a small rendering helper.  Keeping this data in
# one named object makes the ownership and cleanup boundary explicit.
# pylint: disable=too-many-arguments,too-many-instance-attributes

from functools import partial
import gc
import logging
import os
import sys

import reportlab.lib.pagesizes
from reportlab.pdfgen import canvas
import pymupdf

from indexing.albumindex import AlbumIndex
from conversion.ceweInfo import ProductInfo, CeweInfo, PdfProductStyle
from conversion.conversionSetup import prepareConversion
from conversion.conversionState import ConversionState
from conversion.errors import ConversionError
from conversion.pageSelection import PageSelection
from conversion.pageNumbering import PageNumberingInfo
from conversion.pageLabels import pageLabelDefinitions
from conversion.pages import processPages
from conversion.renderContext import RenderContext
from infrastructure.extraLoggers import (
    ConversionMessageCounters, configlogger, mustsee, page_rendering)
from infrastructure.versionInfo import logVersionInformation
from texts.links import addWebLinksToPdf, getAlbumTextUrls


class AlbumConversionSession:
    """Own one conversion's resources from validation through cleanup.

    Use this as a context manager.  :meth:`render` creates and saves the PDF;
    leaving the context releases temporary images and unpacked MCFX data even
    when the conversion exits early.
    """

    def __init__(self, albumName, keepDoublePages, pageNumbers, mcfxTmpDir,
                 appDataDir, outputFileName, mcfToReportlab, imageQuality,
                 pilAntialias, automaticWindows=False):
        self.album_name = albumName
        self.keep_double_pages = keepDoublePages
        self.page_numbers = PageSelection.from_value(pageNumbers)
        self.mcfx_tmp_dir = mcfxTmpDir
        self.app_data_dir = appDataDir
        self.output_file_name = outputFileName
        self.mcf_to_reportlab = mcfToReportlab
        self.image_quality = imageQuality
        self.pil_antialias = pilAntialias
        self.automatic_windows = automaticWindows
        self.automatic_log_file_name = None
        self.automatic_log_handler = None
        self.automatic_loggers = []

        self.state = ConversionState()
        self.state.message_counters = ConversionMessageCounters()
        self.setup = None

    def __enter__(self):
        try:
            self._startAutomaticLog()
            logVersionInformation()
            if self.output_file_name is None:
                self.output_file_name = CeweInfo.getOutputFileName(self.album_name)
            CeweInfo.ensureAcceptableOutputFile(self.output_file_name)
            self.state.output_file_name = self.output_file_name
        except Exception:
            # Python does not call __exit__ when __enter__ itself fails.
            self.__exit__(*sys.exc_info())
            raise
        return self

    def __exit__(self, exceptionType, exceptionValue, traceback):
        """Report diagnostics and release files owned by this session."""
        if exceptionValue is not None and self.automatic_log_handler is not None:
            # The CLI catches this exception after the context has closed.
            # Record its cause while the Explorer log is still attached.
            logging.error(f'Conversion failed: {exceptionValue}')
        objectsCollected = gc.collect()
        logging.info(f'GC collected objects : {objectsCollected}')

        messageCounters = self.state.message_counters
        if messageCounters is not None:
            messageCounters.print_summary()
            messageCounters.close()

        unpackedFolder = self.state.unpacked_folder
        try:
            cleanUpTemporaryFiles(self.state.temporary_files, unpackedFolder)
        finally:
            self._closeAutomaticLog()
        return False

    def _startAutomaticLog(self):
        """Write Explorer-run diagnostics beside the album, if possible."""
        if not self.automatic_windows:
            return
        self.automatic_log_file_name = self.album_name + '.log'
        try:
            self.automatic_log_handler = logging.FileHandler(
                self.automatic_log_file_name, mode='w', encoding='utf-8')
        except OSError as exception:
            logging.warning(
                f'Could not create automatic conversion log '
                f'{self.automatic_log_file_name}: {exception}')
            self.automatic_log_file_name = None
            return

        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%H:%M:%S')
        self.automatic_log_handler.setFormatter(formatter)

        # The normal YAML configuration deliberately prevents the specialised
        # configuration and must-see loggers propagating to root.  Attach the
        # file handler to those loggers as well.  The frozen EXE normally has
        # no YAML file, in which case they *do* propagate: root already records
        # them, and adding the same handler again would duplicate every line.
        rootLogger = logging.getLogger()
        self.automatic_loggers = [rootLogger]
        for logger in (configlogger, mustsee, page_rendering):
            if not logger.propagate:
                self.automatic_loggers.append(logger)
        for logger in self.automatic_loggers:
            logger.addHandler(self.automatic_log_handler)
        logging.info(f'Writing automatic conversion log to: {self.automatic_log_file_name}')

    def _closeAutomaticLog(self):
        """Detach and close the optional Explorer-run log file."""
        if self.automatic_log_handler is None:
            return
        for logger in self.automatic_loggers:
            logger.removeHandler(self.automatic_log_handler)
        self.automatic_log_handler.close()
        self.automatic_log_handler = None
        self.automatic_loggers = []

    def render(self, processElements):  # noqa: C901
        """Prepare the album, render its pages, and save its primary PDF."""
        self.setup = prepareConversion(
            self.album_name, self.mcfx_tmp_dir, self.app_data_dir, self.state,
            self.automatic_windows)
        albumIndex = self._createAlbumIndex()

        articleConfigElement = self.setup.fotobook.find('articleConfig')
        if articleConfigElement is None:
            raise ConversionError(
                f'{self.album_name} is an old version. Open it in the album editor '
                'and save before retrying the pdf conversion.')

        pageSize, productStyle = self._getProductDetails()
        pageCount = self._getPageCount(articleConfigElement, productStyle)
        if not self._validatePageSelection(productStyle, pageCount):
            return False
        imageFolder = self.setup.fotobook.get('imagedir')
        renderContext = RenderContext(
            self.mcf_to_reportlab, self.setup.image_resolution, self.image_quality,
            self.setup.background_resolution, self.pil_antialias,
            self.setup.default_config_section, self.setup.clipart_files,
            self.setup.clipart_paths, self.setup.passepartout_folders,
            self.setup.line_scales, self.setup.geo_links_enabled,
            self.setup.geo_link_hotspot_size_mm,
            self.setup.geo_link_url_template)

        pdf = canvas.Canvas(self.output_file_name, pagesize=pageSize)
        pdf.setTitle(self.setup.pdf_title)
        if self.setup.pdf_author:
            pdf.setAuthor(self.setup.pdf_author)
        pageNumberingInfo = self._createPageNumberingInfo(pdf)
        processElementsForAlbum = partial(
            processElements, state=self.state, albumIndex=albumIndex,
            calendarSchemas=self.setup.calendar_schemas,
            calendarLayouts=self.setup.calendar_layouts,
            calendarEntries=self.setup.calendar_entries,
            calendarNames=self.setup.calendar_names,
            calendarEventImageFolders=self.setup.calendar_event_image_folders)

        self._reportPartialPageSelection(productStyle, pageCount)
        outputPageLabels = processPages(
            self.setup.fotobook, self.setup.mcf_base_folder, imageFolder,
            productStyle, pdf, pageCount, self.page_numbers,
            self.setup.available_fonts, self.setup.background_locations, self.state,
            renderContext, pageNumberingInfo, processElementsForAlbum)

        try:
            pdf.save()
        except Exception as exception:  # pylint: disable=broad-exception-caught
            raise ConversionError(
                f'Could not save the output file {self.output_file_name}: {exception}',
                failed_pages=self.state.failed_pages) from exception

        if self.state.failed_pages:
            failedNumbers = ', '.join(str(number) for number in sorted({
                failure.page_number for failure in self.state.failed_pages}))
            # Index destinations and page labels cannot be trusted after page
            # failures. Retain the saved PDF without that final processing.
            raise ConversionError(
                f'Conversion incomplete: rendering failed on page(s) {failedNumbers}. '
                f'A best-effort PDF was saved to {self.output_file_name}; '
                'it may contain missing or partially drawn pages.',
                failed_pages=self.state.failed_pages, output_file_name=self.output_file_name)

        try:
            self._createIndexOutput(albumIndex, pageSize)
            self._addWebLinks()
            self._addPdfPageLabels(outputPageLabels)
        except Exception as exception:  # pylint: disable=broad-exception-caught
            raise ConversionError(
                f'PDF was saved to {self.output_file_name}, but final processing failed: {exception}',
                output_file_name=self.output_file_name) from exception
        if productStyle == PdfProductStyle.MemoryCard:
            print()
            print('Use Adobe Acrobat to print the memory cards. Set custom pages per sheet, 4 wide x 6 down')
            print(' and print two copies!')
        return True

    def _createAlbumIndex(self):
        if self.setup.configuration is None:
            return AlbumIndex(None)
        try:
            return AlbumIndex(self.setup.configuration['INDEX'])
        except KeyError:
            return AlbumIndex(None)

    def _getProductDetails(self):
        pageSize = reportlab.lib.pagesizes.A4
        productName = self.setup.fotobook.get('productname')
        if productName in ProductInfo.ceweFormats:
            pageSize = ProductInfo.ceweFormats[productName]
        productStyle = self.setup.product_style
        if self.keep_double_pages:
            if productStyle == PdfProductStyle.AlbumSingleSide:
                productStyle = PdfProductStyle.AlbumDoubleSide
            elif productStyle == PdfProductStyle.MemoryCard:
                logging.warning('keepdoublepages option is irrelevant and ignored for a memory card product')
        ProductInfo.reportMcfProduct(self.setup.fotobook, productStyle)
        return pageSize, productStyle

    @staticmethod
    def _getPageCount(articleConfigElement, productStyle):
        if ProductInfo.isAlbumProduct(productStyle):
            # Albums record only usable inside pages in normalpages. The two
            # outer covers make the corresponding single-sided PDF page count.
            return int(articleConfigElement.get('normalpages')) + 2
        # Photo Pairs records each card as a real MCF page; it has neither
        # covers nor two-page bundles, so do not apply the album +2 rule.
        return int(articleConfigElement.get('totalpages'))

    def _validatePageSelection(self, productStyle, pageCount):
        """Reject a user page selection which cannot name a visible page."""
        selection = self.page_numbers
        if selection is None:
            return True
        if selection.include_cover and productStyle == PdfProductStyle.MemoryCard:
            logging.error('This Photo Pairs product has no outer cover; omit cover from --pages.')
            return False

        finalContentPage = self._finalContentPage(productStyle, pageCount)
        invalidPages = sorted(
            number for number in selection.page_numbers
            if number > finalContentPage)
        if invalidPages:
            numbers = ', '.join(str(number) for number in invalidPages)
            logging.error(
                'Selected page number(s) %s are outside this product\'s '
                'content-page range 1-%d.', numbers, finalContentPage)
            return False
        return True

    def _reportPartialPageSelection(self, productStyle, pageCount):
        """Report a requested subset immediately before page rendering begins."""
        selection = self.page_numbers
        if selection is None:
            return
        finalContentPage = self._finalContentPage(productStyle, pageCount)
        includesEveryContentPage = selection.page_numbers == frozenset(
            range(1, finalContentPage + 1))
        hasEveryOutputPage = (includesEveryContentPage and
                              (productStyle == PdfProductStyle.MemoryCard or
                               selection.include_cover))
        if not hasEveryOutputPage:
            mustsee.info(f'Processing selected pages: {selection.describe()}.')

    @staticmethod
    def _finalContentPage(productStyle, pageCount):
        if ProductInfo.isAlbumProduct(productStyle):
            return pageCount - 2
        if productStyle == PdfProductStyle.Calendar:
            return pageCount - 1
        return pageCount

    def _createPageNumberingInfo(self, pdf):
        pageNumberElement = self.setup.fotobook.find('pagenumbering')
        if pageNumberElement is None or int(pageNumberElement.get('position')) == 0:
            return None
        return PageNumberingInfo(
            pageNumberElement, pdf, self.setup.available_fonts, self.state)

    def _createIndexOutput(self, albumIndex, pageSize):
        if not albumIndex.indexing:
            return
        albumIndex.AddPdfOutline(self.output_file_name)
        if not albumIndex.visibleIndex:
            return
        indexPdfFileName = albumIndex.SaveIndexPdf(
            self.output_file_name, self.setup.album_title, pageSize)
        indexPngFileNames = albumIndex.SaveIndexPngs(indexPdfFileName)
        albumIndex.MergeAlbumAndIndexPngs(self.output_file_name, indexPngFileNames)
        if albumIndex.deleteIndexPdf and os.path.exists(indexPdfFileName):
            os.remove(indexPdfFileName)
        if albumIndex.deleteIndexPng:
            for indexPngFileName in indexPngFileNames:
                if os.path.exists(indexPngFileName):
                    os.remove(indexPngFileName)

    def _addPdfPageLabels(self, outputPageLabels):
        """Store CEWE-aware page labels for PDF readers' page navigation."""
        if not outputPageLabels:
            return
        renderedPdf = pymupdf.open(self.output_file_name)
        try:
            if len(renderedPdf) != len(outputPageLabels):
                logging.warning(
                    'Cannot set PDF page labels: rendered %d pages but recorded %d.',
                    len(renderedPdf), len(outputPageLabels))
                return
            renderedPdf.set_page_labels(pageLabelDefinitions(outputPageLabels))
            renderedPdf.save(self.output_file_name, incremental=True, encryption=0)
        finally:
            renderedPdf.close()

    def _addWebLinks(self):
        """Make literal MCF web addresses interactive after text layout."""
        if self.setup is not None:
            addWebLinksToPdf(self.output_file_name, getAlbumTextUrls(self.setup.fotobook))


def cleanUpTemporaryFiles(fileList, unpackedFolder):
    """Remove temporary images and unpacked MCFX data owned by a session."""
    for temporaryFileName in fileList:
        if os.path.exists(temporaryFileName):
            os.remove(temporaryFileName)
    if unpackedFolder is not None:
        unpackedFolder.cleanup()
