"""On-demand public document access; full content stays in local evidence."""
import asyncio
import hashlib
from pathlib import Path
import time

from . import datasheet_evidence
from .store import now


class LcscDocuments:
    async def _lcsc_document(self, product_artifact_id):
        if not hasattr(self, '_lcsc_document_lock'):
            self._lcsc_document_lock = asyncio.Lock()
        async with self._lcsc_document_lock:
            return await self._lcsc_document_unlocked(product_artifact_id)

    async def _lcsc_document_unlocked(self, product_artifact_id):
        product = self.store.get(product_artifact_id)
        if product.get('schema') != 'lcsc-public-product-v1':
            raise ValueError('Select a captured public product first')
        url = product.get('datasheet')
        if not isinstance(url, str) or not datasheet_evidence.valid_document_url(url):
            raise ValueError('No approved public merchant datasheet is available')
        self.store.db.execute('''CREATE TABLE IF NOT EXISTS lcsc_document_cache
            (url TEXT PRIMARY KEY, artifact_id TEXT, checked REAL)''')
        self.store.db.commit()
        cached = self.store.db.execute('SELECT artifact_id,checked FROM lcsc_document_cache WHERE url=?', (url,)).fetchone()
        folder = (Path(self.store.directory) / 'lcsc-documents').resolve()
        folder.mkdir(exist_ok=True)
        if cached and 0 <= time.time() - cached[1] < 86400:
            meta = self.store.get(cached[0])
            if meta.get('schema') != 'lcsc-datasheet-v1' or meta.get('source_url') != url:
                raise ValueError('Cached document identity differs')
            file = Path(meta['path']).resolve()
            if not file.is_relative_to(folder) or not file.is_file():
                raise ValueError('Cached document path or file is invalid')
            if not 0 < file.stat().st_size <= datasheet_evidence.MAX_DOCUMENT_BYTES:
                raise ValueError('Cached document size is invalid')
            data = file.read_bytes()
            if hashlib.sha256(data).hexdigest() != meta['sha256']:
                raise ValueError('Cached datasheet integrity changed')
            return product, cached[0], meta, data
        data = await asyncio.to_thread(datasheet_evidence.download_document, url)
        reader = await asyncio.to_thread(datasheet_evidence._reader, data)
        digest = hashlib.sha256(data).hexdigest()
        file = folder / (digest + '.pdf')
        if not file.resolve().is_relative_to(folder):
            raise ValueError('Document output escapes its cache')
        if not file.exists():
            temporary = file.with_suffix('.pdf.tmp')
            temporary.write_bytes(data)
            temporary.replace(file)
        elif hashlib.sha256(file.read_bytes()).hexdigest() != digest:
            raise ValueError('Existing document hash differs')
        meta = {'schema': 'lcsc-datasheet-v1',
                'source_url': url, 'checked_at': now(), 'path': str(file), 'sha256': digest,
                'bytes': len(data), 'page_count': len(reader.pages), 'retrieved_from_product_artifact_id': product_artifact_id}
        key = self.store.save('lcsc-datasheet', meta)
        self.store.db.execute('INSERT OR REPLACE INTO lcsc_document_cache VALUES (?,?,?)', (url, key, time.time()))
        self.store.db.commit()
        return product, key, meta, data

    async def lcsc_datasheet_read(self, p):
        product, document_id, meta, data = await self._lcsc_document(p['product_artifact_id'])
        query = p.get('query', '')
        if query and p.get('pages'):
            raise ValueError('Use selected pages or a literal text query')
        if query:
            result = await asyncio.to_thread(datasheet_evidence.find_pages, data, query)
        else:
            result = await asyncio.to_thread(datasheet_evidence.extract_pages, data, p.get('pages') or [1], product['mpn'])
        key = self.store.save('lcsc-datasheet-evidence', {**result, 'document_id': document_id})
        return {k: v for k, v in result.items() if k != 'full_pages'} | {
            'artifact_id': key, 'document_artifact_id': document_id, 'code': product['code'],
            'mpn': product['mpn'], 'document_sha256': meta['sha256'], 'path': meta['path'],
            'read_hint': 'Selected excerpts are capped; full page text is in the local evidence artifact. Use image view for tables/diagrams.'}

    async def lcsc_datasheet_image(self, p):
        product, document_id, meta, data = await self._lcsc_document(p['product_artifact_id'])
        page = p['page']
        if type(page) is not int or not 1 <= page <= meta['page_count']:
            raise ValueError('Select an existing one-based page')
        folder = (Path(self.store.directory) / 'lcsc-documents').resolve()
        image = folder / f'{meta["sha256"]}-{page}.png'
        if not image.resolve().is_relative_to(folder):
            raise ValueError('Document image path escapes the cache')
        dimensions = await asyncio.to_thread(datasheet_evidence.render_page, data, page, str(image))
        return {'document_artifact_id': document_id, 'code': product['code'], 'page': page,
                'path': str(image), 'document_sha256': meta['sha256'], **dimensions}
