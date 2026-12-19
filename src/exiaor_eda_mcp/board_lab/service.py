"""Persistent Board Lab captures and local read views."""
import asyncio
from collections import OrderedDict
from time import perf_counter
from ..store import fingerprint
import json

from ..store import now
from .assessment import assess, limitations
from .history import CANDIDATE_KIND as _CANDIDATE, CandidateHistory
from .manufacturing import audit_manufacturing, profile_enabled
from .mirror import capture_open_board, decode_mirror, read_mirror
from .spatial import BoardGeometry

_MIRROR = "board-lab-mirror"
_PLAN = "board-lab-offline-plan"


def _pour_summary(board):
    from .pour_preview import PROVENANCE

    features = {feature.id: feature for feature in board.features if feature.kind == "pour"}
    previews = {feature.id for feature in board.features if feature.provenance == PROVENANCE}
    layers = {}
    filled = 0
    for pour in board.copper_pours:
        boundary = features[pour.boundary_id]
        available = bool(pour.filled_ids)
        filled += available
        for layer in boundary.layers:
            count = layers.setdefault(layer, {"defined": 0, "filled": 0})
            count["defined"] += 1
            count["filled"] += available
            if pour.rebuilt:
                count['rebuilt'] = count.get('rebuilt', 0) + 1
                count['rebuilt_empty'] = count.get('rebuilt_empty', 0) + (not available)
    result = {"defined": len(board.copper_pours), "filled": filled, "layers": layers}
    if previews:
        result['preview_count'] = sum(bool(previews.intersection(pour.filled_ids)) for pour in board.copper_pours)
    return result


