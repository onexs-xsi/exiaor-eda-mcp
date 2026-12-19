"""Portable, review-only proposals tied to the exact board and current edits."""
import json

from shapely.geometry import mapping

from .board_lab.keyboard import fingerprint, xy


def unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('建议单含重复字段或位号')
    return obj


class KeyPlan:
    def __init__(self, board, selection, source):
        self.board = board
        self.source = source
        self.initial = {u: board.parts[u].anchor_mm for u in selection}
        self.targets = dict(self.initial)
        self.pinned = set(selection) & (board.locked | board.saved_pins)
        self.gap = board.gap
        self.undo_stack = []
        self.redo_stack = []
        self.alias = {u: board.name(u) for u in selection}
        if len(set(self.alias.values())) != len(self.alias):
            self.alias = {u:u for u in selection}

    def change(self, updates):
        if not set(updates) <= set(self.targets):
            raise ValueError('建议包含当前选择以外的器件')
        moved = {u: xy(pos) for u, pos in updates.items() if xy(pos) != self.targets[u]}
        if set(moved) & self.pinned:
            raise ValueError('建议试图移动已固定的按键')
        if moved:
            self.undo_stack = self.undo_stack[-99:] + [self.targets]
            self.redo_stack.clear()
            self.targets = {**self.targets, **moved}

    def history(self, redo=False):
        src, dst = (self.redo_stack, self.undo_stack) if redo else (self.undo_stack, self.redo_stack)
        if src:
            dst.append(self.targets)
            self.targets = src.pop()

    def pin(self, uid):
        if uid in self.board.locked:
            raise ValueError('源板已锁定该器件')
        self.pinned.symmetric_difference_update([uid])
        # A new lock defines a new editing boundary.
        self.undo_stack.clear()
        self.redo_stack.clear()

    def align(self, columns, pitch_x, pitch_y):
        x, y = next(iter(self.targets.values()))
        self.change({u: (x+i%columns*pitch_x, y-i//columns*pitch_y)
                     for i, u in enumerate(self.targets) if u not in self.pinned})

    def changed(self):
        return {u: pos for u, pos in self.targets.items() if self.initial[u] != pos}

    def payload(self):
        errors = self.board.check(self.targets, self.gap)
        if errors or not self.changed():
            raise ValueError('请先完成模型核对并消除冲突，至少调整一个键位')
        moved = self.changed()
        return dict(action='key_layout', component_ids=list(moved), key_positions_mm=moved,
                    mechanical=dict(models=self.board.models, gap_mm=self.gap))

    def base(self):
        return fingerprint([self.source, self.targets, sorted(self.pinned), self.gap, self.board.models])

    def exchange(self):
        b = self.board
        fixed = [{'name': b.name(u) if u in b.parts else b.obstacles[u][0], 'shape': mapping(shape)}
                 for u, shape in b.envelopes.items() if u not in self.targets and not shape.is_empty]
        keys = {}
        for uid, alias in self.alias.items():
            part = b.parts[uid]
            shape = b.envelopes[uid]
            keys[alias] = dict(id=uid, part=part.label, footprint=part.footprint_ref,
                               locked=uid in self.pinned, original_mm=self.initial[uid],
                               relative_envelope=mapping(b.shifted(uid, shape, (0, 0))),
                               model=b.models.get(uid))
        return json.dumps(dict(schema='key-review/1', source=self.source, units='mm', y='up',
                               outline=mapping(b.outline), gap_mm=self.gap, fixed=fixed, keys=keys,
                               conflicts=self.board.check(self.targets, self.gap),
                               proposal=dict(base=self.base(), targets_mm={
                                   self.alias[u]: at for u, at in self.targets.items()})), ensure_ascii=False)

    def accept(self, data):
        if len(data) > 8_000_000:
            raise ValueError('建议单过大，请只粘贴 proposal 对象')
        obj = json.loads(data, object_pairs_hook=unique_keys)
        if isinstance(obj, dict):
            obj = obj.get('proposal', obj)
        if not isinstance(obj, dict) or obj.get('base') != self.base():
            raise ValueError('板、模型、锁定或键位已变化，请重新复制协作单')
        positions = obj.get('targets_mm')
        ids = {name:u for u, name in self.alias.items()}
        if not isinstance(positions, dict) or not positions or not set(positions) <= set(ids):
            raise ValueError('请按本次协作单位号填写 targets_mm')
        self.change({ids[name]: pos for name, pos in positions.items()})
