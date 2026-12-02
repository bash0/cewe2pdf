"""Check mixed-page equivalence and cleanup at the threaded ownership boundary."""

from configparser import ConfigParser
from io import BytesIO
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
from conversion.pageElements import processElements
from conversion.pageTypes import PageProcessingType
from conversion.renderContext import RenderContext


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
