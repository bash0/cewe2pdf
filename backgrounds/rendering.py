"""Background rendering for CEWE book pages."""

from io import BytesIO
import logging

# Background discovery tries several optional file locations; failure in one
# location is expected and is reported before processing continues.
# pylint: disable=broad-exception-caught

import PIL
from reportlab.lib.utils import ImageReader

from backgrounds.colouring import getBackgroundHueAndFading, applyBackgroundHueAndFading
from conversion.ceweInfo import ProductInfo
from conversion.conversionState import ConversionState
from conversion.mcfNumbers import mcfFloat
from conversion.pageTypes import PageProcessingType
from conversion.renderContext import RenderContext
from infrastructure.configUtils import getConfigurationBool
from infrastructure.extraLoggers import page_rendering
from infrastructure.pathutils import findFileInDirs


def processBackground(backgroundTags, state: ConversionState, backgroundLocations,
                      productstyle, pagetype, pdf, ph, pw, pageNumber,
                      oddPage, lastPage, context: RenderContext,
                      facingBackgroundTags=None):
    """Draw the page background, including special handling for inside covers."""
    areaHeight = ph
    areaWidth = pw
    areaXOffset = 0

    if pagetype == PageProcessingType.OpeningContentPage:
        # This pass processes page 1 after FrontInsideCoverBackground has
        # drawn its alternative endpaper background.
        if ProductInfo.isAlbumSingleSide(productstyle):
            page_rendering.debug(
                'Page %d: not drawing the CEWE front inside-cover/endpaper '
                'in single-sided output.', pageNumber)
            return
        if ProductInfo.isAlbumDoubleSide(productstyle):
            areaWidth = areaWidth / 2

    if pagetype == PageProcessingType.BackInsideCover:
        if ProductInfo.isAlbumSingleSide(productstyle):
            page_rendering.debug(
                'Page %d: not drawing the CEWE back inside-cover/endpaper '
                'in single-sided output.', pageNumber)
            return
        if ProductInfo.isAlbumDoubleSide(productstyle):
            areaWidth = areaWidth / 2
            areaXOffset = areaXOffset + areaWidth

    if pagetype in [PageProcessingType.OpeningContentPage, PageProcessingType.BackInsideCover] and \
            not getConfigurationBool(context.default_config_section, 'insideCoverWhite', 'False'):
        # Returning deliberately uses the already-painted facing content-page
        # background as the endpaper. An explicit configuration setting instead
        # draws CEWE's default white background.
        page_rendering.debug(
            'Page %d: using the %s content-page background as the %s '
            'inside-cover/endpaper (insideCoverWhite=False).',
            pageNumber,
            'first' if pagetype == PageProcessingType.OpeningContentPage else 'last',
            'front' if pagetype == PageProcessingType.OpeningContentPage else 'back')
        return

    _drawBackground(backgroundTags, state, backgroundLocations, productstyle,
                    pagetype, pdf, areaHeight, areaWidth, areaXOffset,
                    pageNumber, oddPage, lastPage, context,
                    facingBackgroundTags)


