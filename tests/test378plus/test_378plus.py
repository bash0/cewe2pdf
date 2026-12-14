"""Render photographs whose MCF filenames contain URL-encoded characters."""

from datetime import datetime
import os
from pathlib import Path
import sys

from pikepdf import Pdf

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from testutils import configureTestImportPaths

configureTestImportPaths(__file__)

from compare_pdf import ComparePDF, ShowDiffsStyle
from cewe2pdf import convertMcf
from images.areas import _resolveImagePath
from testutils import getLatestResultFile


def tryToBuildBook(inputFile, outputFile, latestResultFile, expectedPages):
    if os.path.exists(outputFile):
        os.remove(outputFile)
    convertMcf(str(inputFile), keepDoublePages=False, outputFileName=str(outputFile))
    assert Path(outputFile).exists()

    with Pdf.open(outputFile) as renderedPdf:
        assert len(renderedPdf.pages) == expectedPages
        # The stock background and shadow are tiny images. Checking for a
        # substantial photograph catches omission even without an approved PDF.
        images = renderedPdf.pages[2].get_images().values()
        assert any(image.Width > 100 and image.Height > 100 for image in images), 'Photograph omitted'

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


if __name__ == '__main__':
    test_378plus(main=True)
