"""Text-area rendering for CEWE books."""

# CEWE text is variable HTML/XML-like input.  Individual formatting fragments
# may be malformed, so this renderer logs and ignores the affected fragment
# where possible instead of abandoning the complete album conversion.
# pylint: disable=bare-except,broad-exception-caught

import logging
import re
from math import floor
from typing import Any

import reportlab.lib.colors
import reportlab.lib.enums
import reportlab.lib.pagesizes
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import Flowable, Frame
from lxml import etree

from decorations.borders import processDecorationBorders
from decorations.colorFrame import ColorFrame
from conversion.conversionState import ConversionState
from conversion.renderContext import RenderContext
from fonts.manager import getAvailableFont
from fonts.character_support import checkCharacterSupport
from indexing.albumindex import AlbumIndex
from .markup import (AddAlbumTextWithFontOverrides, AppendItemTextInStyle, AppendSpanEnd, AppendSpanStart,
                     CollectFontInfo, CollectItemFontFamily, CreateParagraphStyle,
                     Dequote, GetUnscaledFontSize, IsBold, IsItalic, LeadingForExplicitLineHeight, ParseInlineStyle, createTextRunContext)
from .art import processTextArt
from .backgrounds import getHtmlBackground, getTextBackground, setParagraphHighlightLimits
from .outlines import TextEffectsParagraph, getTextOutline
from .tabs import getTabbedTextLine
from .lists import processTextLists
from .links import getTextUrls
from .spacing import getLetterSpacing
from .shadows import hasEnabledTextShadow, drawTextShadow


