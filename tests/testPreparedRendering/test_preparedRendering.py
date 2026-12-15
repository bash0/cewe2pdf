"""Prepared rendering shares native pixels while isolating edited snapshots."""

from copy import deepcopy
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from unittest.mock import Mock, patch

from lxml import etree
import pymupdf
import pytest
from reportlab.pdfgen import canvas

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
from testutils import configureTestImportPaths
configureTestImportPaths(__file__)

from cewe2pdf import convertMcf
from conversion.conversionSetup import prepareConversion
from conversion.cewePageResolver import getFullCoverPage
from conversion.errors import ConversionError
from conversion.preparedRendering import PreparedAlbum
from decorations.passepartout import Passepartout


FRAMES = PROJECT_ROOT / 'tests/testClipartColorReplacement/test_clipart_colorreplacement.mcf'
INDEX = PROJECT_ROOT / 'tests/testIndex/test_index.mcf'
ALBUM = PROJECT_ROOT / 'tests/testEmptyPageOne/test_emptyPageOne.mcf'


@pytest.fixture(autouse=True)
def fixture_resource_directory(monkeypatch):
    # Portable fixture INIs use repository-relative resource paths. Restore
    # the host cwd afterwards, including when this file is run directly.
    monkeypatch.chdir(PROJECT_ROOT)


def pixels(pdf_bytes):
    with pymupdf.open(stream=pdf_bytes, filetype='pdf') as document:
        return [(tuple(page.rect), page.get_pixmap(dpi=96).samples) for page in document]


@pytest.mark.parametrize('double_pages', [False, True])
def test_in_memory_pages_match_normal_conversion_pixels(tmp_path, double_pages):
    output = tmp_path / 'normal.pdf'
    assert convertMcf(str(FRAMES), double_pages, [4], outputFileName=str(output))
    with PreparedAlbum(FRAMES) as album:
        result = album.render_pdf([4], keep_double_pages=double_pages)
    assert pixels(result.pdf_bytes) == pixels(output.read_bytes())
    assert len(result.page_labels) == 1


@pytest.mark.parametrize('fixture, page, element, attributes', [
    ('testPageNumbers/test_pagenumbers.mcf', 2, 'pagenumbering',
        {'margin': '52.5', 'verticalMargin': '60.5'}),
    ('testCalendar/a4p/a4p.mcf', 1, 'page/area/calendararea',
        {'fontsize_percentage': '20.5', 'fontsize_percentage_holiddays': '-50.5'}),
])
def test_decimal_commas_match_points(fixture, page, element, attributes):
    with PreparedAlbum(PROJECT_ROOT / 'tests' / fixture) as album:
        snapshot = deepcopy(album.setup.fotobook)
        targets = snapshot.findall(element)
        assert targets
        for target in targets:
            target.attrib.update(attributes)
        expected = album.render_pdf([page], root=snapshot)
        for target in targets:
            for name, value in attributes.items():
                target.set(name, value.replace('.', ','))
        for background in snapshot.findall('page/background[@rotation="0"]'):
            background.set('rotation', '0,0')
        actual = album.render_pdf([page], root=snapshot)
        assert pixels(actual.pdf_bytes) == pixels(expected.pdf_bytes)


def test_edited_snapshots_have_fresh_index_entries_and_prepare_only_once():
    with patch('conversion.preparedRendering.prepareConversion', wraps=prepareConversion) as prepare:
        with PreparedAlbum(INDEX) as album:
            original = etree.tostring(album.setup.fotobook)
            first = album.render_page(2)
            old_term = first.index_entries[2][0]
            snapshot = deepcopy(album.setup.fotobook)
            replaced = False
            for node in snapshot.findall('.//text'):
                if old_term in (node.text or ''):
                    node.text = node.text.replace(old_term, 'A changed heading')
                    replaced = True
            assert replaced
            changed = album.render_page(2, root=snapshot)
            again = album.render_page(2)
            assert changed.index_entries[2][0] == 'A changed heading'
            assert again.index_entries == first.index_entries
            assert first.index_entries[2][0] == old_term
            assert changed.index_configuration == first.index_configuration
            assert etree.tostring(album.setup.fotobook) == original
        assert prepare.call_count == 1


def test_catalogue_reused_but_each_render_owns_its_diagnostics():
    with patch.object(Passepartout, 'buildElementIdIndex', wraps=Passepartout.buildElementIdIndex) as build:
        with PreparedAlbum(FRAMES) as album:
            catalogue = album.passepartout_catalogue
            assert 127517 in catalogue
            catalogue.clear()  # Callers do not own the prepared resource dictionary.
            with album.rendering() as first:
                first.pdf(page_numbers=[4])
                first.state.unsupported_character_warnings.add(('example', 'font'))
            with album.rendering() as second:
                second.pdf(page_numbers=[4])
                assert second.state is not first.state
                assert not second.state.failed_pages and not second.state.unsupported_character_warnings
                assert second.state.passepartout_files is first.state.passepartout_files
        assert build.call_count == 1


