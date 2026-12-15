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
from reportlab.lib.colors import HexColor
from reportlab.pdfbase.pdfmetrics import getAscentDescent
from reportlab.platypus import Paragraph

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from testutils import configureTestImportPaths

configureTestImportPaths(__file__)

from compare_pdf import ComparePDF, ShowDiffsStyle
from cewe2pdf import convertMcf
from images.areas import _resolveImagePath
from images.qrcodes import drawVideoQrCode, loadQrCodeLinks, loadVideoOriginalNames
from texts.outlines import TextEffectsParagraph
from texts.backgrounds import HTML_HIGHLIGHT_HEIGHT_SCALE, setParagraphHighlightLimits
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
    area.append(etree.Element('position', rotation='30,0'))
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


def test_highlight_metrics_preserve_wrapped_mixed_size_text():
    """Only rectangles change; check their bounds against actual glyph baselines."""
    markup = ('<para autoLeading="max">plain first line: gyp<br/>'
        '<font backcolor="#ffe066">highlighted words that wrap '
        '<font size="18">Larger gyp</font> and more highlighted words</font></para>')
    style = ParagraphStyle('metrics', fontName='Helvetica', fontSize=12, leading=20,
        backColor=HexColor('#b2f2bb'))
    output = BytesIO()
    canvas = Canvas(output, pagesize=(240, 240))
    for paragraphType in (Paragraph, TextEffectsParagraph):
        paragraph = paragraphType(markup, style)
        paragraph.wrap(180, 200)
        originalStyle = paragraph.style
        paragraph.drawOn(canvas, 20, 40)
        assert paragraph.style is originalStyle  # Painting must restore its temporary style.
        canvas.showPage()
    canvas.save()
    with pymupdf.open(stream=output.getvalue(), filetype='pdf') as document:
        def lines(page):
            return [line['spans'] for block in page.get_text('dict')['blocks'] for line in block['lines']]

        original, adjusted = lines(document[0]), lines(document[1])
        assert adjusted == original
        assert len(adjusted) >= 3
        bounds = []
        for line in adjusted:
            metrics = [(span['origin'][1], *getAscentDescent(span['font'], span['size'])) for span in line]
            top = min(baseline - ascent for baseline, ascent, _descent in metrics)
            bottom = max(baseline - descent for baseline, _ascent, descent in metrics)
            # This allowance is deliberately tunable; test the painting
            # geometry without duplicating its empirical value here.
            padding = (bottom - top) * (HTML_HIGHLIGHT_HEIGHT_SCALE - 1) / 2
            bounds.append((top - padding, bottom + padding))

        rectangles = [drawing['rect'] for drawing in document[1].get_drawings() if drawing['fill']]
        # The first rectangle is the full-width green block. Its outer edges
        # follow the first/last padded metrics; inter-line space stays coloured.
        assert abs(rectangles[0].y0 - bounds[0][0]) < 0.001
        assert abs(rectangles[0].y1 - bounds[-1][1]) < 0.001
        for rectangle in rectangles[1:]:
            assert any(abs(rectangle.y0 - top) < 0.001 and abs(rectangle.y1 - bottom) < 0.001
                for top, bottom in bounds[1:])
        assert len(rectangles) > 2  # The highlight really did wrap.


def test_bottom_highlight_padding_preserves_neighbouring_descenders():
    """The final paragraph can extend below its allocation, but not over prior text."""
    plain = ParagraphStyle('tight', fontName='Helvetica', fontSize=12, leading=12)
    green = plain.clone('highlighted', backColor=HexColor('#b2f2bb'))
    paragraphs = [TextEffectsParagraph('previous gyp', plain), TextEffectsParagraph('last gyp', green)]
    for paragraph in paragraphs:
        paragraph.wrap(180, 100)
    setParagraphHighlightLimits(paragraphs)
    output = BytesIO()
    canvas = Canvas(output, pagesize=(200, 200))
    origin = 100
    for paragraph in paragraphs:
        origin -= paragraph.height
        paragraph.drawOn(canvas, 10, origin)
    canvas.save()
    with pymupdf.open(stream=output.getvalue(), filetype='pdf') as document:
        page = document[0]
        spans = [span for block in page.get_text('dict')['blocks']
            for line in block['lines'] for span in line['spans']]
        previous, last = spans
        ascent, descent = getAscentDescent(last['font'], last['size'])
        padding = (ascent - descent) * (HTML_HIGHLIGHT_HEIGHT_SCALE - 1) / 2
        rectangle = next(drawing['rect'] for drawing in page.get_drawings() if drawing['fill'])
        # PDF text extraction uses downward Y. The upper allowance is reduced
        # in this tight gap, while the unopposed lower allowance is complete.
        previousBottom = previous['origin'][1] - descent
        lastTop, lastBottom = last['origin'][1] - ascent, last['origin'][1] - descent
        assert previousBottom < rectangle.y0 < lastTop
        assert lastTop - rectangle.y0 < padding
        assert abs(rectangle.y1 - lastBottom - padding) < 0.001
        assert rectangle.y1 > 200 - origin  # Colour extends below the layout allocation.


if __name__ == '__main__':
    test_378plus(main=True)
