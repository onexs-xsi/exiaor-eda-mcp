"""Public datasheet evidence: bounded text, literal hits and explicit page images."""
from io import BytesIO
import re
import urllib.parse
import urllib.request

from pypdf import PdfReader

MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
DOCUMENT_HOSTS = {'atta.szlcsc.com', 'datasheet.lcsc.com', 'static.szlcsc.com'}


def valid_document_url(url):
    parsed = urllib.parse.urlsplit(url)
    return parsed.scheme == 'https' and parsed.hostname in DOCUMENT_HOSTS and not parsed.username and parsed.port in (None, 443)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not valid_document_url(newurl):
            raise ValueError('Datasheet redirected outside approved public document hosts')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_document(url):
    if not valid_document_url(url):
        raise ValueError('Public merchant datasheet URL required')
    request = urllib.request.Request(url, headers={'User-Agent': 'EXIAOR EDA public datasheet reader'})
    with urllib.request.build_opener(_Redirects()).open(request, timeout=20) as response:
        if not valid_document_url(response.url) or 'pdf' not in response.headers.get('Content-Type', '').lower():
            raise ValueError('Datasheet response is not a public PDF')
        data = response.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES or not data.startswith(b'%PDF-'):
        raise ValueError('Datasheet exceeds the limit or is not a PDF')
    return data


def _reader(data):
    if not isinstance(data, bytes) or not data.startswith(b'%PDF-') or len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError('A bounded PDF document is required')
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted:
        raise ValueError('Encrypted datasheets are not read automatically')
    if not 1 <= len(reader.pages) <= 1000:
        raise ValueError('Unsupported datasheet page count')
    return reader


def extract_pages(data, pages, mpn=''):
    if (not isinstance(pages, list) or not 1 <= len(pages) <= 3 or len(set(pages)) != len(pages)
            or any(type(p) is not int or p < 1 for p in pages)):
        raise ValueError('Select 1..3 unique one-based pages')
    reader = _reader(data)
    if any(p > len(reader.pages) for p in pages):
        raise ValueError('Requested page does not exist')
    results, full, exact = [], [], False
    for number in pages:
        text = reader.pages[number - 1].extract_text() or ''
        if len(text) > 200000:
            raise ValueError('Extracted page text exceeds the evidence limit')
        words = text.split()
        excerpt = ' '.join(words[:60])
        found = bool(mpn and mpn.casefold() in text.casefold())
        exact = exact or found
        results.append({'page': number, 'excerpt': excerpt, 'text_truncated': len(words) > 60, 'exact_mpn_seen': found})
        full.append({'page': number, 'text': text})
    return {'page_count': len(reader.pages), 'pages': results, 'full_pages': full,
            'identity_evidence': 'exact_mpn_seen_on_selected_pages' if exact else 'not_confirmed_on_selected_pages',
            'scope': 'Selected-page text evidence; tables, pin mapping and latest manufacturer revision need separate verification.'}


def find_pages(data, query):
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 120:
        raise ValueError('Use a literal query of 2..120 characters')
    reader = _reader(data)
    needle = query.strip().casefold()
    hits, searched = [], 0
    for number, page in enumerate(reader.pages, 1):
        text = page.extract_text() or ''
        searched = number
        offset = text.casefold().find(needle)
        if offset >= 0:
            hits.append({'page': number, 'excerpt': ' '.join(text[max(0, offset - 100):offset + 600].split()[:60])})
            if len(hits) == 3:
                break
    return {'query': query, 'page_count': len(reader.pages), 'searched_pages': searched,
            'hits': hits, 'search_complete': searched == len(reader.pages),
            'scope': 'Literal text matches, not validated electrical requirements or automatic replacement approval.'}


def render_page(data, page, output):
    if type(page) is not int or page < 1 or not data.startswith(b'%PDF-') or len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError('Valid PDF and one-based page required')
    import pypdfium2 as pdfium
    document = pdfium.PdfDocument(data)
    try:
        if page > len(document):
            raise ValueError('Requested page does not exist')
        sheet = document[page - 1]
        try:
            scale = min(2.0, 1400 / max(sheet.get_size()))
            bitmap = sheet.render(scale=scale)
            try:
                image = bitmap.to_pil()
                image.save(output, format='PNG')
                return {'page': page, 'width': image.width, 'height': image.height}
            finally:
                bitmap.close()
        finally:
            sheet.close()
    finally:
        document.close()
