"""Shared text-background colour/opacity and TextArt ring painting."""

import logging

from reportlab.lib.colors import toColor
from reportlab.platypus import paragraph as reportlabParagraph

from decorations.colorUtils import ReorderColorBytesMcf2Rl


# Empirical allowance from visual comparison with CEWE: metric-tight blocks
# touch the ascenders/descenders. Scale the font-metric height, sharing the
# extra equally above and below. This is a painting calibration, not an MCF setting
# or a change to line leading. Keep span and paragraph backgrounds consistent
# by applying this single constant only after calculating the real baselines.
HTML_HIGHLIGHT_HEIGHT_SCALE = 1.2


def _paragraphLineMetrics(paragraph):
    """Return the baseline, ascent and descent of each already-wrapped line.

    CEWE accepts browser-pasted HTML backgrounds even though its own editing
    controls do not create all of them. Our CEWE comparison shows tighter
    bounds around the lettering. ReportLab paints span backgrounds from the
    baseline up to the nominal point size, and down through the remaining leading.
    This leaves surplus colour above typical fonts such as Liberation Sans.

    Resolved font metrics define the bounds; HTML_HIGHLIGHT_HEIGHT_SCALE adds
    the small empirical allowance. Only background painting uses these bounds;
    wrapping, leading, glyph placement and text-area geometry remain ReportLab's work.

    The baseline calculation follows Paragraph.drawPara/_putFragLine. The
    5/6 and 1/6 split below is ReportLab's own allocation of automatic leading,
    not a CEWE calibration. Keep it in step with that implementation when
    updating ReportLab; the rendering tests check mixed-size wrapped text.
    """
    wrapped = paragraph.blPara
    lines = wrapped.lines if wrapped.kind else [wrapped] * len(wrapped.lines)
    if not lines:
        return []
    first = lines[0]
    offset = first.fontSize if reportlabParagraph.paraFontSizeHeightOffset else first.ascent
    baseline = paragraph.height - offset
    autoLeading = getattr(paragraph, 'autoLeading', getattr(paragraph.style, 'autoLeading', ''))
    leading = paragraph.style.leading
    metrics = []
    previousBottom = None
    for line in lines:
        if wrapped.kind and autoLeading in ('min', 'max'):
            ascent, descent = line.ascent, -line.descent
            if autoLeading == 'max':
                ascent = max(ascent, leading * 5 / 6)
                descent = max(descent, leading / 6)
            if previousBottom is not None:
                baseline = previousBottom - ascent
            previousBottom = baseline - descent
        metrics.append((baseline, line.ascent, line.descent))
        if not wrapped.kind:
            step = leading
            if autoLeading == 'max':
                step = max(step, line.ascent - line.descent)
            elif autoLeading == 'min':
                step = line.ascent - line.descent
            baseline -= step
        elif autoLeading not in ('min', 'max'):
            baseline -= leading
    return metrics


def setParagraphHighlightLimits(flowables):
    """Share free vertical space between neighbouring, already-wrapped paragraphs.

    A flowable's height is a layout allocation, not its glyph bounds. A font's
    descenders can lie below that allocation, so capping colour at zero removes
    all bottom breathing room. Conversely, unrestricted padding can erase the
    preceding paragraph, because Frame paints each flowable's background and
    text before starting the next one.

    The text-area pipeline stacks wrapped flowable heights with zero paragraph
    spacing. Express their actual first/last line bounds in that common space,
    then share each free gap equally. Missing neighbours impose no limit;
    non-paragraph flowables conservatively occupy their full allocation. Keep
    this placement assumption in step with processTextCore's height accounting.
    These limits belong to flowables, never their potentially shared styles.
    """
    if not any(isinstance(item, reportlabParagraph.Paragraph)
            and (item.style.backColor or 'backcolor=' in (item.text or '')) for item in flowables):
        return
    positions = []
    origin = 0
    for item in flowables:
        origin -= item.height
        lines = _paragraphLineMetrics(item) if isinstance(item, reportlabParagraph.Paragraph) else []
        top, bottom = origin + item.height, origin
        if lines:
            top = origin + lines[0][0] + lines[0][1]
            bottom = origin + lines[-1][0] + lines[-1][2]
        positions.append((item, origin, top, bottom))
    for index, (item, origin, top, bottom) in enumerate(positions):
        if not isinstance(item, reportlabParagraph.Paragraph):
            continue
        upper = top + max(0, (positions[index - 1][3] - top) / 2) if index else float('inf')
        lower = (bottom - max(0, (bottom - positions[index + 1][2]) / 2)
            if index + 1 < len(positions) else -float('inf'))
        item.highlight_limits = upper - origin, lower - origin