def test_failed_render_cleans_up_and_does_not_poison_next_render(tmp_path, caplog):
    temporary = tmp_path / 'owned-image.tmp'
    visited = []

    def draw(*args, state, **_kwargs):
        visited.append(args[7])
        temporary.write_bytes(b'owned')
        state.temporary_files.append(str(temporary))
        if args[7] == 3:
            raise ValueError('unusable photo')
        args[9].drawString(10, 10, 'A complete page')

    with PreparedAlbum(ALBUM) as album:
        # CI's problem matcher mistakes the deliberate traceback for a build
        # error. Intercept only that traceback call; check the real error log below.
        with patch('conversion.pages.logging.exception') as traceback_log:
            with pytest.raises(ConversionError) as caught:
                album.render_pdf([2, 3], process_elements=draw)
        traceback_log.assert_called_once()
        assert visited == [2, 3] and not temporary.exists()
        failure, = caught.value.failed_pages
        assert (failure.page_number, failure.mcf_page_number) == (3, '3')
        assert caught.value.output_file_name is None
        assert 'unusable photo' in caplog.text
        assert len(album.render_page(2).page_labels) == 1


def test_resources_remain_anchored_after_host_changes_working_directory(tmp_path, monkeypatch):
    output = tmp_path / 'reference.pdf'
    assert convertMcf(str(FRAMES), False, [4], outputFileName=str(output))
    with PreparedAlbum(FRAMES) as album:
        monkeypatch.chdir(tmp_path)
        result = album.render_page(4)
    assert pixels(result.pdf_bytes) == pixels(output.read_bytes())


def test_caller_owned_canvas_keeps_images_until_save_then_releases_them(tmp_path):
    output = tmp_path / 'caller.pdf'
    with PreparedAlbum(FRAMES) as album:
        with album.rendering() as drawing:
            pdf = canvas.Canvas(str(output))
            drawing.draw_pages(pdf, [4])
            temporary = [Path(name) for name in drawing.state.temporary_files]
            assert temporary and all(path.exists() for path in temporary)
            pdf.save()
        assert all(not path.exists() for path in temporary)
        assert pixels(output.read_bytes()) == pixels(album.render_page(4).pdf_bytes)


def test_cover_faces_match_batch_and_empty_covers_can_still_be_previewed(tmp_path):
    output = tmp_path / 'covers.pdf'
    assert convertMcf(str(ALBUM), False, [0], outputFileName=str(output))
    reference = pixels(output.read_bytes())
    assert len(reference) == 2
    with PreparedAlbum(ALBUM) as album:
        for face, expected in zip(('front', 'back'), reference):
            assert pixels(album.render_page(face).pdf_bytes) == [expected]
        snapshot = deepcopy(album.setup.fotobook)
        selected_cover = getFullCoverPage(snapshot)
        for cover in snapshot.findall('page'):
            if cover.get('type', '').casefold() != 'fullcover':
                continue
            for area in cover.findall('area'):
                cover.remove(area)
        for face in ('front', 'back'):
            result = album.render_page(face, root=snapshot, cover=selected_cover)
            assert len(pixels(result.pdf_bytes)) == 1
            assert len(result.page_labels) == 1


def test_mcfx_extraction_outlives_page_jobs_and_closes_with_prepared_album(tmp_path):
    archive = PROJECT_ROOT / 'tests/testMcfxExtraction/testMcfxExtraction.mcfx'
    create_temporary = tempfile.TemporaryDirectory

    def private_extraction():
        return create_temporary(dir=tmp_path)

    with patch('mcfx.tempfile.TemporaryDirectory', side_effect=private_extraction):
        with PreparedAlbum(archive) as album:
            document = Path(album.setup.mcf_xml_name)
            first = album.render_page(2)
            assert document.exists()
            second = album.render_page(2)
            assert pixels(first.pdf_bytes) == pixels(second.pdf_bytes)
        assert not document.exists()
    assert len(pixels(first.pdf_bytes)) == 1  # Bytes are independent of extraction lifetime.


def test_lifetime_guards_and_snapshot_validation():
    album = PreparedAlbum(ALBUM)
    with album:
        with album.rendering() as drawing:
            with pytest.raises(RuntimeError, match='already active'):
                album.render_page(2)
            with pytest.raises(RuntimeError, match='active rendering'):
                album.close()
        with pytest.raises(RuntimeError, match='closed'):
            drawing.draw_page(Mock(), 2)
        wrong_product = deepcopy(album.setup.fotobook)
        wrong_product.set('productname', 'MEM3')
        with pytest.raises(ValueError, match='product type'):
            album.render_page(2, root=wrong_product)
        assert len(album.render_page(2).page_labels) == 1
    album.close()
    with pytest.raises(RuntimeError, match='closed'):
        album.render_page(2)


def test_image_format_registration_does_not_require_importing_cli():
    pytest.importorskip('pillow_heif')
    script = ('import sys; from PIL import Image; '
        'from conversion.preparedRendering import PreparedAlbum; '
        f'album = PreparedAlbum({str(ALBUM)!r}); '
        'assert "cewe2pdf" not in sys.modules; assert "HEIF" in Image.OPEN; album.close()')
    result = subprocess.run([sys.executable, '-c', script], cwd=PROJECT_ROOT,
        capture_output=True, text=True, encoding='utf-8', errors='replace', check=False,
        env=dict(os.environ, PYTHONIOENCODING='utf-8'))
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-q', *sys.argv[1:]]))