# Keep the page geometry explicit at this rendering boundary. The source-image
# context manager and validated recolouring settings also need local ownership.
# pylint: disable-next=too-many-locals
def _drawBackground(backgroundTags, state: ConversionState, backgroundLocations,
                    productstyle, pagetype, pdf, areaHeight, areaWidth,
                    areaXOffset, pageNumber, oddPage, lastPage,
                    context: RenderContext, facingBackgroundTags=None):
    """Find, load, and draw the selected background image."""
    backgroundTag = next((tag for tag in backgroundTags or []
                          if tag.get('alignment') is not None), None)
    if backgroundTag is None or backgroundTag.get('designElementId') is None:
        return

    spreadAlignment = None
    if (pagetype == PageProcessingType.RegularPage
            and ProductInfo.isAlbumProduct(productstyle)):
        spreadAlignment = _spreadBackgroundAlignment(backgroundTag, facingBackgroundTags, oddPage)
    isSpreadBackground = (ProductInfo.isAlbumDoubleSide(productstyle)
                          and spreadAlignment is not None
                          and _sameBackground(backgroundTag, facingBackgroundTags))
    if isSpreadBackground and oddPage:
        # The even-page operation has already painted this one CEWE spread
        # background across both physical pages.
        return

    if (pagetype == PageProcessingType.RegularPage
            and ProductInfo.isAlbumDoubleSide(productstyle)
            and not lastPage
            and not isSpreadBackground):
        # Individual album pages retain their own background record even
        # though their areas are stored as a two-page CEWE bundle.  Paint that
        # record into its physical half of the PDF spread.  The final content
        # page instead fills the complete spread, because its background is
        # deliberately retained for the facing back endpaper.
        areaWidth = areaWidth / 2
        if oddPage:
            areaXOffset += areaWidth

    bg = backgroundTag.get('designElementId')
    _reportUnsupportedBackgroundAttributes(backgroundTag)
    recolouring = getBackgroundHueAndFading(backgroundTag)
    try:
        bgPath = findFileInDirs([bg + '.bmp', bg + '.webp', bg + '.jpg'],
                                backgroundLocations)
        logging.debug(f"Reading background file: {bgPath}")
        with PIL.Image.open(bgPath) as sourceImage:
            image = sourceImage.convert('RGB')
        if pagetype == PageProcessingType.RegularPage:
            if (ProductInfo.isAlbumSingleSide(productstyle)
                    or (ProductInfo.isAlbumDoubleSide(productstyle)
                        and not isSpreadBackground and not lastPage)):
                # Fit every ordinary album background to the complete spread
                # before selecting its page window, including beside a
                # different design. Matching records share the left crop
                # anchor so wide images remain continuous in both PDF styles.
                image = _cropSpreadBackgroundToHalf(
                    image, areaWidth * 2, areaHeight,
                    spreadAlignment if spreadAlignment is not None else backgroundTag.get('alignment'),
                    backgroundTag.get('alignment'))
            else:
                image = _cropBackgroundToArea(
                    image, areaWidth, areaHeight, backgroundTag.get('alignment'))
        if recolouring is not None:
            image = applyBackgroundHueAndFading(image, *recolouring)
        memFileHandle = BytesIO()
        image.save(memFileHandle, 'jpeg')
        memFileHandle.seek(0)
        _logBackgroundDrawing(pagetype, productstyle, pageNumber, lastPage)
        pdf.drawImage(ImageReader(memFileHandle),
                      context.mcf_to_reportlab * areaXOffset, 0,
                      width=context.mcf_to_reportlab * areaWidth,
                      height=context.mcf_to_reportlab * areaHeight)
    except Exception:
        if bg not in state.background_not_found_paths:
            logging.warning(
                f'Could not find background {bg}; leaving the page background unchanged.')
        state.background_not_found_paths.add(bg)


def _sameBackground(backgroundTag, facingBackgroundTags):
    """Return whether one identically coloured image can paint the whole spread."""
    facingBackgroundTag = next((tag for tag in facingBackgroundTags or []
                                if tag.get('alignment') is not None), None)
    # One design can have different colours on facing pages. Only matching
    # colour settings may share the single image painted across a spread.
    return (facingBackgroundTag is not None
            and all(backgroundTag.get(attribute) == facingBackgroundTag.get(attribute)
                for attribute in ('designElementId', 'hue', 'fading')))


def _spreadBackgroundAlignment(backgroundTag, facingBackgroundTags, oddPage):
    """Return a common crop anchor for complementary records of the same image."""
    facingBackgroundTag = next((tag for tag in facingBackgroundTags or []
        if tag.get('alignment') is not None), None)
    if (facingBackgroundTag is None
            or backgroundTag.get('designElementId') != facingBackgroundTag.get('designElementId')):
        return None
    left = facingBackgroundTag if oddPage else backgroundTag
    right = backgroundTag if oddPage else facingBackgroundTag
    if left.get('alignment') != '1' or right.get('alignment') != '3':
        # Centre-aligned or independently positioned records need their own
        # page windows even when they happen to use the same design/colour.
        return None
    # Both passes must use the left record's crop, including when the source
    # is wide enough to need horizontal cropping within the complete spread.
    return facingBackgroundTag.get('alignment') if oddPage else backgroundTag.get('alignment')


