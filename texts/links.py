"""Find literal album web addresses and add invisible PDF link annotations."""

import logging
import re

import pymupdf


_URL = re.compile(r'https?://[^\s<]+', re.IGNORECASE)
_TRAILING_PUNCTUATION = '.,;:!'


def getTextUrls(body):
    """Collect literal addresses across inline styles but never across paragraphs."""
    urls = set()
    for paragraph in body.findall('.//p') or [body]:
        urls.update(_urlsInText(_textWithBreaks(paragraph)))
    return urls


def _textWithBreaks(element):
    """Join inline text while retaining explicit HTML line breaks."""
    textParts = [element.text or '']
    for child in element:
        if not isinstance(child.tag, str):  # XML comments have no visible content.
            textParts.append(child.tail or '')
            continue
        if child.tag.lower() == 'br':
            textParts.append('\n')
        else:
            textParts.append(_textWithBreaks(child))
        textParts.append(child.tail or '')
    return ''.join(textParts)


def addWebLinksToPdf(pdfFileName, urls):
    """Overlay external-link rectangles without changing rendered text."""
    if not urls:
        return 0

    renderedPdf = pymupdf.open(pdfFileName)
    missing = set(urls)
    linkCount = 0
    try:
        for page in renderedPdf.pages():
            words = page.get_text('words', sort=True)
            for url in urls:
                for rects in _findUrlRectangles(words, url):
                    # A PDF link annotation has one rectangular hit area.
                    # Keeping one annotation per wrapped URL makes link lists
                    # in readers such as MJ PDF show duplicate destinations.
                    # Its enclosing rectangle is a slightly more generous
                    # hit target in return for representing one logical URL
                    # as one logical PDF link.
                    page.insert_link({
                        'kind': pymupdf.LINK_URI,
                        'from': _enclosingRectangle(rects),
                        'uri': url,
                    })
                    missing.discard(url)
                    linkCount += 1
        if linkCount:
            renderedPdf.save(pdfFileName, incremental=True, encryption=0)
    finally:
        renderedPdf.close()

    for url in sorted(missing):
        logging.warning(f'Could not locate visible PDF text for web address {url}')
    if linkCount:
        logging.info(f'PDF web links added: {linkCount}')
    return linkCount


def _urlsInText(text):
    return {_stripTrailingPunctuation(url) for url in _URL.findall(text)}


def _stripTrailingPunctuation(url):
    """Discard prose punctuation without losing brackets which belong to a URL."""
    url = url.rstrip(_TRAILING_PUNCTUATION)
    for closing, opening in ((')', '('), (']', '['), ('}', '{')):
        while url.endswith(closing) and url.count(closing) > url.count(opening):
            url = url[:-1]
    return url


def _enclosingRectangle(rectangles):
    """Return the smallest rectangle containing all visible URL fragments."""
    enclosingRectangle = pymupdf.Rect(rectangles[0])
    for rectangle in rectangles[1:]:
        enclosingRectangle.include_rect(rectangle)
    return enclosingRectangle


def _findUrlRectangles(words, url):
    """Yield groups of PDF word rectangles spelling visible occurrences of ``url``."""
    # PDF readers can report the tiny slash-break spaces as separate words or
    # text blocks. Match the exact URL in the page's reading order across those
    # boundaries; any unrelated word interrupts the match.
    for startIndex, word in enumerate(words):
        # A styled URL can touch its preceding opening parenthesis. PyMuPDF
        # then returns one word such as ``(https:/``. Start matching at the
        # scheme rather than requiring the PDF word to start with it.
        wordText = word[4]
        schemeStart = wordText.lower().find('http')
        if schemeStart < 0:
            continue
        firstFragment = wordText[schemeStart:]
        if _stripTrailingPunctuation(firstFragment) == url:
            yield [pymupdf.Rect(*word[:4])]
            continue
        if not url.startswith(firstFragment):
            continue

        matchedText = firstFragment
        fragmentRectangles = [pymupdf.Rect(*word[:4])]
        for nextWord in words[startIndex + 1:]:
            nextWordText = nextWord[4]
            candidateText = matchedText + nextWordText
            if not url.startswith(candidateText):
                # The last visible fragment can include sentence punctuation.
                # It remains part of the clickable rectangle, but not the URL.
                if _stripTrailingPunctuation(candidateText) == url:
                    fragmentRectangles.append(pymupdf.Rect(*nextWord[:4]))
                    yield fragmentRectangles
                break
            fragmentRectangles.append(pymupdf.Rect(*nextWord[:4]))
            matchedText = candidateText
            if matchedText == url:
                yield fragmentRectangles
                break
