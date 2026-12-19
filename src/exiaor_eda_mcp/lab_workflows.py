"""Create disposable fixtures only in a locally authorized test project."""
import json
import re
import asyncio
import math
from copy import deepcopy

from .store import fingerprint, resolved_value_sql


PANEL_DOCUMENT_TYPE = 26


def authorized_project(directory, project_id, info):
    path = directory / 'test-scope.json'
    if not path.is_file():
        raise ValueError('No local test project has been authorized')
    scope = json.loads(path.read_text(encoding='utf-8'))
    authorized = [item for item in scope.get('projects', []) if item.get('id') == project_id]
    if len(authorized) != 1 or not project_id:
        raise ValueError('This project is outside the authorized test scope')
    if info.get('uuid') != project_id or info.get('friendlyName') != authorized[0].get('name'):
        raise ValueError('Active project identity/name differs from the authorized test project')
    return authorized[0]


class LabWorkflows:
    async def _lab_info(self, p):
        value = await self.service.call(p['session'], 'api.call', {'path': 'dmt_Project.getCurrentProjectInfo', 'args': []})
        authorized_project(self.service.settings.directory, p.get('project_id'), value)
        return value

    async def _lab_management(self, p, path, args=None, *, document_id='', expected_metadata=None):
        current = await self._lab_info(p)
        if expected_metadata is not None and fingerprint(current) != fingerprint(expected_metadata):
            raise ValueError('Project metadata changed while preparing the rename; no rename was sent')
        result = await self.service.call(p['session'], 'api.call', {
            'path': path, 'args': args or [], 'project_id': p['project_id'], 'document_id': document_id})
        await self._lab_info(p)
        return result

    async def lab_fixture_create(self, p):
        name = p.get('name', '')
        if not isinstance(name, str) or not re.fullmatch(r'exiaor-eda-mcp_Test_[A-Za-z0-9_-]{1,64}', name):
            raise ValueError('Fixture name must start exiaor-eda-mcp_Test_ and contain only letters, digits, underscore or dash')
        project_id = p.get('project_id')
        before = await self._lab_info(p)
        resolved = resolved_value_sql('value')
        prior=self.store.db.execute(f"SELECT {resolved} FROM artifacts WHERE kind='lab-fixture'").fetchall()
        if any((v:=json.loads(row[0])).get('project_id')==project_id and v.get('requested_name')==name and v.get('created') for row in prior):
            raise ValueError('This fixture request already created objects; inspect/reuse its recorded identities')
        boards = [v for v in before.get('data', []) if v.get('itemType') == 'Board']
        if any(v.get('name') == name for v in boards):
            raise ValueError('This named fixture already exists; inspect/reuse it instead of creating a duplicate')
        metadata_id = self.store.save('lab-project-before', before)
        created = []
        try:
            original_boards = await self._lab_management(p, 'dmt_Board.getAllBoardsInfo')
            if not isinstance(original_boards, list):
                raise ValueError('Host returned no complete board inventory')
            original_ids = {board_key(board) for board in original_boards}
            token = await self._lab_management(p, 'dmt_Board.createBoard')
            if not isinstance(token, str) or not token:
                raise ValueError('Host returned no new board identity; inspect the project before retry')
            created.append({'type': 'board', 'returned_identity': token})
            # V3 returns a UUID here despite the published name-return contract.
            # Resolve it against fresh official inventory before using any name.
            inventory = await self._lab_management(p, 'dmt_Board.getAllBoardsInfo')
            candidates = [b for b in inventory if board_key(b) not in original_ids
                          and token in (b.get('uuid'), b.get('name'))]
            if len(candidates) != 1 or len(inventory) != len(original_boards) + 1:
                raise ValueError('New board identity is ambiguous; no rename was attempted')
            board = candidates[0]
            board_name = board.get('name')
            if not isinstance(board_name, str) or not board_name:
                raise ValueError('New board has no verified display name')
            current = await self._lab_info(p)
            match = verify_only_added_board(before, current, board)
            if match.get('name') != board_name:
                raise ValueError('Board inventory and project tree disagree about its display name')
            created[0].update(uuid=board.get('uuid'), name=board_name)
            # The name-based board writer can rename a preexisting Panel.
            # Keep the native board name when any Panel is present or the host
            # is a known affected build. The request name still identifies the fixture.
            rename_supported = False
            if not any(row['itemType'] == 'Panel' for row in current['data']):
                host_version = await self._lab_management(p, 'sys_Environment.getEditorCurrentVersion')
                rename_supported = (isinstance(host_version, str) and bool(host_version)
                                    and not host_version.startswith(('3.2.149', '4.1.126')))
            created[0]['requested_name'] = name
            if rename_supported:
                accepted = await self._lab_management(
                    p, 'dmt_Board.modifyBoardName', [board_name, name], expected_metadata=current)
                if accepted is not True:
                    raise ValueError('Host did not confirm the fixture board name')
                expected = renamed_board_metadata(current, board, name)
                await self._lab_wait_metadata(p, expected)
            effective_name = name if rename_supported else board_name
            # Read the new board by its stable child identities.
            fresh = next((b for b in await self._lab_management(p, 'dmt_Board.getAllBoardsInfo')
                          if board_key(b) == board_key(board)), None)
            if not fresh or fresh.get('name') != effective_name:
                raise ValueError('Fixture board name or identity differs from official inventory read-back')
            observed = verify_only_added_board(before, await self._lab_info(p), fresh)
            if observed.get('name') != effective_name:
                raise ValueError('Board inventory and project tree disagree about the final fixture name')
            created[0]['name'] = effective_name
            pages = (fresh.get('schematic') or {}).get('page', [])
            pcb = fresh.get('pcb') or {}
            if not pages or not pcb.get('uuid'):
                raise ValueError('Host fixture is missing its schematic page or PCB')
            result = {'state': 'created', 'project_id': project_id, 'board_name': effective_name,'requested_name':name,'native_rename_supported':rename_supported,
                      'schematic_id': fresh['schematic']['uuid'], 'schematic_page_id': pages[0]['uuid'],
                      'pcb_id': pcb['uuid'], 'board_id': fresh.get('uuid'), 'created': created, 'before_metadata_id': metadata_id,
                      'metadata_verification': 'All preexisting project metadata is unchanged; only the new board and its children were added.'}
        except Exception as error:
            result = {'state': 'partial' if created else 'failed', 'project_id': project_id, 'created': created,'requested_name':name,
                      'before_metadata_id': metadata_id, 'error': str(error), 'recovery': 'No automatic retry; inspect this test project before continuing'}
            try:
                result['after_metadata_id'] = self.store.save('lab-project-after-failure', await self._lab_info(p))
            except Exception as read_error:
                result['readback_error'] = str(read_error)
        key = self.store.save('lab-fixture', result)
        return {'artifact_id': key, **result}

    async def _lab_wait_metadata(self, p, expected):
        # Rename RPC acknowledgement precedes the UI metadata commit on V3.
        # Only poll reads; never replay a write whose result is uncertain.
        for attempt in range(11):
            current = await self._lab_info(p)
            if current == expected:
                return current
            if attempt < 10:
                await asyncio.sleep(.1)
        raise ValueError('Project metadata differs from the exact expected change; no write was replayed')

    async def lab_fixture_recover(self, p):
        """Restore one proven collateral Panel name from a saved failed fixture.

        This is intentionally not a general project-restore or fixture replay API.
        New fixture objects and document contents remain untouched.
        """
        artifact = self.store.get(p['artifact_id'])
        if artifact.get('state') != 'partial' or artifact.get('project_id') != p.get('project_id') or not artifact.get('before_metadata_id'):
            raise ValueError('Recovery requires a partial fixture artifact from the requested test project')
        before = self.store.get(artifact['before_metadata_id'])
        authorized_project(self.service.settings.directory, p['project_id'], before)
        current = await self._lab_info(p)
        expected_name=p.get('expected_fixture_name')
        if expected_name and p.get('acknowledge_name_recovery') is not True:
            raise ValueError('Legacy name recovery requires explicit acknowledgement of the inspected current fixture name')
        operation = panel_recovery_operation(before, current, artifact, expected_name)
        if operation is None:
            return {'state': 'no_change', 'source_artifact_id': p['artifact_id'], 'explanation': 'Original project metadata already matches; no recovery write was made.'}
        panel_id, original_name = operation
        expected = deepcopy(current)
        next(row for row in expected['data'] if row.get('itemType') == 'Panel' and row.get('uuid') == panel_id)['name'] = original_name
        snapshot_id = self.store.save('lab-recovery-before', current)
        result = {'state': 'verification_failed', 'source_artifact_id': p['artifact_id'], 'before_metadata_id': snapshot_id,
                  'project_id': p['project_id'], 'panel_id': panel_id, 'restored_name': original_name}
        try:
            # Native navigation opens the requested UUID if necessary and waits
            # for the active document, including an EDA Panel, to become ready.
            target = await self.service.call(p['session'], 'documents.activate', {
                'project_id': p['project_id'], 'document_id': panel_id})
            ready = target.get('readiness') or {}
            if (target.get('id') != panel_id or target.get('project_id') != p['project_id']
                    or target.get('type') != PANEL_DOCUMENT_TYPE or not target.get('tab_id')
                    or ready.get('document_state') != 'ready' or ready.get('project_state') != 'ready'
                    or ready.get('project_tree_ready') is not True):
                raise ValueError('Exact Panel tab and native readiness were not confirmed; no rename was sent')
            result['host_accepted'] = await self._lab_management(
                p, 'dmt_Panel.modifyPanelName', [panel_id, original_name], document_id=panel_id, expected_metadata=current)
            if await self._lab_management(p, 'dmt_Project.waitForReady', [p['project_id'], 12000]) is not True:
                raise ValueError('Native project tree readiness was not confirmed after Panel rename')
            observed = await self._lab_wait_metadata(p, expected)
            result.update(state='recovered',
                          after_metadata_id=self.store.save('lab-recovery-after', observed),
                          verification='Exactly one existing Panel name restored; all other current project metadata unchanged.')
        except Exception as error:
            result.update(error=str(error), recovery='Inspect current metadata; no automatic retry, broader restore or fixture replay.')
        key = self.store.save('lab-fixture-recovery', result)
        return {'artifact_id': key, **result}


