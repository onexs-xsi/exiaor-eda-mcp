from io import BytesIO
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp import datasheet_evidence


def test_only_selected_pages_and_small_excerpts_are_emitted(monkeypatch):
    pages = [SimpleNamespace(extract_text=lambda: 'STM32F103C8T6 ' + 'word '*500),
             SimpleNamespace(extract_text=lambda: 'Other family member'),
             SimpleNamespace(extract_text=lambda: 'Page three')]
    monkeypatch.setattr(datasheet_evidence, 'PdfReader', lambda *a, **k: SimpleNamespace(is_encrypted=False, pages=pages))
    result = datasheet_evidence.extract_pages(b'%PDF-fixture', [1], 'STM32F103C8T6')
    assert result['page_count'] == 3 and result['pages'][0]['page'] == 1
    assert len(result['pages'][0]['excerpt'].split()) <= 60
    assert result['identity_evidence'] == 'exact_mpn_seen_on_selected_pages'
    assert result['pages'][0]['text_truncated']


def test_family_document_does_not_claim_exact_part_identity(monkeypatch):
    monkeypatch.setattr(datasheet_evidence, 'PdfReader', lambda *a, **k: SimpleNamespace(
        is_encrypted=False, pages=[SimpleNamespace(extract_text=lambda: 'STM32F103x8 family')]))
    assert datasheet_evidence.extract_pages(b'%PDF-fixture', [1], 'STM32F103C8T6')['identity_evidence'] == 'not_confirmed_on_selected_pages'


@pytest.mark.parametrize('pages', [[], [0], [1, 2, 3, 4], [True], [1, 1]])
def test_invalid_page_requests_rejected(pages):
    with pytest.raises(ValueError):
        datasheet_evidence.extract_pages(b'%PDF-fixture', pages, 'Part')


@pytest.mark.parametrize('url', ['http://atta.szlcsc.com/file.pdf', 'https://127.0.0.1/file.pdf',
                                'https://evil.example/file.pdf', 'https://user@datasheet.lcsc.com/file.pdf'])
def test_document_urls_stay_on_public_merchant_document_hosts(url):
    assert not datasheet_evidence.valid_document_url(url)
