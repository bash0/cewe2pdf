"""Check mixed-page equivalence and cleanup at the threaded ownership boundary."""

from configparser import ConfigParser
from io import BytesIO
from math import ceil
from pathlib import Path
import sys
from threading import Barrier, get_ident

import pytest
from lxml import etree
from PIL import Image, ImageDraw
import pymupdf
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from conversion.albumConversionSession import cleanUpTemporaryFiles
from conversion.ceweInfo import PdfProductStyle
from conversion.conversionState import ConversionState
from images import preparation
from images.utils import autorot
from conversion.pageElements import processElements
from conversion.pageTypes import PageProcessingType
from conversion.renderContext import RenderContext


@pytest.mark.parametrize('imageFormat', ['JPEG', 'MPO'])
@pytest.mark.parametrize('orientation, expected', [
    (1, (1, 2, 3, 4, 5, 6)),
    (2, (3, 2, 1, 6, 5, 4)),
    (3, (6, 5, 4, 3, 2, 1)),
    (4, (4, 5, 6, 1, 2, 3)),
    (5, (1, 4, 2, 5, 3, 6)),
    (6, (4, 1, 5, 2, 6, 3)),
    (7, (6, 3, 5, 2, 4, 1)),
    (8, (3, 6, 2, 5, 1, 4)),
])
def test_exif_orientation(imageFormat, orientation, expected):
    # Distinct pixels expose both diagonal reflections without lossy JPEG encoding.
    with Image.new('L', (3, 2)) as image:
        image.putdata([1, 2, 3, 4, 5, 6])
        image.format = imageFormat
        image.getexif()[274] = orientation
        result = autorot(image)
        assert result.size == ((3, 2) if orientation <= 4 else (2, 3))
        assert result.tobytes() == bytes(expected)


def _photo_page(directory):
    image = Image.new('RGB', (600, 400), '#3377aa')
    ImageDraw.Draw(image).rectangle((20, 30, 280, 130), fill='#ee9933')
    exif = Image.Exif()
    exif[274] = 6
    image.save(directory / 'photo.jpg', exif=exif)
    image.close()
    (directory / 'art.svg').write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60">'
        '<rect width="80" height="60" fill="green"/></svg>', encoding='utf-8')
    root = etree.Element('fotobook')
    page = etree.SubElement(root, 'page', pagenr='2')
    for index, filename in enumerate(('photo.jpg', 'photo.jpg', 'art.svg', '')):
        area = etree.SubElement(page, 'area', areatype='imagearea')
        etree.SubElement(area, 'position', left=str(80 + index * 160), top='200',
            width='350', height='300', rotation=str(index * 15), zposition=str(index))
        decoration = etree.SubElement(area, 'decoration', alpha='0.7' if index == 1 else '1')
        etree.SubElement(decoration, 'border', enabled='1', color='#ff000000',
            width='4', position='centered', gap='0', applySpotColor='0')
        etree.SubElement(decoration, 'shadow', shadowEnabled='1', shadowAngle='135',
            shadowBlurNew='4', shadowDistance='10', shadowIntensity='51', shadowWidthInMM='1.5')
        if index == 1:
            corners = etree.SubElement(decoration, 'corners', enabled='yes')
            etree.SubElement(corners, 'corner', where='top-left', shape='convex', length='50')
        tag = etree.SubElement(area, 'image', filename=filename)
        etree.SubElement(tag, 'cutout', left='-10', top='-20', scale='0.8')
    return root, page


def _render(root, page, directory, threads):
    config = ConfigParser()
    config['DEFAULT']['photoPreparationThreads'] = str(threads)
    context = RenderContext(mm / 10, 150, 86, 150, Image.Resampling.LANCZOS,
        config['DEFAULT'], {}, ())
    state = ConversionState()
    destination = BytesIO()
    pdf = Canvas(destination, pagesize=(100 * mm, 100 * mm))
    try:
        processElements({}, root, '', PdfProductStyle.AlbumSingleSide, str(directory),
            False, page, 2, PageProcessingType.RegularPage, pdf, 1000, 1000, False,
            context, state, None, None, None, None, None, ())
        pdf.save()
        with pymupdf.open(stream=destination.getvalue(), filetype='pdf') as document:
            # Include alpha, shadows, overlapping paint order and rotated placement.
            return bytes(document[0].get_pixmap(dpi=144, alpha=True).samples)
    finally:
        cleanUpTemporaryFiles(state.temporary_files, None)