def board_key(board):
    schematic = (board.get('schematic') or {}).get('uuid')
    pcb = (board.get('pcb') or {}).get('uuid')
    if not schematic or not pcb:
        raise ValueError('Board identity requires its schematic and PCB UUIDs')
    return schematic, pcb


def verify_saved_view(before, after, *, attribute_position_proofs=None):
    """Allow only observed V3 display/default materialization when reopening."""
    if (before['document']['id'], before['document']['project_id']) != (after['document']['id'], after['document']['project_id']):
        raise ValueError('Reopened view belongs to a different project/document')
    unpositioned=set()
    if attribute_position_proofs is not None:
        from .native_attribute_position import paired_unpositioned_ids
        unpositioned=paired_unpositioned_ids(before,after,attribute_position_proofs)
    def table(snapshot):
        rows=[r for r in snapshot['records'] if r['type']!='DOCHEAD']
        result={(r['type'],r['id']):r['properties'] for r in rows}
        if len(result)!=len(rows):raise ValueError('Reopened view has ambiguous document object identities')
        return result
    left=table(before);right=table(after)
    if left.keys()!=right.keys():
        raise ValueError('Reopening added or removed document objects')
    def same(a,b):
        # Python considers False == 0; those are distinct native field values.
        if isinstance(a,bool) or isinstance(b,bool):return a is b
        if isinstance(a,dict) and isinstance(b,dict):return a.keys()==b.keys() and all(same(a[k],b[k]) for k in a)
        if isinstance(a,list) and isinstance(b,list):return len(a)==len(b) and all(same(x,y) for x,y in zip(a,b))
        return a==b
    missing=object()
    def changed_fields(a,b):return {k for k in a.keys()|b.keys() if not same(a.get(k,missing),b.get(k,missing))}
    def finite(value):return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)
    def no_strike(value):return value is None or value is False
    def hidden_defaults(old,new):
        """Native materializes inherited styles/positions on explicitly hidden ATTRs.

        Names, values, ownership, visibility and rotation remain exact. In
        particular, an inherited/null visibility flag never proves invisibility.
        """
        if not all(p.get('keyVisible') is False and p.get('valueVisible') is False for p in (old,new)):
            return set()
        approved=set()
        for field in changed_fields(old,new):
            a,b=old.get(field,missing),new.get(field,missing)
            if field in {'fontFamily','fontSize','color','fillColor','align'} and a is missing and b is None:
                approved.add(field)
            elif field in {'fontWeight','italic','underline','strikeout'} and (a is missing or a is None or a is False) and (b is None or b is False):
                approved.add(field)
            elif (field in {'x','y'} and old.get('key')=='Pin Name' and old.get('parentId')==new.get('parentId')
                  and isinstance(old.get('parentId'),str) and '-' in old['parentId']
                  and ('COMPONENT',old['parentId'].split('-',1)[0]) in left
                  and (a is None or finite(a) and abs(a)<=1e7) and finite(b) and abs(b)<=1e7):
                approved.add(field)
        return approved
    order_proofs={}
    def attribute_order(parent):
        if parent in order_proofs:return order_proofs[parent]
        if not isinstance(parent,str) or ('COMPONENT',parent) not in left:
            raise ValueError('Reopening ATTR zIndex normalization requires an unchanged component parent')
        children=[key for key,props in left.items() if props.get('parentId')==parent]
        if any(key[0]!='ATTR' for key in children):
            raise ValueError('Cannot prove ATTR stacking order against non-attribute component children')
        visible=[];unknown=[]
        for child in children:
            old,new=left[child],right[child]
            changes=changed_fields(old,new)
            if changes-{'zIndex','strikeout'}-hidden_defaults(old,new) or ('strikeout' in changes and not (no_strike(old.get('strikeout')) and no_strike(new.get('strikeout')))):
                raise ValueError(f'Reopening changed another child property of component {parent}: {child}')
            if old.get('keyVisible') is False and old.get('valueVisible') is False:
                continue
            if child[1] in unpositioned:
                continue
            # Null/missing visibility may be inherited from a library. Include
            # it as potentially visible; never silently classify it as hidden.
            visible.append(child)
            if old.get('keyVisible') is not True and old.get('valueVisible') is not True:unknown.append(child[1])
        for child in visible:
            if not finite(left[child].get('zIndex')) or not finite(right[child].get('zIndex')):
                raise ValueError(f'Cannot prove visible ATTR stacking order without numeric zIndex: {parent}, {child[1]}')
        for index,a in enumerate(visible):
            for b in visible[index+1:]:
                old_a,old_b=left[a]['zIndex'],left[b]['zIndex']
                new_a,new_b=right[a]['zIndex'],right[b]['zIndex']
                if old_a==old_b or new_a==new_b or (old_a<old_b)!=(new_a<new_b):
                    raise ValueError(f'Cannot prove visible ATTR stacking order for component {parent}: '
                                     f'{a[1]} ({old_a}->{new_a}) versus {b[1]} ({old_b}->{new_b}); '
                                     'null visibility is treated as potentially visible')
        order=[key[1] for key in sorted(visible,key=lambda key:left[key]['zIndex'])]
        proof={'parent_id':parent,'potentially_visible_order':order,'inherited_visibility_ids':unknown,
               'proof':'All component child properties unchanged except no-strike defaults and zIndex; strict visible stacking order preserved'}
        if attribute_position_proofs is not None:
            proof['native_unpositioned_ids']=sorted(key[1] for key in children if key[1] in unpositioned)
        order_proofs[parent]=proof
        return proof
    defaults=[]
    for key, old in left.items():
        new=right[key]
        changed=changed_fields(old,new)
        if not changed:continue
        if key[0]=='ATTR':
            approved=hidden_defaults(old,new)
            for field in sorted(approved):
                defaults.append({'type':'ATTR','id':key[1],'field':field,'reason':'Explicitly hidden native attribute default materialization'})
            changed-=approved
            if not changed:continue
        if key[0]=='LAYER' and changed=={'inactiveColor'}:
            defaults.append({'type':key[0],'id':key[1],'field':'inactiveColor'})
        elif (key[0]=='RULE_SELECTOR' and json.loads(key[1])==['RULE_SELECTOR',['NET','']]
              and changed=={'ruleKeyValue'} and old.get('ruleKeyValue')=={}
              and new.get('ruleKeyValue')=={'NET_LENGTH_TOLERANCE':['default',None]}):
            defaults.append({'type':key[0],'id':key[1],'field':'empty-net default length tolerance'})
        elif key[0]=='COMPONENT' and changed<={'x','y'}:
            for field in sorted(changed):
                a,b=old.get(field),new.get(field)
                if not finite(a) or not finite(b) or abs(a-b)>1e-6:
                    raise ValueError(f'Reopening changed unapproved component geometry: {key}, {field}')
                defaults.append({'type':key[0],'id':key[1],'field':field,'before':a,'after':b,
                                 'absolute_tolerance':1e-6,'reason':'Sub-micro-unit coordinate normalization'})
        elif key[0]=='ATTR' and changed<={'strikeout','zIndex'}:
            if 'strikeout' in changed:
                a,b=old.get('strikeout'),new.get('strikeout')
                if not (no_strike(a) and no_strike(b)):
                    raise ValueError(f'Reopening changed unapproved strikeout value: {key}')
                defaults.append({'type':key[0],'id':key[1],'field':'strikeout','before':a,'after':b,
                                 'reason':'Missing/null and false both specify no strikeout'})
            if 'zIndex' in changed:
                if not finite(old.get('zIndex')) or not finite(new.get('zIndex')):
                    raise ValueError(f'Reopening changed unapproved attribute zIndex: {key}')
                proof=attribute_order(old.get('parentId'))
                defaults.append({'type':key[0],'id':key[1],'field':'zIndex','before':old['zIndex'],'after':new['zIndex'],**proof})
        else:
            raise ValueError(f'Reopening changed unapproved document data: {key}')
    return defaults


