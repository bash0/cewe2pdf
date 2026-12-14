"""Render encoded photo filenames and explicitly configured video QR codes."""

import configparser
from datetime import datetime
from io import BytesIO
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import cv2
from lxml import etree
import numpy
import pymupdf
from pikepdf import Pdf
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.styles import ParagraphStyle

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from testutils import configureTestImportPaths

configureTestImportPaths(__file__)

from compare_pdf import ComparePDF, ShowDiffsStyle
from cewe2pdf import convertMcf
from images.areas import _resolveImagePath
from images.qrcodes import drawVideoQrCode, loadQrCodeLinks, loadVideoOriginalNames
from texts.outlines import TextEffectsParagraph
from texts.shadows import drawTextShadow
from testutils import getLatestResultFile


VIDEO_URL = 'https://example.invalid/video-377?name=film%20test'


def tryToBuildBook(inputFile, outputFile, latestResultFile, expectedPages):
    if os.path.exists(outputFile):
        os.remove(outputFile)
    convertMcf(str(inputFile), keepDoublePages=False, outputFileName=str(outputFile))
    assert Path(outputFile).exists()

    with Pdf.open(outputFile) as renderedPdf:
        assert len(renderedPdf.pages) == expectedPages
        # Identify the issue-378 photo rather than accepting the video strip
        # as proof that the filename containing '#' has been resolved.
        images = renderedPdf.pages[2].get_images().values()
        assert any((image.Width, image.Height) == (808, 364) for image in images), 'Photograph omitted'

    with pymupdf.open(outputFile) as renderedPdf:
        highlightedPage = renderedPdf[4]
        assert 'highlighted span text' in highlightedPage.get_text()
        assert 'Full paragraph with a light green background.' in highlightedPage.get_text()
        backgrounds = highlightedPage.get_drawings()

        def rectanglesOfColor(rgb):
            return [drawing['rect'] for drawing in backgrounds if drawing['fill'] is not None
                and all(abs(actual - expected / 255) < 0.001 for actual, expected in zip(drawing['fill'], rgb))]

        yellow = rectanglesOfColor((255, 224, 102))
        green = rectanglesOfColor((178, 242, 187))
        assert yellow and green, 'HTML text backgrounds omitted'
        assert max(rect.width for rect in green) > 2 * max(rect.width for rect in yellow)
        assert min(rect.y0 for rect in green) > highlightedPage.search_for('Normal text')[0].y1
        # The highlight must stop before the following normal words.
        followingText = highlightedPage.search_for('and more normal')[0]
        assert all(rect.x1 <= followingText.x0 for rect in yellow)

        videoLinks = [(page, link) for page in renderedPdf for link in page.get_links()
            if link.get('uri') == VIDEO_URL]
        assert len(videoLinks) == 1
        page, link = videoLinks[0]
        assert abs(link['from'].width - 15 * 72 / 25.4) < 0.01
        # Decode the rendered code as well as checking the annotation: a link
        # alone would not prove that the printed PDF contains a usable QR code.
        pixels = page.get_pixmap(matrix=pymupdf.Matrix(6, 6), clip=link['from'])
        image = cv2.imdecode(numpy.frombuffer(pixels.tobytes('png'), dtype=numpy.uint8), cv2.IMREAD_COLOR)
        decoded, _points, _straight = cv2.QRCodeDetector().detectAndDecode(image)
        assert decoded == VIDEO_URL

    if latestResultFile is not None:
        comparison = ComparePDF([outputFile, latestResultFile], ShowDiffsStyle.Nothing)
        try:
            assert comparison.compare(), 'Pixel comparison failed'
        finally:
            comparison.cleanup()
    else:
        print('No approved result PDF to compare with')


def test_378plus(main=False):
    folder = 'test378plus'
    album = 'test378plus'
    inputFile = PROJECT_ROOT / 'tests' / folder / f'{album}.mcf'
    suffix = '' if main else f'.{datetime.today():%Y%m%d}S'
    outputFile = PROJECT_ROOT / 'tests' / folder / f'{album}.mcf{suffix}.pdf'
    latestResultFile = getLatestResultFile(folder, '*S.pdf')

    tryToBuildBook(inputFile, outputFile, latestResultFile, expectedPages=28)


def test_literal_filename_takes_priority(tmp_path):
    """Decode only as a fallback, and leave percent sequences in parent paths alone."""
    albumFolder = tmp_path / 'album%23'
    albumFolder.mkdir()
    decodedFile = albumFolder / 'photo#12.jpg'
    decodedFile.touch()
    filename = 'safecontainer:/photo%2312.jpg'
    assert _resolveImagePath(filename, '', albumFolder) == str(decodedFile)
    literalFile = albumFolder / 'photo%2312.jpg'
    literalFile.touch()
    assert _resolveImagePath(filename, '', albumFolder) == str(literalFile)


