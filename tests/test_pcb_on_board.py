from copy import deepcopy

import pytest

from exiaor_eda_mcp.pcb_pad_measurement import confirm_center
from test_pcb_keep_outline import synced
from test_pcb_partial import part, row


def placed():
    h = synced()
    h.scene['devices'][1] = part('B', 800, -300)
    h.scene['records'][-1]['properties'].update(y=-300)
    h.scene['records'][2]['properties'].update(y=-330)
    h.data['snap'] = deepcopy(h.scene)
    h.p.update(on_board_refs=['B'])
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize('save', [False, True])
async def test_explicit_translation_preserves_fixed_and_outline(save):
    h = placed()
    plan = await h.pcb_placement_optimize(h.p)
    assert plan['state'] == 'ready' and plan['on_board_refs'] == ['B'] and not h.writes
    result = await h.submit(plan, save=save)
    assert result['verified'] and result['on_board_refs'] == ['B'] and result['outline_unchanged']
    assert result['changed_ids'] == ['B'] and result['fixed_count'] == 1
    assert h.writes == ['pcb_PrimitiveComponent.modify'] + ['pcb_Document.save']*save


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', [None, False, True, '*', 'B', ['*'], [], ['A'], ['B', 'B'], ['A','B'], [3]])
async def test_no_implicit_or_overbroad_scope(invalid):
    h = placed()
    plan = await h.pcb_placement_optimize(h.p)
    h.p['on_board_refs'] = invalid
    if invalid is None:
        h.p.pop('on_board_refs')
    with pytest.raises(ValueError):
        await h.pcb_placement_optimize(h.p)
    with pytest.raises(ValueError):
        await h.submit(plan)
    assert not h.writes and 'pcb-preserve-fixed:'+plan['plan_id'] not in h.data


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['mode', 'keep', 'locked', 'group', 'rotate', 'zero', 'via', 'offboard'])
async def test_explicit_list_never_relaxes_protections(fault):
    h = placed()
    src = h.scene['records'][-1]['properties']
    if fault == 'mode':
        h.p.pop('mode')
    elif fault == 'keep':
        h.p.pop('keep_outline')
    elif fault == 'locked':
        src['locked'] = h.scene['devices'][1]['PrimitiveLock'] = True
    elif fault == 'group':
        src['groupId'] = 1
    elif fault == 'rotate':
        h.p['placements'][0]['rotation'] = 90
    elif fault == 'zero':
        h.p['placements'][0].update(x_mm=20.32, y_mm=-7.62)
    elif fault == 'via':
        h.scene['records'].append(row('VIA', 'via'))
    else:
        h = synced()
        h.p['on_board_refs'] = ['B']
    h.data['snap'] = deepcopy(h.scene)
    with pytest.raises(ValueError):
        await h.pcb_placement_optimize(h.p)
    assert not h.writes


@pytest.mark.asyncio
async def test_apply_still_requires_explicit_fixed_outline():
    h = placed()
    plan = await h.pcb_placement_optimize(h.p)
    h.p.pop('keep_outline')
    with pytest.raises(ValueError):
        await h.submit(plan)
    assert not h.writes


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['vacate', 'cycle', 'conflict'])
async def test_order_and_conflicts(case):
    h = placed()
    h.scene['devices'].append(part('C', 500, -200))
    h.scene['records'].append(row('COMPONENT', 'C', x=500, y=-200, angle=0, layerId=1, groupId=0, locked=False))
    h.data['snap'] = deepcopy(h.scene)
    if case == 'conflict':
        h.p['fixed_refs'].append('C')
    else:
        h.p['on_board_refs'] = ['C', 'B']
        x, y = (800, -300) if case == 'cycle' else (700, -50)
        h.p['placements'].append(dict(ref='C', x_mm=x*.0254, y_mm=y*.0254))
    plan = await h.pcb_placement_optimize(h.p)
    assert not h.writes
    if case == 'vacate':
        assert plan['state'] == 'ready' and [m['ref'] for m in plan['targets']] == ['C', 'B']
    else:
        assert plan['state'] == 'blocked' and 'plan_id' not in plan
        assert plan['issues'][0]['rule'] == ('occupied_translation_cycle' if case == 'cycle'
                                             else 'footprint_envelope_spacing')


def test_square_plated_pad_requires_two_confirmed_native_boxes():
    pad = dict(PrimitiveType='ComponentPad', PrimitiveId='Bp', ParentComponentPrimitiveId='B',
               Layer=12, Metallization=True, Rotation=0, Pad=['RECT', 110.2, 110.2, 0],
               Hole=['ROUND', 59.0551], HoleOffsetX=0, HoleOffsetY=0, X=0, Y=0)
    old = dict(minX=-55.1087, maxX=55.1275, minY=-55.1181, maxY=55.1181)
    shift = dict(X=10.045, Y=-375.22)
    post = {k: v+shift[k[-1]] for k, v in old.items()}
    moved = dict(pad, X=10.1, Y=-375.2)
    assert confirm_center(pad, moved, 'B', shift, post, prior=old)
    assert not confirm_center(pad, moved, 'B', shift, post)
    for shape in [['RECT', 110.2, 110.2, 1], ['RECT', 2.8, 110.2, 0], ['RECT', 110.1, 110.2, 0],
                  ['RECT', 110.2, 110.2], ['OVAL', 110.2, 110.2]]:
        assert not confirm_center(pad, dict(moved, Pad=shape), 'B', shift, post, prior=old)
    assert not confirm_center(pad, moved, 'B', shift, dict(post, maxX=post['maxX']+.01), prior=old)
