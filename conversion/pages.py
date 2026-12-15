"""Page selection and page-level rendering flow for CEWE books."""

import logging
from typing import Callable

# A failed page must be logged and the remainder of the album rendered.
# pylint: disable=broad-exception-caught,too-many-arguments

from backgrounds.rendering import processBackground
from conversion.conversionState import ConversionState
from conversion.errors import PageFailure
from conversion.ceweInfo import ProductInfo
from conversion.cewePageResolver import ResolvedPage, resolvePages
from conversion.pageLabels import labelForRenderedPage
from conversion.pageNumbering import addPageNumber
from conversion.pageTypes import PageProcessingType
from conversion.mcfNumbers import mcfFloat
from conversion.renderContext import RenderContext
from infrastructure.extraLoggers import mustsee


def parseInputPage(fotobook, mcfBaseFolder, backgroundLocations, imageDirectory, pdf,
                   page, pageNumber, pageCount, pageType, productStyle, oddPage,
                   state: ConversionState, availableFonts, lastPage,
                   context: RenderContext, processElements: Callable):
    """Set up one output page, draw its background, then delegate its areas."""
    mustsee.info(f"Side {pageNumber} ({pageType}): parsing pagenr {page.get('pagenr')} of {pageCount}")

    bundleSize = page.find("./bundlesize")
    if bundleSize is not None:
        pageWidth = mcfFloat(bundleSize, 'width')
        pageHeight = mcfFloat(bundleSize, 'height')
        if ProductInfo.isAlbumSingleSide(productStyle):
            pageWidth = pageWidth / 2
    else:
        # Assume A4 page size.
        pageWidth = 2100
        pageHeight = 2970
    pdf.setPageSize((context.mcf_to_reportlab * pageWidth,
                     context.mcf_to_reportlab * pageHeight))

    # The designElementIDs preceding the background element match it only for
    # an original, unfiltered stock background.
    # Page areas are stored in pairs, but each physical page has its own
    # background record.  Retrieve that record separately for ordinary album
    # pages so a right-hand page does not inherit its left-hand neighbour's
    # background or alignment.
    backgroundPage = page
    facingBackgroundTags = None
    if (ProductInfo.isAlbumProduct(productStyle)
            and pageType == PageProcessingType.RegularPage):
        physicalPage = fotobook.find(
            f"./page[@pagenr='{pageNumber}'][@type='normalpage']")
        if physicalPage is not None:
            backgroundPage = physicalPage
        if not lastPage:
            # Single-page PDFs use the same spread crop anchor as double-page
            # PDFs when matching left/right background records form a pair.
            facingPageNumber = pageNumber - 1 if oddPage else pageNumber + 1
            facingPage = fotobook.find(
                f"./page[@pagenr='{facingPageNumber}'][@type='normalpage']")
            if facingPage is not None:
                facingBackgroundTags = facingPage.findall('background')
    backgroundTags = backgroundPage.findall('background')
    processBackground(backgroundTags, state,
                      backgroundLocations, productStyle, pageType, pdf,
                      pageHeight, pageWidth, pageNumber, oddPage, lastPage,
                      context, facingBackgroundTags)

    if ProductInfo.isAlbumSingleSide(productStyle) and \
            pageType == PageProcessingType.FrontInsideCoverBackground:
        # The front inside cover is processed again to draw its elements after
        # this initial background-only pass.
        return

    # All elements for each page pair are defined on the even page element.
    processElements(availableFonts, fotobook, imageDirectory, productStyle,
                    mcfBaseFolder, oddPage, page, pageNumber, pageType, pdf,
                    pageHeight, pageWidth, lastPage, context)


def processPages(fotobook, mcfBaseFolder, imageDirectory, productStyle, pdf, pageCount,
                 pageNumbers, availableFonts, backgroundLocations,
                 state: ConversionState, context: RenderContext,
                 pageNumberingInfo, processElements: Callable):
    """Render the requested album pages, including covers and inside covers."""

    outputPageLabels = []
    for resolvedPage in resolvePages(fotobook, productStyle, pageCount, pageNumbers):
        try:
            label = _renderResolvedPage(
                resolvedPage, fotobook, mcfBaseFolder, backgroundLocations,
                imageDirectory, productStyle, pdf, pageCount, state,
                availableFonts, context, pageNumberingInfo, processElements)
            if label is not None:
                outputPageLabels.append(label)

        except Exception as pageException:
            # Discard the unfinished canvas, including any shared spread content.
            # ReportLab's showPage would publish the broken page. Use the reset
            # steps from Canvas._startPage without advancing the PDF page number.
            pdf._restartAccumulators()  # pylint: disable=protected-access
            pdf.init_graphics_state()
            pdf.state_stack = []
            mcfPageNumber = (resolvedPage.element.get('pagenr')
                if resolvedPage.element is not None else None)
            state.failed_pages.append(PageFailure(
                resolvedPage.page_number, mcfPageNumber,
                str(resolvedPage.page_type), type(pageException).__name__, str(pageException)))
            logging.exception("Exception")
            logging.error(
                f'Error on page {resolvedPage.page_number} ({resolvedPage.page_type}; '
                f'MCF pagenr {mcfPageNumber}): {type(pageException).__name__}: {pageException}')
    return outputPageLabels


def _renderResolvedPage(resolvedPage: ResolvedPage, fotobook, mcfBaseFolder,
                        backgroundLocations, imageDirectory, productStyle, pdf, pageCount,
                        state: ConversionState, availableFonts, context: RenderContext,
                        pageNumberingInfo, processElements: Callable):
    """Render one page which has already been classified by CEWE rules."""
    parseInputPage(fotobook, mcfBaseFolder, backgroundLocations,
                   imageDirectory, pdf, resolvedPage.element, resolvedPage.page_number,
                   pageCount, resolvedPage.page_type, productStyle,
                   resolvedPage.odd_page, state, availableFonts,
                   resolvedPage.last_page, context, processElements)

    if resolvedPage.page_type == PageProcessingType.FrontInsideCoverBackground:
        # This prepares the alternative endpaper background for page 1.
        # It shares the canvas with the following OpeningContentPage request and
        # must not add a page number or call showPage().
        return None

    if not resolvedPage.finish_page:
        # CEWE places the final ordinary page and its back inside cover on the
        # same PDF canvas.  The following resolved page will finish it.
        addPageNumber(pageNumberingInfo, pdf, resolvedPage.page_number,
                      productStyle, resolvedPage.odd_page, context)
        return None

    if ProductInfo.isAlbumProduct(productStyle) and resolvedPage.page_type in [
            PageProcessingType.OpeningContentPage, PageProcessingType.RegularPage]:
        addPageNumber(pageNumberingInfo, pdf, resolvedPage.page_number,
                      productStyle, resolvedPage.odd_page, context)

    if not ProductInfo.isAlbumProduct(productStyle):
        pdf.showPage()
        return labelForRenderedPage(resolvedPage, productStyle)
    if ProductInfo.isAlbumSingleSide(productStyle):
        pdf.showPage()
        return labelForRenderedPage(resolvedPage, productStyle)
    if resolvedPage.odd_page or (
            resolvedPage.page_type == PageProcessingType.Cover and
            resolvedPage.source_number != pageCount - 1):
        pdf.showPage()
        return labelForRenderedPage(resolvedPage, productStyle)
    return None
