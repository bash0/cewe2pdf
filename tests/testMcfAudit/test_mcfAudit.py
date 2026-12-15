"""Exercise discovery separately from the renderer and its PDF comparisons."""

from pathlib import Path
import sys

from lxml import etree
from PIL import Image
import pymupdf
import pytest

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS.parent))
from conversion.mcfAudit import auditMcfContent, reportMcfFindings
from conversion.preparedRendering import PreparedAlbum
from infrastructure.mcfx_archive import extract_mcfx


def _fixtureAlbums():
    # Include calendar subfolders and the source XML of the extraction fixture.
    # Avoid generated extractions, temporary experiments and album resources.
    for pattern in ('test*/*', 'unittest*/*', 'testCalendar/*/*', 'testMcfxExtraction/McfOriginals/*'):
        for path in sorted(TESTS.glob(pattern)):
            # Windows also matches TestMapInclusion under test*. Its dedicated
            # test expects a warning because the PDF omits the maps.
            if path.name == 'TestMapInclusion.mcf':
                continue
            if path.suffix in ('.mcf', '.mcfx') and ' - Copy' not in path.name:
                yield path


@pytest.mark.parametrize('album', list(_fixtureAlbums()), ids=lambda path: path.name)
def test_known_albums_are_quiet(album, tmp_path, caplog):
    if album.suffix == '.mcfx':
        album = extract_mcfx(album, tmp_path / 'unpacked').mcf_path
    report = auditMcfContent(etree.parse(str(album)).getroot())
    assert report == {}
    reportMcfFindings(report)
    assert not caplog.records


def test_grouped_findings_do_not_disclose_content(caplog):
    book = etree.fromstring(b"""<fotobook>
      <page pagenr="4"><!-- comment --><drawing/><area areatype="imagearea"/>
        <area areatype="panoramaarea"><future/><image filename="private.jpg" brightness="secret">
          <effect>private caption</effect><effect/></image></area></page>
      <page pagenr="3"><area areatype="imagebackgroundarea">
        <imagebackground contrast="secret"><effect/></imagebackground></area><drawing/></page>
      <page pagenr="2"><drawing/></page><page pagenr="10"><drawing/></page>
      <page><drawing/><area/></page></fotobook>""")
    report = auditMcfContent(book)
    assert report[('Unknown element', 'image/effect')] == {4: 2}
    reportMcfFindings(report)
    message, = caplog.messages
    assert 'page/drawing (5 occurrences, MCF pagenr 2-4, 10, unnumbered)' in message
    for name in ('panoramaarea', 'area/future', 'image/@brightness', 'imagebackground/@contrast',
            'imagebackground/effect', 'Missing content imagearea/image', 'Missing attribute area/@areatype'):
        assert name in message
    assert 'secret' not in message and 'private' not in message
    assert not auditMcfContent(etree.fromstring(b'<fotobook><page/></fotobook>'))


def test_long_reports_are_bounded(caplog):
    root = etree.Element('fotobook')
    for number in range(0, 40, 2):
        page = etree.SubElement(root, 'page', pagenr=str(number))
        etree.SubElement(page, 'drawing')
        etree.SubElement(page, f'feature{number}')
    reportMcfFindings(auditMcfContent(root))
    message, = caplog.messages
    assert '0, 2, 4, 6, 8, 10, 12, 14, ...' in message
    assert message.endswith('1 other finding')


def test_preparation_warns_once_and_preserves_photo(tmp_path, caplog):
    with Image.new('RGB', (100, 100), 'red') as photo:
        photo.save(tmp_path / 'photo.png')
    path = tmp_path / 'album.mcf'
    path.write_text("""<fotobook productname="MEM3" imagedir=""><articleConfig totalpages="3"/>
        <page type="normalpage" pagenr="1"><bundlesize width="600" height="600"/>
          <area areatype="futurearea">
            <position left="0" top="0" width="100" height="100" rotation="0"/>
            <image filename="photo.png"><cutout left="0" top="0" scale="1"/></image>
          </area></page>
        <page type="normalpage" pagenr="2"><unselected/></page>
        <page type="normalpage" pagenr="3"/></fotobook>""", encoding='utf-8')
    with PreparedAlbum(path) as album:
        for _ in range(2):
            result = album.render_pdf([1])
            with pymupdf.open(stream=result.pdf_bytes, filetype='pdf') as pdf:
                assert pdf[0].get_images()
    warning, = [text for text in caplog.messages if 'unexpected MCF content' in text]
    assert 'futurearea' in warning and 'page/unselected' in warning
