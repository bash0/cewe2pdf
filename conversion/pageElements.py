"""Render the MCF area elements that make up one resolved page."""

# ``pages.processPages`` defines this callback's established argument list,
# and unpacking an MCF area naturally needs several local geometry values.
# Keep that rendering boundary explicit rather than wrapping it in an opaque
# parameter object solely to satisfy pylint.
# pylint: disable=too-many-arguments,too-many-locals

import logging
from math import floor

from indexing.albumindex import AlbumIndex
from calendars.areas import processCalendarArea
from calendars.entries import CalendarEntries
from calendars.names import CalendarNames
from calendars.layouts import CalendarLayouts
from calendars.schemas import CalendarSchemas
from conversion.ceweInfo import ProductInfo
from conversion.cewePageResolver import getPageElementForPageNumber
from conversion.conversionState import ConversionState
from conversion.pageTypes import PageProcessingType
from conversion.mcfNumbers import mcfFloat
from conversion.renderContext import RenderContext
from clipart.areas import processAreaClipartTag
from infrastructure.extraLoggers import page_rendering
from images.areas import preparePagePhotos, processAreaImageTag
from images.qrcodes import drawVideoQrCode
from decorations.borders import processDecorationBorders
from decorations.shadows import processDecorationShadow
from texts.areas import processAreaTextTag


def _warnIfAreaOrderDiffers(page, pageNumber):
    """Report decreasing numeric z-values without changing the saved XML order."""
    previousZposition = None
    for areaNumber, area in enumerate(page.findall('area'), start=1):
        position = area.find('position')
        if position is None or position.get('zposition') is None:
            continue
        try:
            zposition = mcfFloat(position, 'zposition')
        except ValueError:
            # This optional diagnostic must not reject previously renderable MCFs.
            continue
        # Equal values are common. Saved area order agrees with nondecreasing
        # zposition in the fixtures, but that is an observed CEWE convention.
        if previousZposition is not None and zposition < previousZposition:
            logging.warning(
                f'Page {pageNumber} (MCF pagenr {page.get("pagenr")}): '
                f'XML area order has decreasing zposition at area {areaNumber} '
                f'({zposition:g} after {previousZposition:g}); keeping XML drawing order.')
            return
        previousZposition = zposition


def _visibleAreas(page, oddpage, productstyle, pagetype, pageW):
    """Share the existing side-of-spread filter with photo look-ahead."""
    for number, area in enumerate(page.findall('area'), start=1):
        position = area.find('position')
        if position is None:
            raise ValueError(f'Area {number} ({area.get("areatype", "unknown")}) has no position')
        left = mcfFloat(position, 'left')
        if (oddpage and ProductInfo.isAlbumSingleSide(productstyle)
                and (pagetype != PageProcessingType.FrontInsideCoverBackground
                    or len(area.findall('imagebackground')) == 0)):
            left -= pageW
        if (ProductInfo.isAlbumSingleSide(productstyle)
                and pagetype in [PageProcessingType.RegularPage, PageProcessingType.Cover]):
            width = mcfFloat(position, 'width')
            if (oddpage and (left + width) < 0) or (not oddpage and left > pageW):
                continue
        yield area, left


def processElements(additional_fonts, fotobook, imagedir,
                    productstyle, mcfBaseFolder, oddpage, page, pageNumber,
                    pagetype, pdf, pageH, pageW, lastpage,
                    context: RenderContext, state: ConversionState,
                    albumIndex: AlbumIndex, calendarSchemas: CalendarSchemas,
                    calendarLayouts: CalendarLayouts,
                    calendarEntries: CalendarEntries,
                    calendarNames: CalendarNames,
                    calendarEventImageFolders: tuple[str, ...]):
    """Render images, text, and clip art from one MCF page element.

    ``pages.processPages`` resolves the unusual cover and paired-page rules.
    This function then selects the areas visible on this PDF page and delegates
    each area type to its specialist renderer.
    """
    if (ProductInfo.isAlbumDoubleSide(productstyle)
            and pagetype == PageProcessingType.RegularPage
            and not oddpage and not lastpage):
        # In double-page mode, all images are drawn by the odd pages.
        return

    # The MCF stores ordinary album pages in pairs.  For an odd page, retrieve
    # the preceding even page element, which contains the shared areas.
    if (ProductInfo.isAlbumProduct(productstyle)
            and pagetype == PageProcessingType.RegularPage and oddpage):
        page = getPageElementForPageNumber(fotobook, 2 * floor(pageNumber / 2))

    _warnIfAreaOrderDiffers(page, pageNumber)

    if pagetype == PageProcessingType.OpeningContentPage:
        page_rendering.debug('Page %d: drawing opening content from CEWE pagenr %s.',
                      pageNumber, page.get('pagenr'))
    elif pagetype == PageProcessingType.RegularPage and lastpage:
        page_rendering.debug('Page %d: drawing closing content from CEWE pagenr %s.',
                      pageNumber, page.get('pagenr'))

    visibleAreas = list(_visibleAreas(page, oddpage, productstyle, pagetype, pageW))
    with preparePagePhotos((area for area, _ in visibleAreas), imagedir, mcfBaseFolder, context, state) as photos:
        for area, areaLeft in visibleAreas:
            areaPos = area.find('position')
            areaTop = mcfFloat(areaPos, 'top')
            areaWidth = mcfFloat(areaPos, 'width')
            areaHeight = mcfFloat(areaPos, 'height')
            areaRot = mcfFloat(areaPos, 'rotation')

            # Translate to the area's centre so ReportLab rotation has the same
            # origin as the Album Editor.
            cx = areaLeft + 0.5 * areaWidth
            cy = pageH - (areaTop + 0.5 * areaHeight)
            transCx = context.mcf_to_reportlab * cx
            transCy = context.mcf_to_reportlab * cy

            if area.get('areatype') == 'qrcodearea':
                drawVideoQrCode(area, pdf, (transCx, transCy),
                    (areaWidth, areaHeight), pageNumber, context)

            for imageTag in area.findall('imagebackground') + area.findall('image'):
                preparedPhoto = photos.take(imageTag)
                try:
                    processAreaImageTag(
                        imageTag, area, areaHeight, areaRot, areaWidth, imagedir,
                        productstyle, mcfBaseFolder, pagetype, pdf, pageW, transCx,
                        transCy, context, state, processDecorationShadow,
                        processDecorationBorders, preparedPhoto=preparedPhoto)
                finally:
                    if preparedPhoto is not None:
                        preparedPhoto.close()

            for textTag in area.findall('text'):
                processAreaTextTag(
                    textTag, additional_fonts, area, areaWidth, areaHeight,
                    areaRot, pdf, transCx, transCy, pageNumber, context, state,
                    albumIndex)

            for calendarArea in area.findall('calendararea'):
                processCalendarArea(calendarArea, fotobook, pageNumber, area,
                                    pageH, pdf, context, calendarSchemas,
                                    calendarLayouts, calendarEntries,
                                    calendarNames,
                                    calendarEventImageFolders,
                                    additional_fonts, state)

            # A clipartarea has both designElementIDs and clipart elements.  The
            # latter contains the actual renderable clip art.
            if area.get('areatype') == 'clipartarea':
                decoration = area.find('decoration')
                for clipartElement in area.findall('clipart'):
                    processAreaClipartTag(
                        clipartElement, areaHeight, areaRot, areaWidth, pdf,
                        transCx, transCy, decoration, context, state,
                        processDecorationShadow,
                        lambda decoration, height, width, canvas:
                        processDecorationBorders(decoration, height, width,
                                                 canvas, context))
