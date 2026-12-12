"""Internal manufacturing connectivity with the same proof as public export.

The installed V4 getter annotates and Save Alls. A netlist sample is therefore
an explicitly guarded native operation, never an unqualified read.
"""
from pathlib import Path

from .schematic_documents import export_schematic, _netlist_json


async def guarded_schematic_netlist(w, p, *, allow_activation=True, netlist_call=None, observe_dispatch=None):
    await w.check_target(p)
    current = await w.api(p, 'dmt_Schematic.getCurrentSchematicInfo')
    if (not isinstance(current, dict) or not isinstance(current.get('uuid'), str) or not current['uuid']
            or current.get('parentProjectUuid') != p.get('project_id')
            or p.get('schematic_id') not in (None, current['uuid'])):
        raise ValueError('Native netlist current schematic identity is inconsistent')
    if not allow_activation and (not isinstance(current.get('page'), list)
            or [page.get('uuid') for page in current['page']] != [p['document_id']]):
        raise ValueError('Non-activating netlist recovery requires one already-active schematic page')
    target = {**p, 'schematic_id': current['uuid'], 'kind': 'sch', 'artifact_type': 'netlist',
              'scope': 'schematic', 'format': 'JLCEDA', 'file_name': 'verified-netlist.enet'}
    evidence = await export_schematic(w, target, allow_activation=allow_activation, netlist_call=netlist_call,
                                      observe_dispatch=observe_dispatch)
    return _netlist_json(Path(evidence['path']).read_bytes()), evidence
