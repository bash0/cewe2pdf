"""Optional video QR codes: CEWE stores placement, but not the hosted URL."""

import logging
from urllib.parse import unquote, urlsplit

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing

from conversion.mcfNumbers import mcfFloat


def _videoName(filename):
    """Use portable basenames, independent of the machine that made the album."""
    return unquote(filename.replace('\\', '/').rsplit('/', 1)[-1]).casefold()


def loadVideoOriginalNames(fotobook):
    """Retain original file locations even when no QR links are configured."""
    return {_videoName(copy.get('id', '')): original.get('id')
        for original in fotobook.findall('fotoRelationships/foto')
        for copy in original.findall('foto') if original.get('id')}


def loadQrCodeLinks(configuration, fotobook):
    """Match configured original or stored video names once for all renderers."""
    if not configuration.has_section('QRCODES'):
        return {}
    videos = {_videoName(area.get('filename', ''))
        for area in fotobook.findall('.//area[@areatype="qrcodearea"]')}
    aliases = {name: {name} for name in videos}
    for stored, original in loadVideoOriginalNames(fotobook).items():
        if stored in videos:
            aliases.setdefault(_videoName(original), set()).add(stored)

    links = {}
    # ConfigParser includes DEFAULT values in every section. They are converter
    # settings, not video names. Read raw URLs so percent escapes are unchanged.
    for name, url in configuration.items('QRCODES', raw=True):
        if name in configuration.defaults():
            continue
        key = _videoName(name)
        matches = aliases.get(key, set())
        if len(matches) != 1:
            reason = 'matches multiple videos; use the stored filename' if matches else 'matches no video'
            logging.warning(f'[QRCODES] {name}: {reason}.')
            continue
        url = url.strip()
        try:
            valid = urlsplit(url).scheme in ('http', 'https') and bool(urlsplit(url).netloc)
        except ValueError:
            valid = False
        if not valid:
            logging.warning(f'[QRCODES] {name}: expected an absolute HTTP or HTTPS URL; ignoring entry.')
            continue
        stored = next(iter(matches))
        # A stored filename is the explicit choice if both aliases are supplied.
        if stored not in links or key == stored:
            links[stored] = url
    return links


def drawVideoQrCode(area, pdf, centre, size, pageNumber, context):
    """Draw a square vector code with its quiet zone, plus a clickable link."""
    filename = area.get('filename', '')
    # The original location is useful to album users; the safecontainer name
    # is only an internal import identifier. Relationships can be absent.
    video = unquote(context.qr_video_names.get(_videoName(filename), filename))
    url = context.qr_code_links.get(_videoName(filename))
    if url is None:
        logging.warning(f'Page {pageNumber}: video QR code omitted for {video!r}; '
            'no link configured in [QRCODES].')
        return
    width, height = (value * context.mcf_to_reportlab for value in size)
    side = min(width, height)
    if side <= 0:
        logging.warning(f'Page {pageNumber}: video QR code has invalid dimensions for {video!r}.')
        return
    code = QrCodeWidget(url)
    x0, y0, x1, y1 = code.getBounds()
    drawing = Drawing(side, side, transform=[side / (x1 - x0), 0, 0,
        side / (y1 - y0), -x0 * side / (x1 - x0), -y0 * side / (y1 - y0)])
    drawing.add(code)
    pdf.saveState()
    try:
        pdf.translate(*centre)
        pdf.rotate(-mcfFloat(area.find('position'), 'rotation', '0'))
        # White behind the complete code preserves the quiet zone on photos
        # and coloured page backgrounds. Keep it square in non-square areas.
        pdf.setFillColorRGB(1, 1, 1)
        pdf.rect(-side / 2, -side / 2, side, side, stroke=0, fill=1)
        renderPDF.draw(drawing, pdf, -side / 2, -side / 2)
        pdf.linkURL(url, (-side / 2, -side / 2, side / 2, side / 2), relative=1, thickness=0)
    finally:
        pdf.restoreState()
