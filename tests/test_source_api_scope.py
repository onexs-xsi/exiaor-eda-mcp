import pytest
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


@pytest.mark.parametrize('path', ['sch_SourcePrimitiveWire.add', 'dmt_SourceProject.virtualOpenProject', 'sch_SourceDrc.check'])
async def test_new_source_mutations_cannot_escape_document_scope(tmp_path, path):
    service = Service(Settings(tmp_path, 0, 'test-only'))
    calls = []
    async def host(*args, **kwargs):
        calls.append(args)
    service.call = host
    try:
        with pytest.raises(ValueError, match='scoped workflow'):
            await service.dispatch('api.call', {'session': 's', 'document_id': 'page',
                                               'path': path, 'args': [{}], 'allow_write': True})
        assert not calls
    finally:
        service.store.db.close()