def metadata_key(item):
    if item.get('itemType') == 'Board':
        return ('Board', *board_key(item))
    if not item.get('itemType') or not item.get('uuid'):
        raise ValueError('Project metadata contains an item without stable identity')
    return item['itemType'], item['uuid']


def metadata_table(info):
    data = info.get('data')
    if not isinstance(data, list):
        raise ValueError('Complete project metadata is required')
    table = {metadata_key(item): item for item in data}
    if len(table) != len(data):
        raise ValueError('Project metadata contains ambiguous identities')
    return table


def verify_only_added_board(before, current, board):
    original, fresh = metadata_table(before), metadata_table(current)
    key = ('Board', *board_key(board))
    if {k: v for k, v in before.items() if k != 'data'} != {k: v for k, v in current.items() if k != 'data'}:
        raise ValueError('Preexisting project header metadata changed')
    if key in original or fresh.keys() - original.keys() != {key} or original.keys() - fresh.keys():
        raise ValueError('Unexpected added or removed project objects')
    if any(original[item] != fresh[item] for item in original):
        raise ValueError('Preexisting non-target project metadata changed')
    return fresh[key]


def renamed_board_metadata(current, board, name):
    value = deepcopy(current)
    target = next(item for item in value['data'] if item.get('itemType') == 'Board' and board_key(item) == board_key(board))
    target['name'] = name
    for kind in ('schematic', 'pcb'):
        if target.get(kind) and 'parentBoardName' in target[kind]:
            target[kind]['parentBoardName'] = name
    return value