def processAreaTextTag(textTag, additional_fonts, area, areaWidth, areaHeight, areaRot, pdf, transCx, transCy,  # noqa: C901
                       pgno, context: RenderContext, state: ConversionState, albumIndex: AlbumIndex):
    """Draw one CEWE text box, including its background, shadows and borders.

    Read the embedded HTML and the surrounding MCF formatting together.
    Text art has its own renderer. For ordinary text, measure the paragraphs
    before choosing the final font scale and vertical position.
    """
    mcf2rl = context.mcf_to_reportlab

    def extract_text_sections(fragment, sep=" / "):
        from lxml.html import fromstring # local import avoids conflict pylint: disable=import-outside-toplevel
        tree = fromstring(fragment)
        # Collect each text node as a separate chunk, thus abandoning all the "markup" and
        # hopefully making it easier for the user to recognise the text from his album
        chunks = [t.strip() for t in tree.itertext() if t.strip()]
        return sep.join(chunks)

    def WarnHeightProblem(recentParagraphText, originalFrameHeight, expandedFrameHeight, finalTotalHeight):
        originalFrameHeightMm = originalFrameHeight / reportlab.lib.pagesizes.mm
        expandedFrameHeightMm = expandedFrameHeight / reportlab.lib.pagesizes.mm
        finalTotalHeightMm = finalTotalHeight / reportlab.lib.pagesizes.mm
        heightIncreasePercent = 100 * (expandedFrameHeight - originalFrameHeight) / originalFrameHeight
        logging.warning(
            f"""Text would not fit inside its {originalFrameHeightMm:.2f} mm frame after shrinking the font to {scaleFactor:.1%}.
                Most recent paragraph text: {extract_text_sections(recentParagraphText)}
                The frame height has been increased to {expandedFrameHeightMm:.2f} mm ({heightIncreasePercent:.1f}%) for this run.
                Text in the unshrunk font needs {finalTotalHeightMm:.2f} mm.""")

    # Process each opening tag, merging duplicate style attributes
    def merge_duplicate_styles(match):
        """Merge duplicate style attributes in a single tag."""
        full_tag = match.group(0)  # e.g., '<li style="..." style="...">'

        # Find all style="..." attributes in this specific tag
        style_pattern = r'style="([^"]*)"'
        styles: list[Any] = re.findall(style_pattern, full_tag)

        if len(styles) <= 1:
            # No duplicates, return unchanged
            return full_tag

        # Log warning about duplicate styles with context
        # Extract tag name for context
        tag_name_match: re.Match[str] | None = re.match(r'<(\w+)', full_tag)
        tag_name: str | Any = tag_name_match.group(1) if tag_name_match else 'unknown'

        # Get position of this tag in the original text to show nearby text content
        tag_pos = textTag.text.find(full_tag)
        if tag_pos >= 0:
            # Find some actual text content near this tag (not HTML tags)
            # Look ahead after this tag for text content
            search_start = tag_pos + len(full_tag)
            search_end = min(len(textTag.text), search_start + 200)
            nearby = textTag.text[search_start:search_end]
            # Extract text between tags
            text_content = re.sub(r'<[^>]*>', '', nearby)[:20].strip()
            context = f"near text: '{text_content}'" if text_content else "at start/end"
        else:
            context = ""

        logging.warning(f"Merging duplicate 'style' attributes in <{tag_name}> tag ({len(styles)} instances) {context}")
        logging.warning(f"  Styles: {styles}")

        # Merge all style values
        merged_parts = []
        for s in styles:
            s = s.strip()
            if s:
                # Ensure ends with semicolon for proper CSS
                if not s.endswith(';'):
                    s += ';'
                merged_parts.append(s)
        merged_style = ' '.join(merged_parts).strip()

        # Replace: keep first style="..." and remove all subsequent ones
        # First, remove ALL style attributes
        tag_without_styles = re.sub(style_pattern, '', full_tag)

        # Then add the merged style back as the first attribute
        # Find position after tag name to insert style
        tag_name_match = re.match(r'(<\w+)(\s|>)', tag_without_styles)
        if tag_name_match:
            prefix: str | Any = tag_name_match.group(1)  # e.g., '<li'
            rest = tag_without_styles[len(prefix):]  # everything after tag name
            return f'{prefix} style="{merged_style}"{rest}'

        # Fallback: shouldn't reach here, but return original if parsing fails
        return full_tag

    # Preprocess text to fix CEWE bugs: merge duplicate style attributes
    # CEWE sometimes generates invalid XML like: <li style="..." style="...">
    # We need to merge these into a single style attribute
    text_content = re.sub(r'<\w+[^>]*>', merge_duplicate_styles, textTag.text)

    # Validate that we haven't lost any actual text content
    # Strip all style then HTML tags and compare character counts
    orig_no_style = re.sub(r'<style[^>]*>.*?</style>', '', textTag.text, flags=re.DOTALL)
    original_text_only = re.sub(r'<[^>]+>', '', orig_no_style)
    processed_text_only_no_style = re.sub(r'<style[^>]*>.*?</style>', '', text_content, flags=re.DOTALL)
    processed_text_only = re.sub(r'<[^>]+>', '', processed_text_only_no_style)

    if len(original_text_only) != len(processed_text_only):
        logging.error("=" * 80)
        logging.error("PREPROCESSING VALIDATION FAILED: Text content length changed!")
        logging.error(f"Original text-only length: {len(original_text_only)}")
        logging.error(f"Processed text-only length: {len(processed_text_only)}")
        logging.error(f"Difference: {len(processed_text_only) - len(original_text_only)} characters")
        logging.error("-" * 80)
        logging.error("Original text-only content:")
        logging.error(original_text_only)
        logging.error("-" * 80)
        logging.error("Processed text-only content:")
        logging.error(processed_text_only)
        logging.error("=" * 80)
        raise ValueError("Text preprocessing corrupted content - text length mismatch")

    try:
        htmlxml = etree.XML(text_content)
        body = htmlxml.find('.//body')
        if body is None:
            logging.warning("No <body> tag found in parsed HTML!")
    except etree.XMLSyntaxError as e:
        # Log detailed error information for debugging XML parsing issues
        logging.error("=" * 80)
        logging.error("XML PARSING ERROR in text area")
        logging.error(f"Error: {e}")
        logging.error(f"Original text content ({len(textTag.text)} characters):")
        logging.error(textTag.text)
        logging.error("-" * 80)
        logging.error(f"Preprocessed text content ({len(text_content)} characters):")
        logging.error(text_content)
        logging.error("-" * 80)

        # Try to highlight the problematic portion based on column number
        if hasattr(e, 'position') and e.position: # pylint: disable=unsubscriptable-object
            col = e.position[1] if len(e.position) > 1 else None
        else:
            # Try to extract column from error message (e.g., "column 3838")
            match = re.search(r'column (\d+)', str(e))
            col = int(match.group(1)) if match else None

        if col is not None:
            # Show context around the error (30 chars before and after)
            start = max(0, col - 30)
            end = min(len(text_content), col + 30)
            errorContext = text_content[start:end]
            marker_pos = min(30, col - start)

            logging.error(f"Context around column {col} in preprocessed text:")
            logging.error(f"  {errorContext}")
            logging.error(f"  {' ' * marker_pos}^ (error position)")

        logging.error("=" * 80)
        # Re-throw the error for now
        raise

    # Page selection and the side-of-spread filter have already run. Scanning
    # the whole album would include addresses on pages omitted from this PDF.
    state.text_urls.update(getTextUrls(body))
    bstyle = dict([kv.split(':') for kv in body.get('style').lstrip(' ').rstrip(';').split('; ')])
    try:
        bodyfs = floor(float(bstyle['font-size'].strip("pt")))
    except: # noqa: E722
        bodyfs = 12
    family = bstyle['font-family'].strip("'")
    bodyfont = getAvailableFont(family, pdf, additional_fonts, state)

    try:
        bweight = int(Dequote(bstyle['font-weight']))
    except: # noqa: E722
        bweight = 400

    # from about CEWE 8.0, approx late 2025, the textFormat element has become important
    textFormatElement = textTag.find('textFormat')
    textOutline = getTextOutline(textTag, mcf2rl)
    letterSpacing = getLetterSpacing(textFormatElement, mcf2rl)
    indentMargin = -1.0

    # Issue https://github.com/bash0/cewe2pdf/issues/58: older MCFs store all
    # four text margins in one wrapper table.  We assume there is only one
    # such table. CEWE 8.0 moved these values into textFormat, but this
    # compatibility code is still required for CEWE 7.0 and earlier albums.
    tabletmarg = tablebmarg = tablelmarg = tablermarg = 0
    table = htmlxml.find('.//body/table')
    if table is not None:
        tableStyleAttrib = table.get('style')
        if tableStyleAttrib is not None:
            tablestyle = dict([kv.split(':') for kv in
                table.get('style').lstrip(' ').rstrip(';').split('; ')])
            try:
                tabletmarg = floor(float(tablestyle['margin-top'].strip("px")))
                tablebmarg = floor(float(tablestyle['margin-bottom'].strip("px")))
                tablelmarg = floor(float(tablestyle['margin-left'].strip("px")))
                tablermarg = floor(float(tablestyle['margin-right'].strip("px")))
            except: # noqa: E722
                logging.warning(f"Ignoring invalid table margin settings {tableStyleAttrib}")
    else:
        # if there is no table, then we look for margin settings on the textFormat. Actually it looks
        # like margin settings can appear on paragraphs and spans as well, but we haven't seen values
        # other than 0 in the MCFs we have looked at, so we will ignore that issue for now.
        # And right now I don't see how VerticalIndentMargin is used, so we don't use it
        if textFormatElement is not None:
            indentMarginAttribute = textFormatElement.get('IndentMargin')
            if indentMarginAttribute is not None:
                try:
                    indentMargin = floor(float(indentMarginAttribute))
                    tabletmarg = tablebmarg = tablelmarg = tablermarg = indentMargin
                except: # noqa: E722
                    logging.warning(f"Invalid IndentMargin attribute {indentMarginAttribute}")

    leftPad = mcf2rl * tablelmarg
    rightPad = mcf2rl * tablermarg
    bottomPad = mcf2rl * tablebmarg
    topPad = mcf2rl * tabletmarg

    # Parse textFormat element for vertical centering alignment
    verticallyCenter = verticallyBottom = False
    if textFormatElement is not None:
        # Read alignment attribute to check for ALIGNVCENTER
        alignmentAttrib = textFormatElement.get('Alignment')
        if alignmentAttrib is not None:
            if 'ALIGNVCENTER' in alignmentAttrib:
                verticallyCenter = True
            elif 'ALIGNBOTTOM' in alignmentAttrib:
                verticallyBottom = True

    logging.debug(f"Text area: center=({transCx},{transCy}), dimensions={areaWidth}x{areaHeight}, topPad={topPad},"
        " bottomPad={bottomPad}, verticallyCenter={verticallyCenter}, tabletmarg={tabletmarg}, tablebmarg={tablebmarg}")

    # if this is text art, then we do the whole thing differently.
    cwtextart = area.findall('decoration/cwtextart')
    if len(cwtextart) > 0:
        processTextArt(area, areaWidth, areaHeight, areaRot, pdf, transCx, transCy, body, leftPad, topPad,
                       cwtextart, context, state)
        return

    pdf.translate(transCx, transCy)
    pdf.rotate(-areaRot)

    # When vertical centering is enabled in an MCF, we ignore the margins. The text should be
    # centered in the full area, not offset by these margins. The actual centering is performed
    # later after we know the actual text height.
    if verticallyCenter:
        logging.debug(f"Vertical centering enabled: ignoring topPad={topPad}, bottomPad={bottomPad}, indentMargin={indentMargin}")
        topPad = 0.0
        bottomPad = 0.0
        indentMargin = 0.0

    backgroundColor, textAreaAlpha = getTextBackground(area)

    # In some albums a line that just fits in CEWE wraps in the PDF. The
    # strokes can look slightly heavier than in CEWE's Qt rendering, but we
    # haven't established whether that explains the different line breaks.
    #
    # Making the frame taller keeps the text visible but leaves the word on
    # the wrong line. Try the original size first, then shrink by 1% up to
    # three times (scale = 0.99 ** n). In practice one reduction usually
    # suffices. Keep the taller frame as a last resort after the final retry.
    maxShrinkCount = 3
    iterationsToShrinkFontWhenNecessary = maxShrinkCount
    scaleFactor = 1.0
    indexEntryText = None
    firstFinalTotalHeight = 0.0
    originalFrameHeight = mcf2rl * areaHeight

    # Keep the flowables local to this box. When the list was global, text
    # left over from one box could occasionally appear in the next one.
    pdf_flowableList: list[Flowable] = []
    pdf_styleN = None

    while True:
        # ReportLab paragraphs retain their style and line breaks. Rebuild
        # them for this attempt so earlier layouts cannot leak into the PDF.
        pdf_flowableList = []
        # set default para style in case there are no spans to set it.
        pdf_styleN = CreateParagraphStyle(
            reportlab.lib.colors.black, bodyfont, bodyfs, scaleFactor, context.line_scales)
        pdf_styleN.textOutline = textOutline
        pdf_styleN.letterSpacing = letterSpacing
        textWrapProblem, indexEntryText, finalTotalHeight, frameBottomLeft_x, frameBottomLeft_y, frameHeight, frameWidth, recentText = \
            processTextCore(pdf_flowableList, pdf_styleN, None, additional_fonts, areaHeight, areaWidth,
                body, bodyfont, bodyfs, bottomPad, bstyle, bweight, family, leftPad, pdf, rightPad, topPad, scaleFactor,
                context, state, albumIndex)
        if not textWrapProblem or iterationsToShrinkFontWhenNecessary == 0:
            if not textWrapProblem:
                if scaleFactor < 1.0:
                    logging.info(f'Shrunk text to {scaleFactor:.0%} to fit frame: {extract_text_sections(recentText)}')
            else:
                # We exhausted all attempts to shrink font to fit
                WarnHeightProblem(recentText, originalFrameHeight, frameHeight, firstFinalTotalHeight)
            break
        if iterationsToShrinkFontWhenNecessary == maxShrinkCount:
            # first time, keep the ideal final total height
            firstFinalTotalHeight = finalTotalHeight
        iterationsToShrinkFontWhenNecessary -= 1
        scaleAdjustment = 0.99 # Constant.
        scaleFactor *= scaleAdjustment
        logging.debug(f'Trying to shrink font by {scaleFactor} to fit the frame without wrapping issues')

    # Each attempt rediscovers the same index term. Record only the final layout.
    if indexEntryText:
        albumIndex.AddIndexEntry(pgno, indexEntryText, pdf.getPageNumber())

    # Apply vertical centering if ALIGNVCENTER is specified. We previously set topPad and bottomPad
    # to zero. Now we have the actual text height, we can calculate the required padding to center
    # the text vertically in the area.  With these subtle calculations we can get (almost) pixel
    # perfect centering for normal fonts, and decent centering of "weird" fonts.
    if verticallyCenter and finalTotalHeight < (mcf2rl * areaHeight):
        # Original area height from XML
        originalFrameHeight = mcf2rl * areaHeight
        # Use exact text height for the frame
        # frameHeight = finalTotalHeight
        # Calculate offset to center this smaller frame in the original area
        emptySpace = originalFrameHeight - finalTotalHeight
        # CreateParagraphStyle has already applied scaleFactor to fontSize.
        # Applying it again here would obtain metrics for a font that is too small.
        a, d = pdfmetrics.getAscentDescent(pdf_styleN.fontName, pdf_styleN.fontSize)
        logging.debug(f"Font={pdf_styleN.fontName}, size={pdf_styleN.fontSize}, scaleFactor={scaleFactor:.2f}, metrics: a={a:.2f}, d={d:.2f}")
        if (a is not None and finalTotalHeight < 2*(a-d)):
            # We have a single line of text. To vertically center it, we need to re-lay it out with zero leading.
            # This seems to be the only way to get it exactly right (which is both visually preferable and something
            # that CEWE does very well). Leading is extra space designed to ensure multiple lines of text don't overlap.
            # We only have a single line, so any leading is unhelpful and messes up the centering.

            # Occasional fonts - in particular "CEWE Head" produce incorrect results for ascent and descent.
            # The ascent is larger than the fontSize. Practical experimentation shows that this seems to be
            # driven by large amounts of unaccounted for padding/leading applied on top and bottom. In this case our only
            # solution is to divide the apparent empty space equally between top and bottom. This may not
            # be pixel perfect, but it is the best we can do without more precise font information.
            weirdFont = a > pdf_styleN.fontSize

            pdf_flowableList = [] # Throw away previous layout
            # set default para style in case there are no spans to set it.
            pdf_styleN = CreateParagraphStyle(
                reportlab.lib.colors.black, bodyfont, bodyfs, scaleFactor, context.line_scales)
            pdf_styleN.textOutline = textOutline
            pdf_styleN.letterSpacing = letterSpacing
            # use forceLeading=1.0 to force minimal leading.  Even with 1.0 there is generally a bit of spare points of space
            # above the text. This is because fonts are laid out using "Em squares", which are larger than the actual glyphs.
            # So we still need to do some padding adjustment below.
            textWrapProblem, indexEntryText, finalTotalHeight, frameBottomLeft_x, frameBottomLeft_y, frameHeight, frameWidth, recentText = \
                processTextCore(pdf_flowableList, pdf_styleN, 1.0, additional_fonts, areaHeight, areaWidth, body, bodyfont, bodyfs,
                bottomPad, bstyle, bweight, family, leftPad, pdf, rightPad, topPad, scaleFactor, context, state, albumIndex)

            # Recalculate for the new height.
            emptySpace = originalFrameHeight - finalTotalHeight
            logging.debug(f"Recalc: originalFrameHeight={originalFrameHeight:.2f}, finalTotalHeight={finalTotalHeight:.2f}, emptySpace={emptySpace:.2f}")
            if weirdFont:
                topPad = emptySpace/2.0
                # Now calculate bottomPad so that total height is correct
                bottomPad = emptySpace - topPad
                logging.debug(f"Weird font, so splitting emptySpace={emptySpace:.2f} equally")
            else:
                # As above, pdf_styleN.fontSize is already the scaled size.
                heightWithLeading = pdf_styleN.fontSize
                # Note that d is negative.
                # fontH = a-d
                # Assume leading is 100% above.
                justTheLeading = heightWithLeading - a
                perceivedTextH = a  # we ignore descent for perceived height
                perceivedSpace = originalFrameHeight - perceivedTextH
                topPad = perceivedSpace/2.0 - justTheLeading
                # Now calculate bottomPad so that total height is correct
                bottomPad = emptySpace - topPad
                logging.debug(f"Top: {topPad:.2f}, justTheLeading {justTheLeading:.2f}, text {a:.2f}, desc {-d:.2f} & bottom {bottomPad:.2f} = "
                    "TOTAL {(topPad+justTheLeading+a+bottomPad):.2f} vs frameH {originalFrameHeight:.2f}")
                logging.debug(f"Single line spacing decision for vertical centering: justTheLeading={justTheLeading:.2f}, "
                    "emptySpace={emptySpace:.2f}, perceivedSpace={perceivedSpace:.2f}, perceivedTextH={perceivedTextH:.2f}, "
                    "bottomPad={bottomPad:.2f}, topPad={topPad:.2f}")

            # Note that bottomPad + topPad = perceivedSpace + d
            # So rearranging, bottomPad + topPad + a - d = perceivedSpace + a
            # (to validate our arithmetic)
        else:
            # Looks like 2 or more lines of text. Perceptual center is nearly symmetric; the
            # difference is much less significant than for single lines of text.
            verticalCenterOffset = emptySpace / 2.0
            # Technically these should both be equal, but visual perception is better
            # if we adjust them by 1.0 point in opposite directions
            bottomPad = verticalCenterOffset + 1.0
            topPad = verticalCenterOffset - 1.0
            logging.debug(f"Multi-line spacing decision for vertical centering: emptySpace={emptySpace},"
                " bottomPad={bottomPad}, topPad={topPad}, verticalCenterOffset={verticalCenterOffset:.2f}")

        logging.debug(original_text_only)
        logging.debug(f"VERTICAL CENTERING: originalFrameHeight={originalFrameHeight:.2f}, finalTotalHeight={finalTotalHeight:.2f}, "
            "emptySpace={emptySpace:.2f}")

    if verticallyBottom and finalTotalHeight < (mcf2rl * areaHeight):
        # Original area height from XML
        originalFrameHeight = mcf2rl * areaHeight
        emptySpace = originalFrameHeight - finalTotalHeight
        bottomPad = 0.0
        topPad = emptySpace
        logging.debug(f"VERTICAL BOTTOM: originalFrameHeight={originalFrameHeight:.2f}, finalTotalHeight={finalTotalHeight:.2f}, "
            "emptySpace={emptySpace:.2f}, bottomPad={bottomPad:.2f}, topPad={topPad:.2f}")

    # Now we know the padding (either because it was set long ago, or because we just calculated it for vertical placement)
    newFrame = ColorFrame(frameBottomLeft_x, frameBottomLeft_y,
        frameWidth, frameHeight,
        leftPadding=leftPad, bottomPadding=bottomPad,
        rightPadding=rightPad, topPadding=topPad,
        showBoundary=0,  # for debugging useful to set 1
        background=backgroundColor,
        alpha=textAreaAlpha
        )

    # Draw the background before the glyph shadow.  ``ColorFrame.addFromList``
    # would do both background and text together, so call its base implementation
    # below after retaining this ordering explicitly.
    if newFrame.background:
        newFrame.drawBackground(pdf)

    if hasEnabledTextShadow(area, context):
        drawTextShadow(
            pdf_flowableList, frameWidth, frameHeight,
            leftPad, bottomPad, rightPad, topPad,
            area, areaHeight, areaWidth, areaRot, pdf, context, state
        )

    # ReportLab can leave paragraphs in the list without raising an error.
    # This is why we size the frame for the entire box before drawing it.
    Frame.addFromList(newFrame, pdf_flowableList, pdf)

    for decorationTag in area.findall('decoration'):
        processDecorationBorders(decorationTag, areaHeight, areaWidth, pdf, context)

    pdf.rotate(areaRot)
    pdf.translate(-transCx, -transCy)


