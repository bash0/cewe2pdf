import logging
import re
from dataclasses import dataclass
from math import ceil, floor
# pylint: disable=no-member
import cv2 # the no_member warning is a false positive, cv2 is imported correctly and used in the code
import pymupdf
import numpy as np
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from PIL import Image

from infrastructure.configUtils import (getConfigurationBool, getConfigurationFloat,
                                        getConfigurationInt)


@dataclass(frozen=True)
class IndexLink:
    """One index-line rectangle and its one-based final-PDF destination."""

    index_page_number: int
    left: float
    bottom: float
    right: float
    top: float
    output_page_number: int


class AlbumIndex(): # pylint: disable=too-many-instance-attributes

    def __init__(self, configSection):
        self.indexEntries = {}
        self.indexLinks = []
        if configSection is None:
            self.indexing = False
            return
        self.indexing = getConfigurationBool(configSection, "indexing", "False")
        self.visibleIndex = getConfigurationBool(configSection, "visibleIndex", "True")
        self.outputPageNumbers = {}
        self.indexEntryDefs = [] # font names and sizes used to recognise index terms
        lines = configSection.get('indexEntryFonts', '').splitlines()  # newline separated list
        indexDefs = filter(lambda bg: (len(bg) != 0), lines)
        for indexDef in indexDefs:
            members = indexDef.split(",")
            if len(members) >= 2:
                font = members[0].strip()
                size = int(members[1].strip())
                if len(members) == 3:
                    color = "#" + members[2].strip()
                else:
                    color = None
                self.indexEntryDefs.append((font, size, color))

        self.indexFont = configSection.get("indexFont", "Helvetica").strip()
        self.indexFontSize = getConfigurationFloat(configSection, "indexFontSize", 12, 10)
        self.lineSpacing = getConfigurationFloat(configSection, "lineSpacing", 1.15, 1.1)
        self.pageWidth = getConfigurationInt(configSection, "pageWidth", 210, 100)
        self.pageHeight = getConfigurationInt(configSection, "pageHeight", 291, 100) # A4 is 297. 291 is the size of the paper in a 30x30 album
        self.indexMarkerRegex = configSection.get("indexMarkerRegex", "Contents").strip()
        self.outlineTitle = configSection.get("outlineTitle", "Contents").strip() or "Contents"
        # The margins here are for the placement of the index image on the index page
        mm2pt = 72/25.4
        self.mergeTopMarginPt = getConfigurationInt(configSection, "topMargin", 10, 0) * mm2pt
        self.mergeBottomMarginPt = getConfigurationInt(configSection, "bottomMargin", 10, 0) * mm2pt
        self.mergeLeftMarginPt = getConfigurationInt(configSection, "leftMargin", 10, 0) * mm2pt
        self.mergeRightMarginPt = getConfigurationInt(configSection, "rightMargin", 10, 0) * mm2pt
        # The margins on the generated index pdf are rarely configured since we currently
        # delete it after we have generated the png from it
        self.pdfTopMarginMm = getConfigurationInt(configSection, "pdfTopMargin", 1, 0)
        self.pdfBottomMarginMm = getConfigurationInt(configSection, "pdfBottomMargin", 1, 0)
        self.pdfLeftMarginMm = getConfigurationInt(configSection, "pdfLeftMargin", 1, 0)
        self.pdfRightMarginMm = getConfigurationInt(configSection, "pdfRightMargin", 1, 0)
        # which files do we want to keep
        self.deleteIndexPdf = getConfigurationBool(configSection, "deleteIndexPdf", "True")
        self.deleteIndexPng = getConfigurationBool(configSection, "deleteIndexPng", "False")

    def CheckForIndexEntry(self, font, fontsize, style):
        if not self.indexing:
            return False
        for indexEntry in self.indexEntryDefs:
            if indexEntry[2] is None:
                if font == indexEntry[0] and fontsize == indexEntry[1]:
                    return True
            elif font == indexEntry[0] and fontsize == indexEntry[1]:
                if 'color' in style and style['color'] == indexEntry[2]:
                    return True
        return False

    def AddIndexEntry(self, pageNumber, text, outputPageNumber):
        """Record one visible-index entry and its final PDF destination."""
        if not self.indexing:
            return
        if pageNumber in self.indexEntries:
            self.indexEntries[pageNumber].append(text)
        else:
            self.indexEntries[pageNumber] = [text]
        self.outputPageNumbers[pageNumber] = outputPageNumber

    def ShowIndex(self):
        for page, entries in self.indexEntries.items():
            for text in entries:
                print(f"{text} ... {page}")

    def _indexRows(self):
        """Return the index rows in the same order as their rendered pages."""
        return [(page, text) for page, texts in sorted(self.indexEntries.items())
                for text in texts]

    def _singlePageCapacity(self):
        """Return how many rows fit on one generated index page."""
        pageHeight = self.pageHeight * mm
        topMargin = self.pdfTopMarginMm * mm
        bottomMargin = self.pdfBottomMarginMm * mm
        lineSpacing = self.indexFontSize * self.lineSpacing
        firstBaseline = pageHeight - topMargin - self.indexFontSize
        if firstBaseline < bottomMargin:
            return 0
        return floor((firstBaseline - bottomMargin) / lineSpacing) + 1

    def _singlePageFitAdvice(self):
        """Explain how a genuinely overflowing index could fit one page."""
        rowCount = len(self._indexRows())
        capacity = self._singlePageCapacity()
        if rowCount <= capacity or rowCount < 2:
            return ''

        pageHeight = self.pageHeight * mm
        currentMargins = self.pdfTopMarginMm + self.pdfBottomMarginMm
        availableHeight = pageHeight - currentMargins * mm
        requiredLineSpacing = availableHeight / (self.indexFontSize * (rowCount - 1))
        maximumFontSize = availableHeight / (1 + (rowCount - 1) * self.lineSpacing)
        maximumCombinedMargins = (
            pageHeight - self.indexFontSize * (1 + (rowCount - 1) * self.lineSpacing)) / mm

        suggestions = []
        if requiredLineSpacing >= 1.1:
            suggestions.append(f'reduce lineSpacing to {requiredLineSpacing:.3f} or less')
        else:
            suggestions.append(
                f'lineSpacing would need to be {requiredLineSpacing:.3f}, below its supported minimum of 1.1')
        if maximumFontSize >= 10:
            suggestedFontSize = floor(maximumFontSize * 10) / 10
            suggestions.append(f'reduce indexFontSize to {suggestedFontSize:g} pt or less')
        else:
            suggestions.append(
                f'indexFontSize would need to be {maximumFontSize:.1f} pt, below its supported minimum of 10 pt')
        if maximumCombinedMargins >= 0:
            marginReduction = ceil(currentMargins - maximumCombinedMargins)
            if marginReduction > 0:
                suggestions.append(
                    f'reduce combined pdfTopMargin and pdfBottomMargin by at least {marginReduction} mm')

        return (f' {rowCount} index rows need one page, but the current settings fit {capacity}. '
                f'To fit one page, ' + '; or '.join(suggestions) + '.')

    def GenerateIndexPage(self, pdf):
        """Draw as many index pages as needed and remember the clickable area of each row."""
        if not self.indexing:
            return
        logging.info("Generating index page")
        self.indexLinks = []
        page_width = self.pageWidth * mm
        page_height = self.pageHeight * mm
        pdf.setPageSize((page_width, page_height))

        top_margin = self.pdfTopMarginMm * mm
        bottom_margin = self.pdfBottomMarginMm * mm
        left_margin = self.pdfLeftMarginMm * mm
        right_margin = page_width - self.pdfRightMarginMm * mm
        line_spacing = self.indexFontSize * self.lineSpacing # Adjust as needed for readability

        def pageSetup():
            pdf.setFont(self.indexFont, self.indexFontSize)  # Set a readable font
            ypos = page_height - top_margin - self.indexFontSize  # Start from top margin
            return ypos

        y_position = pageSetup()
        index_page_number = 0

        for rowNumber, (page, text) in enumerate(self._indexRows()):
            # Start a new page immediately before its first row.  The old
            # after-row check opened a blank trailing page when the final row
            # happened to use the last available baseline.
            if rowNumber > 0 and y_position < bottom_margin:
                pdf.showPage()
                index_page_number += 1
                y_position = pageSetup()

            text_width = pdf.stringWidth(text, self.indexFont, self.indexFontSize)
            page_number_str = f"{page}"
            page_number_width = pdf.stringWidth(page_number_str, self.indexFont, self.indexFontSize)

            dot_spacing = right_margin - (left_margin + text_width + page_number_width)
            dots = '.' * int(dot_spacing / pdf.stringWidth('.', self.indexFont, self.indexFontSize))

            pdf.drawString(left_margin, y_position, text)
            pdf.drawString(left_margin + text_width, y_position, dots)
            pdf.drawString(right_margin - page_number_width, y_position, page_number_str)
            # Print the album page number, but link to its position in the
            # output PDF. Exporting a page selection can make the two differ.
            self.indexLinks.append(IndexLink(
                index_page_number, left_margin, y_position - self.indexFontSize * 0.25,
                right_margin, y_position + self.indexFontSize * 0.9,
                self.outputPageNumbers[page]))

            y_position -= line_spacing

        pdf.showPage()

    def SaveIndexPdf(self, outputFileName, albumTitle, pagesize):
        if not self.indexing:
            return None
        # Initialize a pdf canvas for the index
        indexFileName = AlbumIndex.GetIndexName(outputFileName)
        pdf = canvas.Canvas(indexFileName, pagesize=pagesize)
        pdf.setTitle(albumTitle + " index")
        # Create the pdf page containing the index
        self.GenerateIndexPage(pdf)
        try:
            pdf.save()
        except Exception as ex: # pylint: disable=broad-exception-caught
            logging.error(f'Could not save the index output file: {str(ex)}')
        return indexFileName

    def SaveIndexPngs(self, indexPdfFileName):
        """Render every generated index-PDF page as an image for album merging."""
        if not self.indexing:
            return []
        doc = pymupdf.open(indexPdfFileName)
        pageCount = len(doc)
        indexPngFileNames = []
        for pageNumber in range(pageCount):
            image = AlbumIndex._convert_to_opencv(doc.load_page(pageNumber), dpi=150)
            finalImage = AlbumIndex._make_white_transparent(image)
            # Use the same numbered convention for a one-page and a
            # multi-page index: '.idx.1.png', '.idx.2.png', and so on.
            indexPngFileName = indexPdfFileName.replace(
                '.pdf', f'.{pageNumber + 1}.png')
            cv2.imwrite(indexPngFileName, finalImage, [cv2.IMWRITE_PNG_COMPRESSION, 9])
            indexPngFileNames.append(indexPngFileName)
        doc.close()
        return indexPngFileNames

    def SaveIndexPng(self, indexPdfFileName):
        """Backward-compatible single-image accessor for external callers."""
        indexPngFileNames = self.SaveIndexPngs(indexPdfFileName)
        return indexPngFileNames[0] if indexPngFileNames else None

    @staticmethod
    def _make_white_transparent(image):
        # Convert to BGRA (with alpha channel)
        image_rgba = cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)
        # Set white pixels to transparent
        white_mask = (image_rgba[:, :, :3] == [255, 255, 255]).all(axis=2)
        image_rgba[white_mask, 3] = 0  # Set alpha channel to 0 for transparent pixels
        return image_rgba

    @staticmethod
    def _convert_to_opencv(pdf_page, dpi=72):
        pix = pdf_page.get_pixmap(alpha=False, dpi=dpi)
        img = np.frombuffer(pix.samples, np.uint8).reshape((pix.height, pix.width, pix.n))
        if pix.n == 4:
            img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)  # Convert RGBA to BGR
        elif pix.n == 3:
            img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)  # Convert RGB to BGR
        elif pix.n == 1:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)  # Convert grayscale to BGR
        elif pix.n == 2:
            # Handle indexed color image
            indexed_img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)  # Convert indexed color to BGR
            img = indexed_img
        return img

    @staticmethod
    def _crop_transparent_borders(image_rgba):
        # Find all pixels where alpha > 0 (i.e. not fully transparent)
        alpha_channel = image_rgba[:, :, 3]
        non_transparent_coords = np.argwhere(alpha_channel > 0)
        if non_transparent_coords.size == 0:
            return image_rgba  # Image is fully transparent
        # Bounding box
        top_left = non_transparent_coords.min(axis=0)
        bottom_right = non_transparent_coords.max(axis=0) + 1  # add 1 for inclusive slicing
        # Crop
        cropped_image = image_rgba[top_left[0]:bottom_right[0], top_left[1]:bottom_right[1]]
        return cropped_image

    def _findIndexMarkerPages(self, albumDoc):
        """Return every album page carrying the configured invisible index marker."""
        pattern = re.compile(self.indexMarkerRegex)
        markerPages = []
        for page in albumDoc:
            for block in page.get_text('blocks'):
                text = block[4]
                if any(pattern.search(line.strip()) for line in text.split('\n')):
                    markerPages.append(page)
                    break
        return markerPages

    @staticmethod
    def _removePreviouslyMergedIndexImage(albumDoc, page, indexImageWidth):
        """Remove an earlier likely-index image so repeat conversions remain idempotent."""
        removedImage = False
        for imageInfo in page.get_images(full=True):
            xref = imageInfo[0]
            extractedImage = albumDoc.extract_image(xref)
            if not extractedImage:
                logging.warning(f'Cannot inspect PDF image {xref} for an old index. Leaving it in place.')
                continue
            if extractedImage['ext'].lower() != 'png':
                continue
            # OpenCV can return None for corrupt PNGs or raise on an empty buffer.
            # Do not delete an unidentified image even when its width matches.
            imageArray = np.frombuffer(extractedImage['image'], dtype=np.uint8)
            try:
                image = cv2.imdecode(imageArray, cv2.IMREAD_COLOR)
            # Pylint cannot see the native cv2.error class inherits Exception.
            except cv2.error:  # pylint: disable=catching-non-exception
                image = None
            if image is None:
                logging.warning(f'Cannot decode PDF image {xref} for an old index. Leaving it in place.')
                continue
            whiteRatio = np.mean(np.all(image == 255, axis=2))
            # CEWE loses the alpha channel when an index image is reimported,
            # leaving its once-transparent region white. Matching width covers
            # the less common case where it has subsequently been cropped.
            if whiteRatio > 0.8 or imageInfo[2] == indexImageWidth:
                page.delete_image(xref)
                removedImage = True
        return removedImage

    def _mergeIndexImage(self, albumDoc, page, indexPngFileName): # pylint: disable=too-many-locals
        """Scale one transparent index image into one already-reserved album page."""
        indexImage = Image.open(indexPngFileName)
        indexWidthPx, indexHeightPx = indexImage.size
        dpiX, dpiY = indexImage.info.get('dpi', (300, 300))
        indexImage.close()
        indexWidthPt = indexWidthPx * (72 / dpiX)
        indexHeightPt = indexHeightPx * (72 / dpiY)
        self._removePreviouslyMergedIndexImage(albumDoc, page, indexWidthPx)

        pageWidth, pageHeight = page.rect.width, page.rect.height
        maxWidthPt = pageWidth - self.mergeLeftMarginPt - self.mergeRightMarginPt
        maxHeightPt = pageHeight - self.mergeBottomMarginPt - self.mergeTopMarginPt
        scaleFactor = min(maxWidthPt / indexWidthPt, maxHeightPt / indexHeightPt)
        scaledWidthPt = indexWidthPt * scaleFactor
        scaledHeightPt = indexHeightPt * scaleFactor
        x0 = (pageWidth - scaledWidthPt) / 2
        y0 = self.mergeTopMarginPt
        rect = pymupdf.Rect(x0, y0, x0 + scaledWidthPt, y0 + scaledHeightPt)
        page.insert_image(rect, filename=indexPngFileName, overlay=True)
        return rect

    def _addIndexLinks(self, page, indexPageNumber, indexImageRect):
        """Overlay each visible index row with an invisible PDF page link."""
        indexWidth = self.pageWidth * mm
        indexHeight = self.pageHeight * mm
        for indexLink in self.indexLinks:
            if indexLink.index_page_number != indexPageNumber:
                continue
            rect = pymupdf.Rect(
                indexImageRect.x0 + indexLink.left / indexWidth * indexImageRect.width,
                indexImageRect.y0 + (indexHeight - indexLink.top) / indexHeight * indexImageRect.height,
                indexImageRect.x0 + indexLink.right / indexWidth * indexImageRect.width,
                indexImageRect.y0 + (indexHeight - indexLink.bottom) / indexHeight * indexImageRect.height)
            page.insert_link({
                'kind': pymupdf.LINK_GOTO,
                'from': rect,
                'page': indexLink.output_page_number - 1,
                'to': pymupdf.Point(0, 0),
            })

    def MergeAlbumAndIndexPngs(self, albumPdfFileName, indexPngFileNames):
        """Merge every index image onto the matching reserved album page in order."""
        if not self.indexing:
            return
        if not self.visibleIndex:
            return
        if not indexPngFileNames:
            return
        albumDoc = pymupdf.open(albumPdfFileName)
        markerPages = self._findIndexMarkerPages(albumDoc)
        if not markerPages:
            logging.warning('Cannot find an album page matching the index marker regex.')
            albumDoc.close()
            return
        if len(markerPages) < len(indexPngFileNames):
            fitAdvice = self._singlePageFitAdvice()
            logging.error(
                f'Generated {len(indexPngFileNames)} index pages but found only '
                f'{len(markerPages)} reserved index pages matching {self.indexMarkerRegex!r}.{fitAdvice}')
        if len(markerPages) > len(indexPngFileNames):
            logging.warning(
                f'Found {len(markerPages)} reserved index pages but generated only '
                f'{len(indexPngFileNames)} index pages; unused marker pages are unchanged.')
        for indexPageNumber, (page, indexPngFileName) in enumerate(
                zip(markerPages, indexPngFileNames)):
            indexImageRect = self._mergeIndexImage(albumDoc, page, indexPngFileName)
            self._addIndexLinks(page, indexPageNumber, indexImageRect)

        albumDoc.save(albumPdfFileName, incremental=True, encryption=0)
        albumDoc.close()

    def AddPdfOutline(self, albumPdfFileName):
        """Add PDF-reader navigation for the headings collected for the index."""
        if not self.indexing or not self.indexEntries:
            return

        logging.info('Generating PDF outline')
        albumDoc = pymupdf.open(albumPdfFileName)
        markerPages = self._findIndexMarkerPages(albumDoc)
        firstLogicalPage = min(self.outputPageNumbers)
        firstEntryPage = self.outputPageNumbers[firstLogicalPage]
        contentsPage = markerPages[0].number + 1 if markerPages else firstEntryPage
        tableOfContents = [[1, self.outlineTitle, contentsPage]]
        for logicalPage, texts in sorted(self.indexEntries.items()):
            outputPage = self.outputPageNumbers[logicalPage]
            tableOfContents.extend([2, text, outputPage] for text in texts)

        albumDoc.set_toc(tableOfContents, collapse=1)
        albumDoc.save(albumPdfFileName, incremental=True, encryption=0)
        albumDoc.close()

    def MergeAlbumAndIndexPng(self, albumPdfFileName, indexPngFileName):
        """Backward-compatible single-page merge API."""
        self.MergeAlbumAndIndexPngs(albumPdfFileName, [indexPngFileName])

    @staticmethod
    def MergeAlbumAndIndexPdf(albumPdfFileName, pagenr, indexPdfFileName):
        # Load the album PDF
        albumDoc = pymupdf.open(albumPdfFileName)
        indexDoc = pymupdf.open(indexPdfFileName)
        # Replace page in album, 0 indexed
        albumDoc.delete_page(pagenr)  # Remove the old page
        albumDoc.insert_pdf(indexDoc, from_page=0, to_page=0, start_at=pagenr)
        # Save the modified album PDF
        # to original ... doc.save("input.pdf", incremental=False, encryption=pymupdf.PDF_ENCRYPT_NONE)
        albumDoc.save(albumPdfFileName.replace(".pdf",".final.pdf"))
        albumDoc.close()

    @staticmethod
    def GetIndexName(outputFileName):
        return outputFileName.replace(".pdf",".idx.pdf")

    @staticmethod
    def AppendIndexText(existing_text, new_text):
        return existing_text + " " + new_text if existing_text else new_text