def test_parallel_photos_preserve_mixed_page_pixels(tmp_path, monkeypatch):
    root, page = _photo_page(tmp_path)
    serial = _render(root, page, tmp_path, 1)
    original = preparation.preparePhoto
    threads = []

    def record(request):
        threads.append(get_ident())
        return original(request)

    monkeypatch.setattr(preparation, 'preparePhoto', record)
    assert _render(root, page, tmp_path, 2) == serial
    assert len(threads) == 2
    assert all(thread != get_ident() for thread in threads)
    # In particular, no job retains a JPEG file handle after returning.
    (tmp_path / 'photo.jpg').unlink()


@pytest.mark.parametrize('mode, value', [('LA', (90, 128)), ('I;16', 32768)])
def test_grayscale_photo_modes_and_decimal_commas(tmp_path, mode, value):
    root, page = _photo_page(tmp_path)
    for area in page.findall('area')[1:]:
        page.remove(area)
    area = page.find('area')
    area.remove(area.find('decoration'))
    with Image.new(mode, (600, 400), value) as image:
        image.save(tmp_path / 'gray.png')
    page.find('area/image').set('filename', 'gray.png')
    page.find('area/position').set('rotation', '12.5')
    expected = _render(root, page, tmp_path, 1)
    page.find('area/position').set('rotation', '12,5')
    page.find('area/image/cutout').set('scale', '0,8')
    for threads in (1, 2):
        assert _render(root, page, tmp_path, threads) == expected
    # PyMuPDF returns premultiplied RGBA. Check the unshadowed interior.
    stride = ceil(100 * 144 / 25.4)
    centre = (198 * stride + 145) * 4
    red, green, blue, alpha = expected[centre:centre + 4]
    assert red == green == blue
    assert alpha == (128 if mode == 'LA' else 255)
    assert abs(red - (45 if mode == 'LA' else 128)) <= 1


def test_photo_draw_failure_restores_transform(tmp_path, monkeypatch):
    root, page = _photo_page(tmp_path)
    page.find('area/position').set('rotation', '30')
    canvases = []

    def fail(canvas, *_args, **_kwargs):
        canvases.append(canvas)
        raise RuntimeError('drawing failed')

    monkeypatch.setattr(Canvas, 'drawImage', fail)
    with pytest.raises(RuntimeError, match='drawing failed'):
        _render(root, page, tmp_path, 2)
    assert canvases[0].absolutePosition(10, 20) == pytest.approx((10, 20))


@pytest.mark.parametrize('threads', [1, 2])
def test_missing_geometry(tmp_path, threads):
    root, page = _photo_page(tmp_path)
    image = page.find('area/image')
    image.remove(image.find('cutout'))
    with pytest.raises(ValueError, match='photo.jpg.*no cutout'):
        _render(root, page, tmp_path, threads)
    area = page.find('area')
    area.remove(area.find('position'))
    with pytest.raises(ValueError, match='Area 1 .*no position'):
        _render(root, page, tmp_path, threads)


def test_failed_preparation_joins_and_closes_pending_results(monkeypatch):
    rendezvous = Barrier(2, timeout=5)
    submitted, completed, closed = [], [], []

    class Result:
        def close(self):
            closed.append(self)

    def prepare(request):
        rendezvous.wait()
        if request == 0:
            raise ValueError('unreadable photo')
        result = Result()
        completed.append(result)
        return result

    def requests():
        for index in range(9):
            submitted.append(index)
            yield index, index

    monkeypatch.setattr(preparation, 'preparePhoto', prepare)
    with pytest.raises(ValueError, match='unreadable photo'):
        with preparation.PhotoPreparationBatch(requests(), 2) as batch:
            batch.take(0)
    assert submitted == [0, 1]  # A failure did not decode the remaining album.
    assert completed == closed


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__]))
