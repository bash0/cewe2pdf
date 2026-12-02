# This test is in its own directory so it can use its own cewe2pdf.ini and
# keep any MCF assets beside the MCF file.

import os
import sys
from pathlib import Path
from datetime import datetime
from xml.etree import ElementTree

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
from testutils import configureTestImportPaths
configureTestImportPaths(__file__)
from pikepdf import Pdf

from compare_pdf import ComparePDF, ShowDiffsStyle  # type: ignore
from cewe2pdf import convertMcf  # type: ignore
from images.areas import _applyDecorationAlpha, _getDecorationOpacity
from testutils import getLatestResultFile


def tryToBuildBook(inFile, outFile, latestResultFile, keepDoublePages,
                   expectedPages):
    if os.path.exists(outFile):
        os.remove(outFile)

    convertMcf(inFile, keepDoublePages, outputFileName=outFile)
    assert Path(outFile).exists()

    with Pdf.open(outFile) as readPdf:
        assert len(readPdf.pages) == expectedPages, \
            f"Expected {expectedPages} pages, found {len(readPdf.pages)}"

    if latestResultFile is None:
        print('No result file to compare with')
        return

    print(f"Compare {outFile} with {latestResultFile}")
    compare = ComparePDF([outFile, latestResultFile], ShowDiffsStyle.Nothing)
    try:
        assert compare.compare(), 'Pixel comparison failed'
    finally:
        compare.cleanup()


def test_imageDecorationAlphaPreservesExistingAlpha():
    """Photo opacity multiplies, rather than replaces, image transparency."""
    from PIL import Image

    area = ElementTree.fromstring('<area><decoration alpha="0.3"/></area>')
    image = Image.new('RGBA', (1, 1), (10, 20, 30, 200))

    renderedImage = _applyDecorationAlpha(image, area)

    assert renderedImage.getpixel((0, 0)) == (10, 20, 30, 60)


def test_imageDecorationOpacityIsSharedWithPassepartoutFrames():
    """The separately drawn passepartout frame uses the photo's opacity."""
    area = ElementTree.fromstring('<area><decoration alpha="0.3"/></area>')

    assert _getDecorationOpacity(area) == 0.3
    assert int(_getDecorationOpacity(area) * 255) == 76


def test_transparency(main=False):
    albumFolderBasename = 'testTransparency'
    albumBasename = 'testTransparency'
    inFile = str(Path(Path.cwd(), 'tests', albumFolderBasename,
                      f'{albumBasename}.mcf'))
    styleid = 'S'
    yyyymmdd = datetime.today().strftime('%Y%m%d')
    outFileBasename = f'{albumBasename}.mcf.pdf' if main else \
        f'{albumBasename}.mcf.{yyyymmdd}{styleid}.pdf'
    outFile = str(Path(Path.cwd(), 'tests', albumFolderBasename,
                       outFileBasename))
    latestResultFile = getLatestResultFile(albumFolderBasename,
                                           f'*{styleid}.pdf')

    # The initial editor-created fixture is expected to be a 28-page book.
    # Adjust this if the MCF uses a different album format.
    tryToBuildBook(inFile, outFile, latestResultFile, False, 28)


if __name__ == '__main__':
    test_transparency(main=True)