def panel_recovery_operation(before, current, artifact, expected_fixture_name=None):
    original, fresh = metadata_table(before), metadata_table(current)
    if {k: v for k, v in before.items() if k != 'data'} != {k: v for k, v in current.items() if k != 'data'}:
        raise ValueError('Project header changed; limited Panel recovery refused')
    if original.keys() - fresh.keys():
        raise ValueError('Original project objects were removed; limited Panel recovery refused')
    added = fresh.keys() - original.keys()
    if len(added) > 1 or any(key[0] != 'Board' for key in added):
        raise ValueError('Unexpected project additions; limited Panel recovery refused')
    changed = [key for key in original if original[key] != fresh[key]]
    if not changed:
        return None
    if len(changed) != 1 or changed[0][0] != 'Panel':
        raise ValueError('Only one collateral Panel name change can be recovered')
    key = changed[0]
    old, new = original[key], fresh[key]
    expected = deepcopy(new)
    expected['name'] = old.get('name')
    fixture_names = {item.get('name') for item in artifact.get('created', []) if item.get('type') == 'board'}
    fixture_names.update(item.get('requested_name') for item in artifact.get('created', []) if item.get('type')=='board')
    fixture_names.add(artifact.get('requested_name'))
    if expected_fixture_name:fixture_names.add(expected_fixture_name)
    if expected != old or not old.get('name') or new.get('name') not in fixture_names or not re.fullmatch(r'exiaor-eda-mcp_Test_[A-Za-z0-9_-]{1,64}', new.get('name', '')):
        raise ValueError('Panel difference is not the proven fixture rename; recovery refused')
    return old['uuid'], old['name']
