"""CEWE live map instructions are recognised, but cannot be rendered."""

from pathlib import Path
import sys

from lxml import etree
import pymupdf
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from conversion.mcfAudit import auditMcfContent, reportMcfFindings
from conversion.preparedRendering import PreparedAlbum


ALBUM = Path(__file__).with_name('TestMapInclusion.mcf')


def test_live_maps_warn_once_and_keep_surrounding_text(caplog, monkeypatch):
    monkeypatch.chdir(ROOT)
    with PreparedAlbum(ALBUM) as album:
        for doublePages in (False, True):
            result = album.render_pdf([2, 3, 4, 5], keep_double_pages=doublePages)
            with pymupdf.open(stream=result.pdf_bytes, filetype='pdf') as pdf:
                assert len(pdf) == (2 if doublePages else 4)
                text = ''.join(page.get_text() for page in pdf)
                for title in ('Base map', 'Map styling', 'GPX track', 'Flight path'):
                    assert title in text
    warning, = [message for message in caplog.messages if 'CEWE live maps' in message]
    assert '4 live maps on MCF double pages 2/3 and 4/5' in warning
    assert 'PDF omits live maps' in warning
    assert 'ordinary images' in warning
    assert 'Unrecognised or unexpected MCF content' not in caplog.text


@pytest.mark.parametrize('number, pages, location', [
    (2, 26, 'MCF double page 2/3'),
    (26, 26, 'MCF pagenr 26'),
    (0, 26, 'MCF pagenr 0'),
    (2, 0, 'MCF pagenr 2'),
])
def test_map_locations_preserve_other_findings(number, pages, location, caplog):
    root = etree.fromstring(f'<fotobook><page pagenr="{number}">'
        '<area areatype="osm"><osm/><future/></area></page></fotobook>')
    reportMcfFindings(auditMcfContent(root), pages)
    assert f'1 live map on {location}.' in caplog.text
    assert 'Unknown element area/future' in caplog.text
    assert 'Unknown element area/osm' not in caplog.text