def processTextParas(pdf_flowableList, forceLeading, paragraphText: str, additional_fonts, body,  # noqa: C901
        bodyfont: str | Any, bodyfs: int, bstyle: dict[Any, Any], bweight: int,
        family, indexEntryText: Any | None, pdf, pdf_styleN, fontScaleFactor: float,
        unprocessed_children: set[Any], line_scales, state: ConversionState, albumIndex: AlbumIndex,
        available_text_width: float) -> tuple[Any, str]:
    """Append the paragraphs for one layout attempt to the caller's flowable list.

    Return the combined index term and recent text for overflow diagnostics.
    List processing follows separately in processTextCore.
    """
    htmlparas = body.findall(".//p")
    baseParagraphStyle = pdf_styleN
    hasParagraphBackground = any('background-color' in p.get('style', '') for p in htmlparas)

    for p in htmlparas:
        # Flowables retain their style object. Give each paragraph its own
        # background so a later paragraph cannot recolour earlier ones.
        if hasParagraphBackground:
            pdf_styleN = baseParagraphStyle.clone('cewe_paragraph',
                backColor=getHtmlBackground(ParseInlineStyle(p.get('style', ''))))
        # Mark this paragraph as processed
        unprocessed_children.discard(p)
        maxfs = 0  # cannot use the bodyfs as a default, there may not actually be any text at body size
        if p.get('align') == 'center':
            pdf_styleN.alignment = reportlab.lib.enums.TA_CENTER
        elif p.get('align') == 'right':
            pdf_styleN.alignment = reportlab.lib.enums.TA_RIGHT
        elif p.get('align') == 'justify':
            pdf_styleN.alignment = reportlab.lib.enums.TA_JUSTIFY
        else:
            pdf_styleN.alignment = reportlab.lib.enums.TA_LEFT

        # there will be a paragraph style with various attributes, most of which we do not handle.
        # But this is where the line spacing is defined, with the line-height attribute
        pLineHeight = 1.0 # normal line spacing by default
        hasExplicitLineHeight = False
        pStyleAttribute = p.get('style')
        if pStyleAttribute is not None:
            pStyle = dict([kv.split(':') for kv in
                p.get('style').lstrip(' ').rstrip(';').split('; ')])
            if 'line-height' in pStyle.keys():
                try:
                    pLineHeight = floor(float(pStyle['line-height'].strip("%")))/100.0
                    hasExplicitLineHeight = True
                except: # noqa: E722
                    logging.warning(f"Ignoring invalid paragraph line-height setting {pStyleAttribute}")
        finalLeadingFactor = line_scales.lineScaleForFont(bodyfont) * pLineHeight
        # 100% is CEWE's normal layout and retains the established ReportLab
        # auto-leading behaviour.  For a user-selected percentage, however,
        # auto-leading would partly replace the requested leading with font
        # metrics, so use the calculated value unchanged.
        useExplicitLineHeight = hasExplicitLineHeight and pLineHeight != 1.0
        autoLeading = "off" if useExplicitLineHeight else "max"

        def paragraphLeading(usefs):
            if forceLeading is not None:
                return usefs * forceLeading
            if useExplicitLineHeight:
                return LeadingForExplicitLineHeight(bodyfont, usefs, pLineHeight, line_scales)
            return usefs * finalLeadingFactor

        # Try direct tab rendering before normal Paragraph construction.  A
        # supported line is drawn by TabbedTextLine and therefore does not
        # pass its literal text through AddAlbumText below.
        htmlspans = p.findall(".*")
        tabbed_text_line = getTabbedTextLine(
            p, pdf, additional_fonts, bodyfont, bodyfs, bweight, bstyle,
            fontScaleFactor, paragraphLeading(bodyfs * fontScaleFactor),
            state, pdf_styleN.textOutline, pdf_styleN.letterSpacing)
        if (tabbed_text_line is not None and
                tabbed_text_line.wrap(available_text_width, 0)[0] <= available_text_width):
            # ReportLab's Paragraph has no real tab stops.  TabbedTextLine is
            # intentionally limited to simple, unwrapped paragraphs, but
            # positions their styled runs exactly at CEWE's 8 mm tab stops.
            pdf_flowableList.append(tabbed_text_line)
            continue

        # A tabbed paragraph rejected above joins the normal paragraph route;
        # AddAlbumText deliberately retains its older non-breaking-space tab
        # approximation while it escapes literal text. URLs are annotated only
        # after the complete PDF has been laid out.
        if len(htmlspans) < 1: # i.e. there are no spans, just a paragraph
            paragraphText = f'<para autoLeading="{autoLeading}">'
            paragraphText, maxfs = AppendItemTextInStyle(paragraphText, p.text, p, pdf,
                additional_fonts, bodyfont, bodyfs, bweight, bstyle, fontScaleFactor, state)
            paragraphText += '</para>'
            usefs = maxfs if maxfs > 0 else bodyfs
            pdf_styleN.leading = paragraphLeading(usefs) # line spacing (text + leading)
            pdf_flowableList.append(TextEffectsParagraph(paragraphText, pdf_styleN))
            originalFont = CollectItemFontFamily(p, family)
            if albumIndex.CheckForIndexEntry(originalFont, bodyfs, bstyle):
                indexEntryText = AlbumIndex.AppendIndexText(indexEntryText, p.text)

        else:
            paragraphText = f'<para autoLeading="{autoLeading}">'

            # there might be untagged text preceding a span. We have to add that to paragraphText
            # first - but we must not terminate the paragraph and add it to the flowable because
            # the first span just continues that leading text
            if p.text is not None:
                paragraphText, maxfs = AppendItemTextInStyle(paragraphText, p.text, p, pdf,
                    additional_fonts, bodyfont, bodyfs, bweight, bstyle, fontScaleFactor, state)
                usefs = maxfs if maxfs > 0 else bodyfs
                pdf_styleN.leading = paragraphLeading(usefs)  # line spacing (text + leading)

            # now run round the htmlspans
            for item in htmlspans:
                if item.tag == 'br':
                    br = item
                    # terminate the current pdf para and add it to the flow. The nbsp seems unnecessary
                    # but if it is not there then an empty paragraph goes missing :-(
                    paragraphText += '&nbsp;</para>'
                    usefs = maxfs if maxfs > 0 else bodyfs
                    pdf_styleN.leading = paragraphLeading(usefs)  # line spacing (text + leading)
                    pdf_flowableList.append(TextEffectsParagraph(paragraphText, pdf_styleN))
                    # start a new pdf para in the style of the para and add the tail text of this br item
                    paragraphText = f'<para autoLeading="{autoLeading}">'
                    paragraphText, maxfs = AppendItemTextInStyle(paragraphText, br.tail, p, pdf,
                        additional_fonts, bodyfont, bodyfs, bweight, bstyle, fontScaleFactor, state)

                elif item.tag == 'span':
                    span = item
                    spanfont, spanfs, spanweight, spanstyle = CollectFontInfo(span, pdf, additional_fonts, bodyfont,
                        bodyfs, bweight, fontScaleFactor, state)
                    
                    if span.text is not None:
                        if (not fontScaleFactor < 1.0):
                            checkCharacterSupport(
                                span.text,
                                spanfont,
                                IsBold(spanweight),
                                IsItalic(spanstyle, bstyle),
                                additional_fonts,
                                state
                            )
                    
                        maxfs = max(maxfs, spanfs)

                    paragraphText = AppendSpanStart(paragraphText, spanfont, spanfs, spanweight, spanstyle, bstyle)

                    if span.text is not None:
                        textRunContext = createTextRunContext(
                            spanfont, spanfs, spanweight, spanstyle, bstyle,
                            additional_fonts, state)
                        paragraphText = AddAlbumTextWithFontOverrides(
                            paragraphText, span.text, textRunContext)
                        originalFont = CollectItemFontFamily(span, family)
                        # Index eligibility is an authoring convention.  A small
                        # automatic shrink to make text fit must not make an
                        # otherwise matching heading disappear from the index.
                        sourceFontSize = GetUnscaledFontSize(spanstyle, bodyfs)
                        if albumIndex.CheckForIndexEntry(originalFont, sourceFontSize, spanstyle):
                            indexEntryText = AlbumIndex.AppendIndexText(indexEntryText, span.text)

                    # there might be (one or more, or only one?) line break within the span.
                    brs = span.findall(".//br")
                    if len(brs) > 0:
                        # terminate the "real" span that we started above
                        paragraphText = AppendSpanEnd(paragraphText, spanweight, spanstyle, bstyle)
                        for br in brs:
                            # terminate the current pdf para and add it to the flow
                            paragraphText += '</para>'
                            usefs = maxfs if maxfs > 0 else bodyfs
                            pdf_styleN.leading = paragraphLeading(usefs)  # line spacing (text + leading)
                            pdf_flowableList.append(TextEffectsParagraph(paragraphText, pdf_styleN))
                            # start a new pdf para in the style of the current span
                            paragraphText = f'<para autoLeading="{autoLeading}">'
                            # now add the tail text of each br in the span style
                            paragraphText, maxfs = AppendItemTextInStyle(paragraphText, br.tail, span, pdf,
                                additional_fonts, bodyfont, bodyfs, bweight,
                                bstyle, fontScaleFactor, state)
                    else:
                        paragraphText = AppendSpanEnd(paragraphText, spanweight, spanstyle, bstyle)

                    if span.tail is not None:
                        tailfont, tailfs, tailweight, tailstyle = CollectFontInfo(
                            p, pdf, additional_fonts, bodyfont, bodyfs,
                            bweight, fontScaleFactor, state)

                        if not fontScaleFactor < 1.0:
                            checkCharacterSupport(
                                span.tail,
                                tailfont,
                                IsBold(tailweight),
                                IsItalic(tailstyle, bstyle),
                                additional_fonts,
                                state
                            )

                        textRunContext = createTextRunContext(
                            tailfont, tailfs, tailweight, tailstyle, bstyle,
                            additional_fonts, state)
                        paragraphText = AddAlbumTextWithFontOverrides(
                            paragraphText, span.tail, textRunContext)
                else:
                    logging.warning(
                        f"Ignoring unhandled tag {item.tag} in text area (tag content: {etree.tostring(item, encoding='unicode')[:100]}...)")

            # try to create a paragraph with the current text and style. Catch errors.
            try:
                paragraphText += '</para>'
                usefs = maxfs if maxfs > 0 else bodyfs
                pdf_styleN.leading = paragraphLeading(usefs)  # line spacing (text + leading)
                pdf_flowableList.append(TextEffectsParagraph(paragraphText, pdf_styleN))
            except Exception:
                logging.exception('Exception')
    return indexEntryText, paragraphText

