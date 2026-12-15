"""Report unfamiliar page content once per album without changing rendering."""

from collections import Counter
import logging
import re

from conversion.pageSelection import describePageRanges


_MAX_FINDINGS = 20
_MAX_RANGES = 8
_LIVE_MAP = ('Unsupported area', 'osm')

# Recognition only means we have investigated the structure. For example,
# smart layouts describe editor state and the spine logo is deliberately omitted.
# See documents/CodexAnalysis/MCF_DATA_AUDIT.md for the underlying evidence.
_AREA_CONTENT = {
    'osm': 'osm',
    'textarea': 'text',
    'spinetextarea': 'text',
    'imagearea': 'image',
    'imagebackgroundarea': 'imagebackground',
    'calendariumarea': 'calendararea',
    'clipartarea': 'clipart',
    'spinelogoarea': 'clipart',
    'smartlayoutarea': 'smartlayout',
    'qrcodearea': None,  # The video reference is on the area itself.
}
_PAGE_CHILDREN = frozenset(('area', 'background', 'bundlesize', 'designElementIDs'))
_AREA_CHILDREN = frozenset(('position', 'decoration', 'designElementIDs')) | frozenset(
    tag for tag in _AREA_CONTENT.values() if tag)
_IMAGE_CHILDREN = frozenset(('cutout', 'quality', 'ClipartConfiguration'))
_IMAGE_ATTRIBUTES = frozenset(('filename', 'useABK', 'passepartoutDesignElementId', 'backgroundPosition'))

# Count repeated findings even on the same page. None denotes an absent or
# unreadable MCF page number. The report never retains XML nodes or photo data.
McfAuditReport = dict[tuple[str, str], Counter[int | None]]


def _name(value):
    """Keep namespace URLs and arbitrary attribute values out of diagnostics."""
    if value.startswith('{'):
        value = value.rsplit('}', 1)[-1]
        return f'{{namespace}}{value[:80]}'
    if re.fullmatch(r'[\w.-]{1,80}', value):
        return value
    return '(invalid name)'


def _areaFindings(area):
    areaType = area.get('areatype')
    if areaType == 'osm':
        # One omitted map per area, regardless of how many tracks it contains.
        yield _LIVE_MAP
    elif not areaType:
        yield 'Missing attribute', 'area/@areatype'
    elif areaType not in _AREA_CONTENT:
        yield 'Unknown area type', _name(areaType)
    else:
        expected = _AREA_CONTENT[areaType]
        if expected and area.find(expected) is None:
            yield 'Missing content', f'{areaType}/{expected}'

    # A new area type may still contain an ordinary, renderable photograph.
    for child in area:
        if not isinstance(child.tag, str):  # Comments and processing instructions.
            continue
        if child.tag not in _AREA_CHILDREN:
            yield 'Unknown element', f'area/{_name(child.tag)}'
        elif child.tag in ('image', 'imagebackground'):
            for attribute in child.keys():
                if attribute not in _IMAGE_ATTRIBUTES:
                    yield 'Unknown attribute', f'{child.tag}/@{_name(attribute)}'
            for element in child:
                if isinstance(element.tag, str) and element.tag not in _IMAGE_CHILDREN:
                    yield 'Unknown element', f'{child.tag}/{_name(element.tag)}'


def auditMcfContent(fotobook) -> McfAuditReport:
    """Inspect stored pages once, independent of page selection and spread layout."""
    report: McfAuditReport = {}
    for page in fotobook.findall('page'):
        number = page.get('pagenr', '')
        try:
            pageNumber = int(number)
        except ValueError:
            pageNumber = None
        for child in page:
            if child.tag == 'area':
                for finding in _areaFindings(child):
                    report.setdefault(finding, Counter())[pageNumber] += 1
            elif isinstance(child.tag, str) and child.tag not in _PAGE_CHILDREN:
                finding = ('Unknown element', f'page/{_name(child.tag)}')
                report.setdefault(finding, Counter())[pageNumber] += 1
    return report


def _mapLocations(counts, albumPages):
    # Only interior even-numbered album records describe a pair. Do not
    # invent a facing page for the final page, a cover or another product.
    numbers = sorted(number for number in counts if number is not None)
    spreadStarts = range(2, albumPages, 2)
    if numbers and None not in counts and all(number in spreadStarts for number in numbers):
        pairs = [f'{number}/{number + 1}' for number in numbers[:_MAX_RANGES]]
        if len(numbers) > _MAX_RANGES:
            return 'MCF double pages ' + ', '.join(pairs) + ', ...'
        if len(pairs) == 1:
            return f'MCF double page {pairs[0]}'
        return 'MCF double pages ' + ', '.join(pairs[:-1]) + ' and ' + pairs[-1]
    return 'MCF pagenr ' + _pageLocations(counts)


def _pageLocations(counts):
    ranges = describePageRanges(number for number in counts if number is not None)
    if None in counts:
        ranges.append('unnumbered')
    locations = ', '.join(ranges[:_MAX_RANGES])
    if len(ranges) > _MAX_RANGES:
        locations += ', ...'
    return locations


def reportMcfFindings(report: McfAuditReport, albumPages=0):
    """Warn about omitted maps separately from unfamiliar content."""
    if _LIVE_MAP in report:
        report = report.copy()
        maps = report.pop(_LIVE_MAP)
        count = maps.total()
        noun = 'map' if count == 1 else 'maps'
        logging.warning(
            f'CEWE live maps are not supported. This album contains {count} live {noun} '
            f'on {_mapLocations(maps, albumPages)}. The PDF omits live maps. '
            'To include them, insert finished maps as ordinary images.')
    if not report:
        return
    lines = ['Unrecognised or unexpected MCF content in the whole album. '
        'Some features may be missing from the PDF.']
    for (category, name), counts in sorted(report.items())[:_MAX_FINDINGS]:
        locations = _pageLocations(counts)
        count = counts.total()
        noun = 'occurrence' if count == 1 else 'occurrences'
        lines.append(f'  {category} {name} ({count} {noun}, MCF pagenr {locations})')
    remaining = len(report) - _MAX_FINDINGS
    if remaining > 0:
        noun = 'finding' if remaining == 1 else 'findings'
        lines.append(f'  ... and {remaining} other {noun}')
    logging.warning('\n'.join(lines))
