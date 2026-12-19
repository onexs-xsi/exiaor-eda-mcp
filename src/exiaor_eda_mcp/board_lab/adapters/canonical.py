"""Portable Board IR adapter for exercising the format boundary without an EDA host."""
from dataclasses import replace

from ...store import fingerprint
from ..ir import BoardSnapshot

_FORMAT = 'exiaor-eda-mcp.board-ir'


def export_board(board):
    """Preserve geometry and evidence while removing host connection and primitive keys."""
    source = replace(board.source, adapter='canonical', project_id='', document_id='', tab_id='', layer_ids={}, object_ids={})
    warnings = tuple(replace(row, source_ref='') for row in board.coverage_warnings)
    payload = replace(board, source=source, coverage_warnings=warnings).as_dict()
    return {'format': _FORMAT, 'board': payload, 'sha256': fingerprint(payload)}


class CanonicalBoardAdapter:
    def decode(self, capture: dict) -> BoardSnapshot:
        if capture.get('format') not in (_FORMAT, 'otool.board-ir') or not isinstance(capture.get('board'), dict):
            raise ValueError('无法识别 Canonical Board IR 交换格式')
        payload = capture['board']
        if fingerprint(payload) != capture.get('sha256'):
            raise ValueError('Canonical Board IR 校验和不匹配')
        board = BoardSnapshot.from_dict(payload)
        features = {f.id: f for f in board.features}
        layers = {layer.id for layer in board.layers}
        copper = {layer.id for layer in board.layers if layer.copper_index is not None}
        if (len(features) != len(board.features) or len(layers) != len(board.layers)
                or board.source.adapter != 'canonical' or board.source.layer_ids or board.source.object_ids
                or any(set(f.layers)-layers or (f.owner_id and f.owner_id not in features) for f in board.features)
                or any(set(net.pad_ids)-features.keys() for net in board.nets)):
            raise ValueError('Canonical Board IR 的图元、层、网络或源绑定无效')
        for key, span in board.plated_spans.items():
            if (key not in features or span not in features or features[key].plated is not True
                    or features[span].plated is not True or not features[key].hole or not features[span].hole
                    or board.plated_spans.get(span) != span):
                raise ValueError('Canonical Board IR 的跨层镀孔关联无效')
        seen = set()
        for pour in board.copper_pours:
            boundary = features.get(pour.boundary_id)
            ids = {pour.boundary_id, *pour.filled_ids}
            if (not boundary or boundary.kind != 'pour' or not boundary.layers or set(boundary.layers)-copper
                    or len(ids) != len(pour.filled_ids)+1 or seen.intersection(ids)
                    or any(key not in features or features[key].kind != 'poured' or features[key].net != boundary.net
                           or set(features[key].layers) != set(boundary.layers) for key in pour.filled_ids)):
                raise ValueError('Canonical Board IR 的铺铜定义或实填关联无效')
            seen.update(ids)
        return board