def processTextCore(pdf_flowableList, pdf_styleN, forceLeading, additional_fonts, areaHeight, areaWidth, body, bodyfont: str | Any, bodyfs: int,
                    bottomPad: float | int | Any, bstyle: dict[Any, Any], bweight: int, family,
                    leftPad: float | int | Any, pdf, rightPad: float | int | Any, topPad: float | int | Any,
                    fontScaleFactor: float, context: RenderContext, state: ConversionState, albumIndex: AlbumIndex) -> \
        tuple[bool, str | Any, float | int | Any, float | Any, float | Any, float | Any, float | int | Any, str | Any]:

    """Measure one layout of a text box at the requested font scale.

    Populate the list of ReportLab objects that the caller can draw. Return
    both an overflow flag and a frame large enough for this attempt, so the
    caller can retry at a smaller scale or keep the result without clipping.
    """
    mcf2rl = context.mcf_to_reportlab

    # ColorFrame owns the area background; individual paragraphs and runs may
    # additionally carry HTML background colours.
    pdf_styleN.leading = bodyfs * fontScaleFactor

    # There may be multiple "index entry" paragraphs in the text area.
    # Concatenating them to just one index entry seems to work in practice
    indexEntryText = None
    # Keep track of recent text so we can provide informative errors.
    recentParagraphText = ''

    # A direct-drawing tab line cannot wrap.  Only use it when all of its
    # 8 mm tab stops stay inside the same usable text width as a Paragraph.
    availableTextWidth = mcf2rl * areaWidth - leftPad - rightPad

    # Track all direct children of body to validate we process everything
    all_body_children = list(body)
    unprocessed_children = set(all_body_children)  # Will remove elements as we process them

    indexEntryText, recentParagraphText = processTextParas(pdf_flowableList, forceLeading, recentParagraphText,
        additional_fonts, body, bodyfont, bodyfs, bstyle, bweight, family, indexEntryText, pdf, pdf_styleN,
        fontScaleFactor, unprocessed_children, context.line_scales, state, albumIndex, availableTextWidth)

    recentParagraphText = processTextLists(pdf_flowableList, forceLeading, recentParagraphText, additional_fonts,
        body, bodyfont, bodyfs, bstyle, bweight, pdf, pdf_styleN, fontScaleFactor, unprocessed_children,
        context.line_scales, state)

    # The <table> tag contains margin info, not actual content - mark it as processed
    table = body.find('table')
    if table is not None:
        unprocessed_children.discard(table)

    # Validate: warn about any body children that we didn't process
    if unprocessed_children:
        logging.warning("=" * 80)
        logging.warning("TEXT CONTENT BEING SILENTLY IGNORED!")
        logging.warning(f"Found {len(unprocessed_children)} unprocessed elements as direct children of <body>:")
        for child in unprocessed_children:
            child_text = ''.join(child.itertext())[:100]  # Get text content, first 100 chars
            logging.warning(f"  Ignoring <{child.tag}> with {len(list(child))} children")
            logging.warning(f"    Text content preview: {child_text}")
            logging.warning(f"    XML: {etree.tostring(child, encoding='unicode')[:200]}...")
        logging.warning("=" * 80)

    # Add a frame object that can contain multiple paragraphs. Margins (padding) are specified in
    # the editor in mm, arriving in the mcf in 1/10 mm, but appearing in the html with the unit "px".
    # This is a bit strange, but ignoring the "px" and using mcf2rl seems to work ok.
    frameWidth = mcf2rl * areaWidth
    frameHeight = mcf2rl * areaHeight
    frameBottomLeft_x = -0.5 * frameWidth
    frameBottomLeft_y = -0.5 * frameHeight

    finalTotalHeight = topPad + bottomPad # built up in the text height check loop
    finalTotalWidth = frameWidth # should never be exceeded in the text height check loop
    availableTextHeight = frameHeight - topPad - bottomPad
    availableTextWidth = frameWidth - leftPad - rightPad

    # Paragraphs share one frame. Each one may fit on its own while the
    # combined height, including top and bottom padding, exceeds the box.
    for flowableListItem in pdf_flowableList:
        neededTextWidth, neededTextHeight = flowableListItem.wrap(availableTextWidth, availableTextHeight)
        finalTotalHeight += neededTextHeight
        availableTextHeight -= neededTextHeight
        if neededTextWidth > availableTextWidth:
            # I have never seen this happen, but check anyway
            logging.error('A set of paragraphs too wide for its frame. INTERNAL ERROR!')
            finalTotalWidth = neededTextWidth + leftPad + rightPad

    # Background padding needs actual neighbouring glyph bounds, available
    # only after all flowables have wrapped. This changes painting, not sizing.
    setParagraphHighlightLimits(pdf_flowableList)

    # ReportLab and CEWE can differ by a fraction of a point in their font
    # metrics. Do not reduce the font merely to correct such an invisible
    # vertical discrepancy; the frame is enlarged by that small amount below.
    fitTolerance = 0.5  # points, approximately 0.18 mm
    heightOverflow = finalTotalHeight - frameHeight
    # Overflow is a clue, not proof of an extra line. A small difference in
    # character widths could push the last word over the edge. With mixed
    # font sizes, differences in line spacing could also account for the
    # extra height even when the words break at the same places.
    textWrapProblem = heightOverflow > fitTolerance
    if heightOverflow > 0 and not textWrapProblem:
        logging.debug(
            f"Text frame exceeds its height by {heightOverflow:.2f} points "
            f"(within {fitTolerance:.2f}-point tolerance); not shrinking"
        )
    if textWrapProblem:
        # processAreaTextTag decides whether to retry. Return a usable frame
        # even on overflow so the last attempt can draw every line.
        frameHeight = finalTotalHeight
    else:
        frameHeight = max(frameHeight, finalTotalHeight)

    frameWidth = max(frameWidth, finalTotalWidth)
    return textWrapProblem, indexEntryText, finalTotalHeight, frameBottomLeft_x, frameBottomLeft_y, frameHeight, frameWidth, recentParagraphText