class BoardLabService:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        from .storage import ensure_schema
        self.store.ensure_module_schema('board_lab', ensure_schema)
        from .workspace import BoardWorkspace
        self.history = CandidateHistory(self)
        self.workspace = BoardWorkspace(self)
        from .writeback import NativeWriteback
        self.writeback = NativeWriteback(self)
        self._local_reports = OrderedDict()
        self._rule_previews = OrderedDict()

    def gate(self, p):
        requested = p.get("workbench_id")
        registry = self.service.workbench_registry
        if not requested and not registry.workbenches:
            return None
        wid = registry.resolve_workbench(requested)
        peer = registry.workbenches[wid]
        mode, revision = peer["collab_mode"], peer["revision"]
        client = p.get("_client") or {}
        if requested and client.get("pid") == peer.get("pid") and str(client.get("id", "")).startswith("desktop-"):
            return None
        reason = None
        if mode == "manual_lock":
            reason = "rejected_by_human_lock"
        else:
            expected = p.get("expected_revision")
            if mode == "follow" and type(expected) is not int:
                reason = "expected_revision_required"
            elif expected is not None and (type(expected) is not int or expected != revision):
                reason = "revision_conflict"
        if reason:
            return {"accepted": False, "state": "rejected", "can_continue": False, "requires_attention": True, "reason": reason, "workbench_id": wid,
                    "current_revision": revision}

    def submit(self, p):
        from .workspace import design_name
        design_name(p)
        if any(not isinstance(p.get(key), str) or not p[key].strip() for key in ("session", "project_id", "document_id")):
            raise ValueError("镜像需要指定已打开 PCB 的 session、project_id 和 document_id")
        gate = self.gate(p)
        return gate or self.service.jobs.submit("board_lab.mirror", p, p.get("_client"))

    async def mirror(self, p):
        from .workspace import design_name, _save_label
        name = design_name(p)
        gate = self.gate(p)
        if gate is not None:
            return gate
        started = perf_counter()
        capture = await capture_open_board(self.service, p)
        captured = perf_counter()
        self.service.jobs.checkpoint(p.get("_job_id"), stage="board-lab:decode")
        board = await asyncio.to_thread(decode_mirror, capture)
        timing = dict(capture_ms=round((captured-started)*1000, 2),
                      decode_ms=round((perf_counter()-captured)*1000, 2),
                      geometry_ms=capture['measurements']['elapsed_ms'],
                      geometry_batches=capture['measurements']['batches'],
                      geometry_bytes=capture['measurements']['response_bytes'])
        health = assess(board, capture)
        binding = {k: capture["target"][k] for k in ("session", "project_id", "document_id", "tab_id")}
        binding.update(instance_id=capture["instance_id"], document_type=3)
        payload = await asyncio.to_thread(self.serialize, board, capture["unavailable_reads"],
                                         dict(capture_health=health, capture_target=binding, timing=timing,
                                              capture_adapter_sha256=self.service.cli_host.adapter_sha256,
                                              measurement_scope=capture["measurements"]))
        gate = self.gate(p)
        if gate is not None:
            return gate
        self.service.jobs.checkpoint(p.get("_job_id"))
        mirror_id = self.store.save_serialized(_MIRROR, payload)
        if name:
            with self.store.db:
                _save_label(self.store.db, mirror_id, {'alias': name})
        header = self.header(mirror_id)
        warnings = header["coverage_warning_count"]
        return {
            "state": "needs_review" if health["requires_attention"] else "completed", "mirror_id": mirror_id,
            "source_fingerprint": header["source_fingerprint"], "outline_bounds_mm": header["outline_bounds_mm"],
            "coverage_audit": header["coverage_audit"], "coverage_warnings": header["coverage_warnings"][:20],
            "coverage_warning_count": warnings, "rules_state": header["rules"]["state"],
            "artifact_id": mirror_id, "capture_health": health, "timing": timing, "unavailable_reads": capture["unavailable_reads"],
            "requires_attention": health["requires_attention"], "can_continue": not health["requires_attention"],
            "reason": "capture_incomplete" if health["warnings"] else "coverage_warning" if warnings else None,
        }

    @staticmethod
    def serialize(board, unavailable=(), evidence=None):
        result = board.as_dict()
        source = result["source"]
        rule_values = result["rules"]
        names = list(rule_values.get("net_rules") or {})
        sample = next((name for name in names if rule_values["net_rules"][name].get("routing_enabled")), names[0] if names else None)
        result["header"] = {
            **(evidence or {}),
            **({'rule_digest': fingerprint(rule_values)} if evidence else {}),
            "schema_version": board.schema_version, "units": board.units, "captured_at": source["captured_at"],
            "board_name": source["name"], "project_id": source["project_id"], "document_id": source["document_id"],
            "source_fingerprint": source["source_fingerprint"], "outline_bounds_mm": board.outline_bounds_mm,
            "layers": result["layers"], "feature_count": len(board.features),
            "nets": [net["name"] for net in result["nets"]],
            "coverage_audit": board.coverage_audit, "coverage_warnings": result["coverage_warnings"],
            "coverage_warning_count": len(board.coverage_warnings), "unavailable_reads": list(unavailable),
            "rules": {
                "state": rule_values.get("state", "unavailable"), "source_api": rule_values.get("source_api"),
                "net_count": len(names), "sample_net": sample,
                "sample": rule_values["net_rules"].get(sample) if sample else None,
                "limitations": rule_values.get("limitations", []),
            },
            "signal_groups": {name:rule_values.get(name,{}) for name in ('differential_pairs','equal_length_groups')},
            "copper_pours": _pour_summary(board),
        }
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    def _verify(self, mirror_id, *, include_deleted=False):
        found = self.store.db.execute('''
            SELECT json_extract(n.value,'$.deleted_at')
            FROM artifacts AS a LEFT JOIN board_lab_mirror_labels AS n ON n.mirror_id=a.id
            WHERE a.id=? AND a.kind=?
        ''', (mirror_id, _MIRROR)).fetchone()
        if found is None:
            raise ValueError("找不到该 PCB 镜像")
        if found[0] and not include_deleted:
            raise ValueError('该镜像已移到回收站，请恢复后再打开。')

    def _target(self, mirror_id, branch_id):
        self._verify(mirror_id)
        if branch_id is None:
            return mirror_id, None
        row = self.store.db.execute(
            "SELECT json_extract(value,'$.candidate') FROM artifacts WHERE id=? AND kind=?",
            (branch_id, _CANDIDATE),
        ).fetchone()
        if row is None:
            raise ValueError("找不到本地候选")
        metadata = json.loads(row[0])
        if metadata["mirror_id"] != mirror_id:
            raise ValueError("该候选属于其他镜像")
        return branch_id, metadata

    def header(self, mirror_id, branch_id=None):
        key, metadata = self._target(mirror_id, branch_id)
        from .workspace import _mirror_label
        value = {"mirror_id": mirror_id, **self.store.read(key, "header")}
        value['design_name'] = _mirror_label(self.store.db, mirror_id).get('alias') or value['board_name']
        if 'signal_groups' not in value:
            captured = self.store.read(key, 'rules') or {}
            value['signal_groups'] = {name:captured.get(name,{}) for name in ('differential_pairs','equal_length_groups')}
        if "copper_pours" not in value:
            value["copper_pours"] = _pour_summary(read_mirror(self.store.get(key)))
        if metadata:
            value.update(branch_id=branch_id, candidate=metadata)
        return value

    def features(self, p):
        mirror_id = p["mirror_id"]
        key, _ = self._target(mirror_id, p.get("branch_id"))
        offset = p.get("offset", 0)
        if type(offset) is not int or offset < 0:
            raise ValueError("无效的镜像分页偏移")
        return self.store.read(key, "features", offset, 100)

    def summaries(self, parameters=None):
        from .workspace import library
        return library(self.store, parameters or {})

    def rules(self, p):
        mirror_id = p["mirror_id"]
        header = self.header(mirror_id)
        rules = self.store.read(mirror_id, "rules")
        rules["copper_pours"] = header["copper_pours"]
        if health := header.get('capture_health'):
            rules.update(capture_health=health, measurement_scope=header['measurement_scope'],
                         requires_attention=health['requires_attention'], can_continue=not health['requires_attention'])
        items = rules.pop("net_rules")
        net = p.get("net")
        if net is not None:
            if net not in items:
                raise ValueError("该网络没有可用的官方规则")
            return {"mirror_id": mirror_id, **rules, "net_rules": {net: items[net]}, "total_nets": len(items)}
        offset, limit = p.get("offset", 0), p.get("limit", 20)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("无效的规则分页参数")
        selected = sorted(items)[offset:offset + limit]
        return {"mirror_id": mirror_id, **rules, "net_rules": {name: items[name] for name in selected},
                "total_nets": len(items), "offset": offset,
                "next_offset": offset + len(selected) if offset + len(selected) < len(items) else None}

    def branches(self, mirror_id, offset=0, limit=128, current=None):
        self._verify(mirror_id)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("无效的本地候选分页参数")
        return self.history.branches(mirror_id, offset, limit, current)

    def _candidate_payload(self, board, raw, mirror, parent, operation, result, context, merge_parent=None):
        if constraints := context.get('signal_constraints'):
            from .signal_tuning import verify_signals
            if failures := verify_signals(BoardGeometry(board),constraints):
                raise ValueError(' / '.join(failures))
        content = json.loads(self.serialize(board, raw['header']['unavailable_reads']))
        for field in ('capture_health', 'capture_target', 'measurement_scope', 'timing', 'rule_digest', 'capture_adapter_sha256'):
            if field in raw['header']:
                content['header'][field] = raw['header'][field]
        content['candidate'] = {'mirror_id': mirror, 'parent_id': parent, 'operation': operation,
                                'created_at': now(), 'context': context, 'result': result}
        if merge_parent is not None:
            content['candidate']['merge_parent_id'] = merge_parent
        return json.dumps(content, ensure_ascii=False, separators=(',', ':'), allow_nan=False)

    async def explore(self, p):
        from .exploration import explore

        denied = self.gate(p)
        if denied:
            return denied
        mirror, branch = p['mirror_id'], p.get('branch_id')
        key, metadata = self._target(mirror, branch)
        raw = self.store.get(key)
        board = read_mirror(raw)
        options = {name: p[name] for name in ('nets', 'component_ids', 'population', 'radius_mm', 'top', 'timeout_s', 'preset')
                   if p.get(name) is not None}
        candidates, result = await asyncio.to_thread(explore, board, **options)
        context = (metadata or {}).get('context', {})

        def payloads():
            return [self._candidate_payload(candidate, raw, mirror, branch, 'explore', trial, context)
                    for candidate, trial in candidates]

        serialized = await asyncio.to_thread(payloads)
        denied = self.gate(p)
        if denied:
            return denied
        self._target(mirror, branch)
        identifiers = self.store.save_serialized_batch(_CANDIDATE, serialized)
        rows = [{**trial, 'branch_id': key} for key, (_, trial) in zip(identifiers, candidates, strict=True)]
        return {'state': 'completed' if rows else 'no_candidate', 'mirror_id': mirror, 'parent_id': branch,
                'source_fingerprint': board.source.source_fingerprint, 'candidates': rows, **result, **limitations(raw['header'])}

    def _ancestors(self, mirror, branch):
        parents = {}
        pending = {branch}
        while pending:
            key = pending.pop()
            if key == mirror:
                parents[key] = ()
            else:
                _, row = self._target(mirror, key)
                parents[key] = tuple(key for key in (row['parent_id'] or mirror, row.get('merge_parent_id')) if key)
            pending.update(set(parents[key])-parents.keys())
        return parents

    async def merge(self, p):
        from .candidates import make_plan, merge_candidates

        denied = self.gate(p)
        if denied:
            return denied
        mirror, left, right = p['mirror_id'], p['branch_id'], p['other_branch_id']
        if any(not isinstance(branch, str) or not branch for branch in (left, right)):
            raise ValueError('合并需要两个有效的本地候选')
        self._target(mirror, left)
        self._target(mirror, right)
        if left == right:
            return {'state': 'no_change', 'mirror_id': mirror, 'branch_id': left}
        left_set, right_set = self._ancestors(mirror, left), self._ancestors(mirror, right)
        common = left_set.keys() & right_set.keys()
        newest = common - {parent for key in common for parent in left_set[key]}
        if len(newest) != 1:
            raise ValueError('候选有多个最近共同祖先，请从明确基线重新分支')
        left_raw, right_raw = self.store.get(left), self.store.get(right)
        ancestor, = newest
        original, first, second = (read_mirror(raw) for raw in (self.store.get(ancestor), left_raw, right_raw))
        candidate, conflicts = await asyncio.to_thread(merge_candidates, original, first, second)
        if conflicts:
            return {'state': 'conflict', 'mirror_id': mirror, 'feature_ids': conflicts}
        if candidate == first or candidate == second:
            return {'state': 'no_change', 'mirror_id': mirror, 'branch_id': left if candidate == first else right}
        base = read_mirror(self.store.get(mirror))
        plan = await asyncio.to_thread(make_plan, base, candidate)
        result = {name: plan[name] for name in ('regressions', 'pour_impacts', 'unavailable_fill_guards')}
        if not plan['ready_for_review']:
            return {'state': 'blocked', 'mirror_id': mirror, **result}
        left_context, right_context = (raw['candidate'].get('context', {}) for raw in (left_raw, right_raw))
        context = {**right_context, **left_context, 'guides': {**right_context.get('guides', {}), **left_context.get('guides', {})}}
        combined=[]
        for item in (*left_context.get('signal_constraints',[]),*right_context.get('signal_constraints',[])):
            if item not in combined:
                combined.append(item)
        if combined:
            context['signal_constraints']=combined
        payload = await asyncio.to_thread(self._candidate_payload, candidate, left_raw, mirror, left, 'merge', result, context, right)
        denied = self.gate(p)
        if denied:
            return denied
        self._target(mirror, left)
        self._target(mirror, right)
        key = self.store.save_serialized(_CANDIDATE, payload)
        return {'state': 'completed', 'mirror_id': mirror, 'branch_id': key, 'parent_id': left,
                'merge_parent_id': right, **result, **limitations(left_raw['header'])}

    async def apply_plan(self, p):
        from .candidates import board_digest, make_plan, replay_plan

        mirror, branch = p['mirror_id'], p['branch_id']
        key, _ = self._target(mirror, branch)
        if key == mirror:
            raise ValueError('离线提议需要选中候选')
        base, candidate = (read_mirror(self.store.get(item)) for item in (mirror, key))
        if p.get('source_fingerprint') != base.source.source_fingerprint:
            raise ValueError('离线提议需要与镜像一致的源指纹')
        limits = limitations(self.store.read(mirror, 'header'))
        plan_id = p.get('plan_id')
        if plan_id:
            plan = self.store.get(plan_id, kind=_PLAN)
            if (plan['mirror_id'], plan['branch_id']) != (mirror, branch) or not plan['ready_for_review']:
                raise ValueError('离线提议的候选身份不一致，或该提议有未解决的问题')
            if plan.get('review_required'):
                review = self.store.workbench_proposal(p.get('proposal_id') or '')
                if not review or (review.get('plan_id'), review.get('kind'), review.get('state')) != (plan_id, 'board_lab_apply', 'approved'):
                    raise ValueError('请先在工作台批准该离线提议')
            replayed = await asyncio.to_thread(replay_plan, base, plan)
            if replayed != candidate:
                raise ValueError('离线重放与保存的候选不一致')
            return {'state': 'simulated', 'plan_id': plan_id, 'mirror_id': mirror, 'branch_id': branch,
                    'source_fingerprint': plan['source_fingerprint'], 'backup_sha256': plan['base_sha256'],
                    'readback_sha256': board_digest(replayed), 'checks': plan['candidate_checks'],
                    'scope': 'local_simulation', 'eda_writes': 0, **limits}
        plan = await asyncio.to_thread(make_plan, base, candidate)
        propose = p.get('propose') is True
        plan.update(mirror_id=mirror, branch_id=branch, review_required=propose)
        self._target(mirror, branch)
        workbench = self.service.workbench_registry
        target = workbench.resolve_workbench(p.get('workbench_id')) if propose and plan['ready_for_review'] else None
        plan_id = self.store.save(_PLAN, plan)
        result = {key: value for key, value in plan.items() if key not in ('edits', 'feature_order')}
        result.update(plan_id=plan_id, state='ready_for_review' if plan['ready_for_review'] else 'blocked',
                      edit_count=len(plan['edits']), **limits)
        if target:
            proposal = await workbench.create_proposal(
                kind='board_lab_apply', title='审阅 PCB 离线候选',
                summary=f"{base.source.name} · {len(plan['edits'])} 个图元有变更。批准后可在本地重放候选。",
                payload={'mirror_id': mirror, 'branch_id': branch, 'source_fingerprint': plan['source_fingerprint'],
                         'pour_impact_count': len(plan['pour_impacts']), 'scope': result['scope']},
                plan_id=plan_id, caller=p.get('_client') or {}, workbench_id=target,
            )
            result['proposal_id'] = proposal['proposal_id']
        return result

    async def inspect(self, operation, p):
        from .pours import inspect_pours

        mirror, branch = p['mirror_id'], p.get('branch_id')
        key, _ = self._target(mirror, branch)
        board = read_mirror(self.store.get(key))
        spatial = await asyncio.to_thread(BoardGeometry, board)
        source = {'mirror_id': mirror, 'branch_id': branch, 'source_fingerprint': board.source.source_fingerprint}
        source.update(limitations(self.store.read(mirror, 'header')))
        if operation == 'pours':
            return {**source, 'pours': await asyncio.to_thread(inspect_pours, spatial)}
        if operation == 'exchange':
            from .adapters.canonical import CanonicalBoardAdapter, export_board

            portable = export_board(board)
            restored = decode_mirror(portable, CanonicalBoardAdapter())
            if restored.features != board.features or restored.copper_pours != board.copper_pours:
                raise ValueError('Canonical Board IR 往返校验失败')
            return {**source, 'sha256': portable['sha256'], 'artifact_id': self.store.save('board-lab-canonical', portable)}
        from .clearance import clearance_report

        result = await asyncio.to_thread(clearance_report, spatial, p.get('step_mm', .05), p.get('layers'),
                                         p.get('at_mm') or (), p.get('engine', 'auto'))
        return {**source, **result}

    async def _rule_design(self, operation, p, raw, parent, context, manufacturing):
        from uuid import uuid4
        from .rule_design import propose

        mirror, branch, action = p["mirror_id"], p.get("branch_id"), p["action"]
        if action != 'rule_' + operation:
            raise ValueError('规则操作与编辑类型不匹配')
        source = dict(mirror_id=mirror, branch_id=branch, **limitations(raw['header']))
        fields = {k:v for k,v in p.items() if not k.startswith('_') and k not in (
            'plan_token', 'expected_revision', 'workbench_id') and v is not None}
        signature = fingerprint([operation, fields, manufacturing, context])
        cache = self._rule_previews
        for token, entry in list(cache.items()):
            if perf_counter() > entry[0]:
                del cache[token]
        if p.get('plan_token') is not None:
            token = p['plan_token']
            entry = cache.get(token) if isinstance(token, str) else None
            if not entry or entry[1] != signature:
                raise ValueError('预览已失效或参数已改变，请重新预览')
            # The source is immutable. Save exactly the validated preview, once.
            del cache[token]
            candidate_id = self.store.save_serialized(_CANDIDATE, entry[2])
            return {**source, 'state':'completed', 'parent_id':branch, 'branch_id':candidate_id, 'result':entry[3]}
        try:
            board, result, geometry = await asyncio.to_thread(propose, parent, p, manufacturing)
            if isinstance(board, str):
                return {**source, 'state':board, 'result':{**result, 'geometry':geometry}}
            payload = await asyncio.to_thread(self._candidate_payload, board, raw, mirror, branch, action, result, context)
        except ValueError as error:
            return {**source, 'state':'blocked', 'result':dict(messages=[str(error)], ready=False, eda_writes=0)}
        if denied := self.gate(p):
            return denied
        self._target(mirror, branch)
        token = uuid4().hex
        while len(cache) >= 3:
            cache.popitem(last=False)
        cache[token] = (perf_counter()+300, signature, payload, result)
        return {**source, 'state':'preview', 'plan_token':token, 'result':{**result, 'geometry':geometry}}

    async def edit(self, operation, p):
        from .layout import place
        from .repour import repour, split_pads
        from .routing import add_through_via, ripup, route

        denied = self.gate(p)
        if denied:
            return denied
        mirror = p["mirror_id"]
        branch = p.get("branch_id")
        key, metadata = self._target(mirror, branch)
        raw = self.store.get(key)
        parent = read_mirror(raw)
        baseline = parent if not branch else read_mirror(self.store.get(mirror))
        context = dict((metadata or {}).get("context", {}))
        manufacturing = p.get('manufacturing_profile') or context.get('manufacturing_profile')
        action = p.get("action", "move" if operation == "place" else "route")
        health = raw['header'].get('capture_health') or {}
        if (action == 'match_length' and (p.get('group') or not p.get('nets')) and
                health.get('sections', {}).get('groups', {}).get('state') == 'missing'):
            raise ValueError('工程等长组未确认，请补采或明确指定网络')
        if operation == 'route' and action in ('route','rule_route','via','differential','match_length','clean_routes'):
            settings = self.service.routing_experiments.settings(mirror, baseline)
            dimensions = p.get('via_diameter_mm'), p.get('via_hole_mm')
            if dimensions == (None, None):
                dimensions = settings.via_diameter_mm, settings.via_hole_mm
            profile_mode = p.get('routing_mode')
            if profile_mode is None and p.get('corners') is None:
                profile_mode = settings.routing_mode
            manufacturing = manufacturing or settings.manufacturing_profile
        if profile_enabled(manufacturing):
            context['manufacturing_profile'] = manufacturing
        if action in ('rule_place', 'rule_route') or p.get('plan_token') is not None:
            return await self._rule_design(operation, p, raw, parent, context, manufacturing)
        if operation == 'geometry':
            from .interactive import evaluate_edit
            candidate, result = await asyncio.to_thread(evaluate_edit, parent, p, profile_enabled(manufacturing))
            if p.get('preview') or not result['ready']:
                return {'state':'preview' if result['ready'] else 'blocked', 'mirror_id':mirror,
                        'branch_id':branch, 'result':result, **limitations(raw['header'])}
        elif operation == 'repour':
            action = 'repour'

            def rebuild():
                before = BoardGeometry(parent)
                board, details = repour(before, layers=p.get('layers'), manufacturing_profile=manufacturing)
                nets = {row['net'] for row in details['rebuilt']}
                details['split_pad_groups'] = split_pads(before, BoardGeometry(board), nets)
                return board, details

            candidate, result = await asyncio.to_thread(rebuild)
        elif operation == "place":
            if action == 'key_layout':
                from .keyboard import validate_placement
                review = await asyncio.to_thread(validate_placement, parent, p.get('key_positions_mm'), p.get('mechanical'))
            fields = ("dx_mm", "dy_mm", "rotation_deg", "grid_mm", "alignment", "locked", "key_positions_mm")
            locks = tuple(row.id for row in baseline.features if row.kind == "component" and row.locked)
            candidate, changes = await asyncio.to_thread(
                place, parent, p.get("component_ids"), action, protected_locks=locks,
                **{name: p[name] for name in fields if p.get(name) is not None},
            )
            result = {"component_deltas": changes}
            if action == 'key_layout':
                result['mechanical'] = review
        elif action == "ripup":
            nets = p.get("nets") or []
            if len(nets) > 1:
                raise ValueError("每次拆线请选择一个网络或一个区域")
            candidate, result = await asyncio.to_thread(
                ripup, parent, net=nets[0] if nets else None, ids=p.get("feature_ids") or (),
                bounds_mm=p.get("bounds_mm"),
            )
        elif action == 'via':
            nets = p.get('nets') or ()
            if not isinstance(nets, (tuple, list)) or len(nets) != 1:
                raise ValueError('通孔需要一个指定网络')
            candidate, result = await asyncio.to_thread(add_through_via, parent, nets[0], p.get('at_mm'),
                                                        rebuild_pours=p.get('rebuild_pours', False),
                                                        manufacturing_profile=manufacturing,
                                                        via_diameter_mm=dimensions[0], via_hole_mm=dimensions[1])
        elif action in ('differential','match_length'):
            from .differential import differential_route
            from .signal_tuning import match_lengths
            fields = ['group','layers','tolerance_mm','step_mm','timeout_s']
            options = {}
            if action=='differential':
                compute = differential_route
                fields += ['gap_mm','width_mm','guide','guide_width_mm','allow_vias','max_uncoupled_mm']
                options['via_override'] = dimensions if all(dimensions) else None
            else:
                compute = match_lengths
                fields += ['target_mm','amplitude_mm']
            options.update({k:p[k] for k in fields if p.get(k) is not None})
            candidate,result = await asyncio.to_thread(compute,parent,p.get('nets'),manufacturing_profile=manufacturing,**options)
        elif action == 'clean_routes':
            from .route_cleanup import clean_routes
            candidate,result = await asyncio.to_thread(clean_routes,parent,p.get('nets'),
                                      manufacturing_profile=manufacturing, timeout_s=p.get('timeout_s',30))
        elif action == "route":
            fields = ("corners", "guide", "guide_width_mm", "layers", "width_mm", "allow_vias", "rebuild_pours",
                      "step_mm", "timeout_s")
            nets = p.get("nets")
            candidate, result = await asyncio.to_thread(
                route, parent, nets, manufacturing_profile=manufacturing, mode=profile_mode,
                via_diameter_mm=dimensions[0], via_hole_mm=dimensions[1],
                **{name: p[name] for name in fields if p.get(name) is not None},
            )
            if result["added_ids"] and p.get("guide") is not None:
                context["guides"] = {**context.get("guides", {}), **{
                    net: {"points_mm": p["guide"], "width_mm": p.get("guide_width_mm") or 1} for net in nets
                }}
        else:
            raise ValueError("未知布线操作")
        active = list(context.get('signal_constraints') or [])
        receipts = [result] if action in ('differential','match_length') else result.get('differential_pairs',[])
        for receipt in receipts:
            active = [item for item in active if (item['operation'],set(item['members'])) !=
                      (receipt['operation'],set(receipt['members']))]
            active.append({k:receipt[k] for k in ('operation','members','group','target_mm','gap_mm','tolerance_mm',
                                                  'max_uncoupled_mm','trunk_ids') if k in receipt})
        if active:
            context['signal_constraints'] = active
        if candidate == parent:
            return {"state": "no_change", "mirror_id": mirror, "branch_id": branch, "result": result,
                    **limitations(raw['header'])}
        payload = await asyncio.to_thread(self._candidate_payload, candidate, raw, mirror, branch, action, result, context)
        denied = self.gate(p)
        if denied:
            return denied
        self._target(mirror, branch)
        candidate_id = self.store.save_serialized(_CANDIDATE, payload)
        return {"state": "completed", "mirror_id": mirror, "branch_id": candidate_id,
                "parent_id": branch, "result": result, **limitations(raw['header'])}

    async def _local_report(self, key, base, options, prior_key):
        from .drc import check_board

        if not options and key in self._local_reports:
            self._local_reports.move_to_end(key)
            return self._local_reports[key]
        board = base if prior_key is None else read_mirror(self.store.get(key))
        previous = self._local_reports.get(prior_key)

        def evaluate():
            spatial = BoardGeometry(board)
            return spatial, check_board(spatial, baseline=base, previous=previous, **options)

        value = await asyncio.to_thread(evaluate)
        if not options:
            self._local_reports[key] = value
            self._local_reports.move_to_end(key)
            if len(self._local_reports) > 8:
                self._local_reports.popitem(last=False)
        return value

    async def analyze(self, operation, p):
        from .planes import audit_return_paths
        from .routing_landings import inspect_pad_contacts
        from .scoring import compare_scores, score_board

        mirror = p["mirror_id"]
        branch = p.get("branch_id")
        key, metadata = self._target(mirror, branch)
        base = read_mirror(self.store.get(mirror))
        prior = ((metadata or {}).get("parent_id") or mirror) if branch else None
        options = {name: p[name] for name in ("annular_min_mm", "hole_gap_mm", "equal_length_tolerances_mm")
                   if p.get(name) is not None}
        spatial, report = await self._local_report(key, base, options, prior)
        identifiers = {"mirror_id": mirror, "branch_id": branch, "source_fingerprint": base.source.source_fingerprint}
        identifiers.update(limitations(self.store.read(mirror, 'header')))
        if operation == "overlay":
            from .layer_view import layer_overlay
            values = await asyncio.to_thread(layer_overlay,spatial,report,p.get('layer'),p['mode'],
                                             p.get('signal'),p.get('reference'))
            return {**identifiers,**values}
        if operation == "drc":
            data = report.as_dict()
            offset, limit = p.get("offset", 0), p.get("limit", 100)
            if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
                raise ValueError("无效的 DRC 分页参数")
            rows = data.pop("violations")
            manufacturing = p.get('manufacturing_profile')
            if profile_enabled(manufacturing):
                audit = await asyncio.to_thread(audit_manufacturing, spatial, manufacturing)
                fab_rows = audit.pop('violations')
                data['manufacturing'] = {**audit, 'total': len(fab_rows), 'violations': fab_rows[offset:offset+limit],
                                         'next_offset': offset+limit if offset+limit<len(fab_rows) else None}
            if p.get('return_paths') is not None:
                paths = p['return_paths']
                if not isinstance(paths, dict) or set(paths) != {'reference_net', 'signal_nets'}:
                    raise ValueError('无效的参考铜检查参数')
                data['return_paths'] = await asyncio.to_thread(audit_return_paths, spatial, **paths)
            if p.get('pad_contacts'):
                contacts = await asyncio.to_thread(lambda: tuple(inspect_pad_contacts(spatial)))
                weak = [row for row in contacts if row['weak']]
                data['pad_contacts'] = {
                    'scope':'同层贴片及通孔焊盘，线端沿同一盘内连续走线接入焊盘中心',
                    'total_contacts':len(contacts),
                    'centered_pads':len({row['pad_id'] for row in contacts if row['centered']}),
                    'weak_contacts':len(weak), 'items':weak[offset:offset+limit],
                    'next_offset':offset+limit if offset+limit<len(weak) else None,
                }
            return {**identifiers, **data, "violations": rows[offset:offset+limit], "total": len(rows),
                    "next_offset": offset+limit if offset+limit<len(rows) else None}
        context = {**(metadata or {}).get("context", {}), **(p.get("context") or {})}
        args = {"baseline": base, "preset": p.get("preset", "general"), "weights": p.get("weights"),
                "context": context}
        score = await asyncio.to_thread(score_board, spatial, report, **args)
        if operation != "compare":
            return {**identifiers, **score}
        if not branch:
            raise ValueError("请选择与基线对比的候选")
        original, findings = await self._local_report(mirror, base, options, None)
        baseline_score = await asyncio.to_thread(score_board, original, findings, **args)
        return {**identifiers, "baseline": baseline_score, "candidate": score,
                "delta": compare_scores(baseline_score, score)}
