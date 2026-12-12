"""Names and visibility of immutable local snapshots and routing history."""

import json

from ..store import fingerprint

CANDIDATE_KIND = 'board-lab-candidate'
ROUTING_OPERATION = 'board_lab.routing_experiment'
ACTIVE_RUN_STATES = {'queued', 'running', 'cancelling'}
MAX_CANDIDATE_NAME = 40

_CANDIDATES = """
    FROM artifacts AS a
    LEFT JOIN board_lab_retained_candidates AS k ON k.branch_id=a.id
    LEFT JOIN board_lab_archived_history AS h ON h.item_id=a.id
    WHERE a.kind=? AND json_extract(a.value,'$.candidate.mirror_id')=?
"""


def routing_runs(db, mirror):
    rows = db.execute(
        """SELECT j.id,j.state,json_extract(j.value,'$.submitted_at'),json_extract(j.value,'$.result.state') FROM jobs AS j
           LEFT JOIN board_lab_archived_history AS h ON h.item_id=j.id
           WHERE h.item_id IS NULL AND json_extract(j.value,'$.operation')=?
             AND json_extract(j.value,'$.mirror_id')=? ORDER BY j.rowid DESC""",
        (ROUTING_OPERATION, mirror),
    )
    return [{'id': key, 'state': state, 'submitted_at': submitted, 'result_state': outcome}
            for key, state, submitted, outcome in rows]


def _candidate_row(row):
    uid, raw, name, archived = row
    data = json.loads(raw)
    return {'branch_id': uid, 'parent_id': data['parent_id'], 'merge_parent_id': data.get('merge_parent_id'),
            'operation': data['operation'], 'created_at': data['created_at'],
            'run_id': (data.get('result') or {}).get('run_id'), 'round': (data.get('result') or {}).get('round'),
            'retained_name': name, 'archived': bool(archived)}


class CandidateHistory:
    def __init__(self, lab):
        self.lab = lab
        self.db = lab.store.db

    def branches(self, mirror, offset, limit, current):
        select = "SELECT a.id,json_extract(a.value,'$.candidate'),k.name,h.item_id IS NOT NULL " + _CANDIDATES
        rows = self.db.execute(
            select + ' AND h.item_id IS NULL ORDER BY k.name IS NULL,a.rowid DESC LIMIT ? OFFSET ?',
            (CANDIDATE_KIND, mirror, limit + 1, offset),
        )
        items = [_candidate_row(row) for row in rows]
        result = {'mirror_id': mirror, 'items': items[:limit], 'offset': offset,
                  'next_offset': offset + limit if len(items) > limit else None}
        if current and all(row['branch_id'] != current for row in result['items']):
            row = self.db.execute(select + ' AND a.id=?', (CANDIDATE_KIND, mirror, current)).fetchone()
            if row:
                result['current'] = _candidate_row(row)
        return result

    def _preview(self, mirror):
        branches = list(self.db.execute(
            'SELECT a.id,k.name ' + _CANDIDATES + ' AND h.item_id IS NULL ORDER BY a.id',
            (CANDIDATE_KIND, mirror),
        ))
        runs = routing_runs(self.db, mirror)
        candidates = [uid for uid, name in branches if name is None]
        history = [row['id'] for row in runs]
        archived = dict(self.db.execute(
            'SELECT kind,COUNT(*) FROM board_lab_archived_history WHERE mirror_id=? GROUP BY kind', (mirror,),
        ))
        active = any(row['state'] in ACTIVE_RUN_STATES for row in runs)
        result = {'mirror_id': mirror, 'candidate_count': len(candidates), 'run_count': len(history),
                  'retained_count': len(branches) - len(candidates), 'active_run': active,
                  'archived_candidate_count': archived.get('candidate', 0),
                  'archived_run_count': archived.get('run', 0),
                  'preview_token': fingerprint([mirror, branches, sorted(history), active, archived])}
        return result, candidates, history

    def dispatch(self, p):
        mirror, action = p['mirror_id'], p['action']
        self.lab._verify(mirror)
        if action == 'preview':
            return self._preview(mirror)[0]
        if action not in ('retain', 'release', 'archive', 'restore'):
            raise ValueError('未知的候选管理操作')
        denied = self.lab.gate(p)
        if denied:
            return denied

        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if action in ('retain', 'release'):
                branch = p.get('target_branch_id')
                if not branch:
                    raise ValueError('请选择要管理的本地候选')
                self.lab._target(mirror, branch)
                if action == 'release':
                    self.db.execute('DELETE FROM board_lab_retained_candidates WHERE branch_id=?', (branch,))
                    return {'state': 'released', 'branch_id': branch}
                name = p.get('name')
                if (not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_CANDIDATE_NAME
                        or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)):
                    raise ValueError(f'请输入 1 至 {MAX_CANDIDATE_NAME} 个字符的单行候选名称')
                name = name.strip()
                self.db.execute(
                    'INSERT OR REPLACE INTO board_lab_retained_candidates VALUES (?,?)', (branch, name),
                )
                self.db.execute('DELETE FROM board_lab_archived_history WHERE item_id=?', (branch,))
                return {'state': 'retained', 'branch_id': branch, 'retained_name': name}

            if action == 'restore':
                restored = self.db.execute('DELETE FROM board_lab_archived_history WHERE mirror_id=?', (mirror,))
                return {'state': 'restored', 'restored_count': restored.rowcount}

            result, candidates, history = self._preview(mirror)
            if result['active_run']:
                raise ValueError('等待当前布线迭代结束后再清理历史')
            if p.get('preview_token') != result['preview_token']:
                raise ValueError('历史列表已变化，请重新核对清理范围')
            rows = [(uid, mirror, 'candidate') for uid in candidates]
            rows.extend((uid, mirror, 'run') for uid in history)
            self.db.executemany('INSERT INTO board_lab_archived_history VALUES (?,?,?)', rows)
            return {'state': 'archived', 'candidate_count': len(candidates), 'run_count': len(history),
                    'retained_count': result['retained_count']}