def paragraphHighlightMetrics(paragraph):
    """Add breathing room, sharing actual gaps with neighbouring text lines."""
    lines = _paragraphLineMetrics(paragraph)
    upper, lower = getattr(paragraph, 'highlight_limits', (float('inf'), -float('inf')))
    metrics = []
    for index, (baseline, ascent, descent) in enumerate(lines):
        top, bottom = baseline + ascent, baseline + descent
        topLimit = ((lines[index - 1][0] + lines[index - 1][2] + top) / 2
            if index else upper)
        bottomLimit = ((bottom + lines[index + 1][0] + lines[index + 1][1]) / 2
            if index + 1 < len(lines) else lower)
        padding = (ascent - descent) * (HTML_HIGHLIGHT_HEIGHT_SCALE - 1) / 2
        # Restrict the empirical allowance, not the font bounds themselves.
        # Tight/overlapping text retains its original geometry and gets no
        # additional colour in a gap that does not actually exist.
        above = min(padding, max(0, topLimit - top))
        below = min(padding, max(0, bottom - bottomLimit))
        metrics.append((baseline, ascent + above, descent - below))
    return metrics


class HighlightTextCanvas:  # pylint: disable=too-few-public-methods
    """A local view of a canvas that adjusts only native span-background rects.

    Paragraph already knows the horizontal bounds, including justification and
    letter spacing. Keep that work. Its private _do_post_text hook sends filled
    rectangles through PDFTextObject._canvas while XtraState.backColors is
    populated. Intercept just those rectangles and replace their vertical
    bounds with the current line's metrics. All other operations are delegated.

    This adapter belongs to one text object. It does not patch a shared canvas,
    ReportLab globals or PDF text commands, so other paragraphs and renderer
    processes are unaffected. Review this narrow protocol on ReportLab upgrades.
    """

    def __init__(self, canvas, textObject, metrics):
        self._canvas = canvas
        self._text_object = textObject
        self._metrics = metrics

    def __getattr__(self, name):
        return getattr(self._canvas, name)

    def rect(self, x, y, width, height, stroke=1, fill=0):
        """Retain native widths and replace only a highlight's vertical box."""
        state = getattr(self._text_object, 'XtraState', None)
        if fill and not stroke and state is not None and state.backColors and self._metrics:
            # Some lines have no highlight, so counting rectangle calls would
            # choose the wrong font metrics after an unhighlighted line.
            baseline, ascent, descent = min(self._metrics, key=lambda line: abs(line[0] - state.cur_y))
            # ReportLab's cached cur_y can differ slightly from the actual
            # text baseline after a mixed-size line. Use the baseline derived
            # from its automatic-leading placement, not that cached value.
            y = baseline + descent
            height = ascent - descent
        return self._canvas.rect(x, y, width, height, stroke=stroke, fill=fill)


def getHtmlBackground(style):
    """Read HTML/CSS colours independently of CEWE's area-wide ARGB format."""
    value = style.get('background-color')
    if value is None:
        return None
    try:
        # ReportLab replaces its toColor class with a callable singleton;
        # Pylint mistakes this instance call for construction of that class.
        color = toColor(value)  # pylint: disable=too-many-function-args
    except (ValueError, TypeError):
        logging.warning(f'Ignoring invalid HTML text background colour {value!r}')
        return None
    return color if color.alpha != 0 else None  # pylint: disable=no-member


def getTextBackground(area):
    """Return the background colour and separate decoration opacity."""
    textAreaAlpha = 1.0
    for decorationTag in area.findall('decoration'):
        alphaText = decorationTag.get('alpha')
        if alphaText is not None:
            try:
                textAreaAlpha = float(alphaText)
            except ValueError:
                logging.warning(f"Ignoring invalid text-area alpha setting {alphaText!r}")
            else:
                if not 0.0 <= textAreaAlpha <= 1.0:
                    logging.warning(f"Clamping text-area alpha setting {alphaText!r} to 0..1")
                    textAreaAlpha = max(0.0, min(1.0, textAreaAlpha))

    backgroundColor = None
    backgroundColorAttrib = area.get('backgroundcolor')
    if backgroundColorAttrib is not None:
        backgroundColor = ReorderColorBytesMcf2Rl(backgroundColorAttrib)
    return backgroundColor, textAreaAlpha


def drawTextArtBackground(pdf, area, radiusX, radiusY, circleCenterY, bandWidth):
    """Paint the complete ring behind curved text, leaving its centre transparent."""
    backgroundColor, textAreaAlpha = getTextBackground(area)
    if backgroundColor is None or backgroundColor.alpha == 0 or textAreaAlpha == 0:
        return
    if radiusY is None:
        radiusY = radiusX
    if radiusX <= 0 or radiusY <= 0 or bandWidth <= 0:
        return

    # The editor's default 490-unit / 18-point example has an inner radius
    # of 171 and an outer radius of 245 MCF units. Its 74-unit band is the
    # same font-sized top inset used to anchor the text curve. Keep the full
    # ring even when the text occupies only a short arc.
    outerX, outerY = radiusX + bandWidth, radiusY + bandWidth
    pdf.saveState()
    pdf.setFillColor(backgroundColor, alpha=backgroundColor.alpha * textAreaAlpha)
    path = pdf.beginPath()
    path.ellipse(-outerX, circleCenterY - outerY, 2 * outerX, 2 * outerY)
    path.ellipse(-radiusX, circleCenterY - radiusY, 2 * radiusX, 2 * radiusY)
    # Even-odd filling punches a real hole: painting it white would hide any
    # photograph or coloured page underneath, and breaks transparency.
    pdf.drawPath(path, stroke=0, fill=1, fillMode=0)
    pdf.restoreState()
