import json
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp import mcp_server, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.rpc_routes_eda import _selection, build_routes
from exiaor_eda_mcp.tool_commands import tool_command


async def test_selection_scoped_and_no_activation():
    routes = {r.operation: r for r in build_routes()}
    for name in ('selection.read', 'selection.set'):
        row = routes[name]
        assert row.skip_auto_activate and row.explicit_project and row.scope == 'document'
        assert row.is_read == name.endswith('.read')

    async def call(session, action, parameters):
        assert action == 'selection.set' and '_client' not in parameters
        return parameters

    service = SimpleNamespace(extensions={'s': {'document': dict(id='d', type=1, project_id='p', tab_id='t')}}, call=call)
    args = dict(project_id='p', document_id='d', session='s', _client={'id': 'test'},
                primitive_ids=['a'], expected_primitive_ids=[])
    assert (await _selection(service, args, replace=True))['primitive_ids'] == ['a']
    for change in [dict(project_id=''), dict(document_id='bad'), dict(primitive_ids=['b', 'b']),
                   dict(primitive_ids=[], zoom=True), dict(zoom='false'), dict(expected_primitive_ids=None)]:
        with pytest.raises(ValueError):
            await _selection(service, {**args, **change}, replace=True)


def test_terminal_waits_for_selection_without_moving_tab(tmp_path, capsys, monkeypatch):
    usage_reporting.consent(tmp_path, True)
    count = 0

    async def request(settings, operation, params, **kwargs):
        nonlocal count
        assert operation == 'selection.read'
        count += 1
        return {'document': {'tab_id': 't'}, 'primitive_ids': [] if count == 1 else ['x']}

    monkeypatch.setattr(mcp_server, 'request', request)
    args = ['selection', '--session', 's', '--project-id', 'p', '--document-id', 'd', '--wait-change', '2']
    assert tool_command(args, Settings(tmp_path, 0, 'test')) == 0
    value = json.loads(capsys.readouterr().out)
    assert value['observation'] == 'changed' and value['samples'] == 2 and value['primitive_ids'] == ['x']
