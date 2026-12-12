"""Describe what the source actually realized, independently of its pour outlines."""
from shapely.ops import unary_union

from .pour_preview import PROVENANCE
from .spatial import _polygons, connectivity


def inspect_pours(spatial):
    """Measure definition, realized islands and exterior copper in mm² per layer."""
    board = spatial.board
    nets = {spatial.features[pour.boundary_id].net for pour in board.copper_pours}
    islands = connectivity(spatial, nets)
    rows = []
    for pour in board.copper_pours:
        boundary = spatial.features[pour.boundary_id]
        shape = spatial.regions.get(boundary.id)
        fill_ids = set(pour.filled_ids)
        for layer in boundary.layers:
            parts = [spatial.copper[i].shape for source in fill_ids
                     for i in spatial.copper_by_feature[source] if spatial.copper[i].layer == layer]
            realized = unary_union(parts)
            if pour.rebuilt:
                state = 'rebuilt' if parts else 'rebuilt_empty'
            elif parts:
                state = 'preview' if any(spatial.features[uid].provenance == PROVENANCE for uid in fill_ids) else 'captured'
            else:
                state = 'unavailable'
            rows.append({
                'boundary_id': boundary.id, 'name': boundary.label, 'net': boundary.net, 'layer': layer,
                'priority': pour.priority, 'style': pour.style, 'keeps_islands': pour.keep_islands,
                'definition_mm2': shape.area if shape is not None else None,
                'definition_outside_board_mm2': shape.difference(spatial.outline).area if shape is not None else None,
                'fill_state': state, 'filled_ids': sorted(fill_ids),
                'filled_mm2': realized.area if state != 'unavailable' else None,
                'filled_outside_board_mm2': realized.difference(spatial.outline).area if state != 'unavailable' else None,
                'island_areas_mm2': sorted((piece.area for piece in _polygons(realized)), reverse=True)
                if state != 'unavailable' else None,
                'net_pad_islands': sorted(len(group.pads) for group in islands.get(boundary.net, ())),
            })
    return rows