def _cropSpreadBackgroundToHalf(image, spreadWidth, areaHeight, alignment, pageAlignment):
    """Fit one source to the spread, then select its left, centre or right page window."""
    image = _cropBackgroundToArea(image, spreadWidth, areaHeight, alignment)
    middle = image.width // 2
    if middle == 0:
        # A one-column texture has no horizontal detail to split.
        return image
    if pageAlignment == '3':
        return image.crop((middle, 0, image.width, image.height))
    if pageAlignment == '1':
        return image.crop((0, 0, middle, image.height))
    left = round((image.width - middle) / 2)
    return image.crop((left, 0, left + middle, image.height))


def _cropBackgroundToArea(image, areaWidth, areaHeight, alignment):
    """Crop a background without distorting it, respecting CEWE alignment.

    CEWE's values 1, 2 and 3 mean left, centre and right respectively.  They
    select the horizontal part of an image when its aspect ratio is wider than
    the destination area.  A portrait source needs vertical cropping instead;
    CEWE has no vertical background alignment value, so retain its centre.
    """
    targetRatio = areaWidth / areaHeight
    sourceRatio = image.width / image.height
    # Tiny textures must retain a pixel even when a crop dimension rounds to zero.
    if sourceRatio > targetRatio:
        cropWidth = max(1, int(round(image.height * targetRatio)))
        availableWidth = image.width - cropWidth
        horizontalPosition = {'1': 0, '2': 0.5, '3': 1}.get(alignment, 0.5)
        left = int(round(availableWidth * horizontalPosition))
        return image.crop((left, 0, left + cropWidth, image.height))
    if sourceRatio < targetRatio:
        cropHeight = max(1, int(round(image.width / targetRatio)))
        top = (image.height - cropHeight) // 2
        return image.crop((0, top, image.width, top + cropHeight))
    return image


def _reportUnsupportedBackgroundAttributes(backgroundTag):
    """Warn for background effects which the PDF renderer cannot reproduce."""
    for attribute, expected in [('rotation', 0.0)]:
        if attribute in backgroundTag.attrib and mcfFloat(backgroundTag, attribute) != expected:
            logging.warning(
                f"value of background attribute not supported: {attribute} = "
                f"{backgroundTag.get(attribute)}")
    if 'type' in backgroundTag.attrib and int(backgroundTag.get('type')) != 1:
        logging.warning(
            f"value of background attribute not supported: type = {backgroundTag.get('type')}")


def _logBackgroundDrawing(pagetype, productstyle, pageNumber, lastPage):
    """Record a significant endpaper or content-page background draw."""
    if pagetype == PageProcessingType.FrontInsideCoverBackground:
        page_rendering.debug('Page %d: drawing the first content-page background.',
                      pageNumber)
    elif pagetype == PageProcessingType.OpeningContentPage:
        page_rendering.debug('Page %d: drawing the front inside-cover/endpaper '
                      'background%s.', pageNumber,
                      ' on the left side of the spread'
                      if ProductInfo.isAlbumDoubleSide(productstyle) else '')
    elif pagetype == PageProcessingType.BackInsideCover:
        page_rendering.debug('Page %d: drawing the back inside-cover/endpaper '
                      'background%s.', pageNumber,
                      ' on the right side of the spread'
                      if ProductInfo.isAlbumDoubleSide(productstyle) else '')
    elif pagetype == PageProcessingType.RegularPage and lastPage:
        page_rendering.debug('Page %d: drawing the last content-page background.',
                      pageNumber)