def test_video_name_matching(caplog):
    """Ambiguous original names need the stored name; stray entries are reported."""
    book = etree.fromstring(b'''<fotobook>
        <page><area areatype="qrcodearea" filename="safecontainer:/one.mp4"/>
              <area areatype="qrcodearea" filename="safecontainer:/two.mp4"/></page>
        <fotoRelationships>
            <foto id="file:///old/film.mp4"><foto id="safecontainer:/one.mp4"/></foto>
            <foto id="file:///new/film.mp4"><foto id="safecontainer:/two.mp4"/></foto>
        </fotoRelationships></fotobook>''')
    config = configparser.ConfigParser()
    config.read_string(f'[QRCODES]\nfilm.mp4 = {VIDEO_URL}\none.mp4 = {VIDEO_URL}\n'
        f'typo.mp4 = {VIDEO_URL}\ntwo.mp4 = not a URL\n')
    assert loadQrCodeLinks(config, book) == {'one.mp4': VIDEO_URL}
    assert 'matches multiple videos' in caplog.text
    assert 'matches no video' in caplog.text
    assert 'expected an absolute HTTP or HTTPS URL' in caplog.text


def test_video_qr_placement_and_missing_warning(caplog):
    """Report missing links and honour rotated placement for configured codes."""
    area = etree.fromstring(b'<area filename="safecontainer:/film.mp4"/>')
    context = SimpleNamespace(qr_code_links={}, qr_video_names={})
    drawVideoQrCode(area, None, (0, 0), (150, 150), 3, context)
    assert 'Page 3' in caplog.text
    assert 'film.mp4' in caplog.text
    assert 'no link configured in [QRCODES]' in caplog.text

    # Use the actual fixture relationships, with no [QRCODES] section. Names
    # must be available independently of the optional URL configuration.
    book = etree.parse(str(PROJECT_ROOT / 'tests/test378plus/test378plus.mcf')).getroot()
    videoArea = book.find('.//area[@areatype="qrcodearea"]')
    context.qr_video_names = loadVideoOriginalNames(book)
    caplog.clear()
    drawVideoQrCode(videoArea, None, (0, 0), (150, 150), 3, context)
    original = book.find('fotoRelationships/foto').get('id')
    assert original in caplog.text
    assert 'safecontainer:/' not in caplog.text

    # A rotated placement exercises both the visible vector code and its link.
    area.append(etree.Element('position', rotation='30'))
    output = BytesIO()
    canvas = Canvas(output, pagesize=(200, 200))
    drawVideoQrCode(area, canvas, (100, 100), (150, 150), 3,
        SimpleNamespace(qr_code_links={'film.mp4': VIDEO_URL}, qr_video_names={}, mcf_to_reportlab=72 / 254))
    canvas.save()
    with pymupdf.open(stream=output.getvalue(), filetype='pdf') as document:
        link = document[0].get_links()[0]
        assert link['uri'] == VIDEO_URL
        assert link['from'].width > 150 * 72 / 254
        assert abs((link['from'].x0 + link['from'].x1) / 2 - 100) < 0.01


def test_text_highlights_do_not_change_glyph_shadow():
    """Background rectangles must not turn a text shadow into a solid panel."""
    area = etree.fromstring(b'<area><decoration><shadow shadowEnabled="1"/></decoration></area>')
    context = SimpleNamespace(image_resolution=72)
    masks = []
    for highlighted in (False, True):
        style = ParagraphStyle('shadow', fontName='Helvetica', fontSize=10, leading=12,
            backColor='#b2f2bb' if highlighted else None)
        markup = '<font backcolor="#ffe066">highlight</font> rest' if highlighted else 'highlight rest'
        paragraph = TextEffectsParagraph(markup, style)
        paragraph.wrap(100, 60)  # Exercise already-built ReportLab fragment caches.
        with patch('texts.shadows.processDecorationShadow') as engine:
            drawTextShadow([paragraph], 100, 60, 0, 0, 0, 0,
                area, 60, 100, 0, None, context, None)
        masks.append(engine.call_args.kwargs['im'].getchannel('A'))
    assert masks[0].getbbox() is not None
    assert masks[0].tobytes() == masks[1].tobytes()


if __name__ == '__main__':
    test_378plus(main=True)
