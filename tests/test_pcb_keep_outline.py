"""Fixed-outline plans do not depend on a previous resize receipt."""
from copy import deepcopy

import pytest

from exiaor_eda_mcp.pcb_pad_measurement import confirm_center
from test_pcb_partial import NormalizingHost, row


def synced():
    h = NormalizingHost()
    h.scene['records'][0]['properties'].update(polyType='NORMAL', path=['R', 0, 500, 1000, 1000, 0, 0])
    h.p['keep_outline'] = True
    h.data['snap'] = deepcopy(h.scene)
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize('role', ['NORMAL', 'BOARD_OUTLINE'])
@pytest.mark.parametrize('save', [False, True])
async def test_only_translate_after_sync(role, save):
    h = synced()
    h.scene['records'][0]['properties']['polyType'] = role
    h.data['snap'] = deepcopy(h.scene)
    plan = await h.pcb_placement_optimize(h.p)
    assert not h.writes and plan['state'] == 'ready' and plan['stage'] == 'placement'
    assert plan['keep_outline'] and plan['before'] == plan['after']
    assert plan['outline_proof']['resize_allowed'] is False
    assert plan['targets'] == [dict(ref='B', primitive_id='B', after=dict(x=500, y=-200))]
    r = await h.submit(plan, save=save)
    assert r['verified'] and r['outline_unchanged'] and r['fixed_count'] == 1 and r['saved'] is save
    assert h.writes == ['pcb_PrimitiveComponent.modify'] + ['pcb_Document.save']*save
    assert h.scene['records'][0] == h.data['snap']['records'][0]
    assert h.scene['devices'][0] == h.data['snap']['devices'][0]
    with pytest.raises(ValueError):
        await h.submit(plan)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['implicit', 'mode', 'type', 'resize', 'origin', 'locked', 'disabled',
                                     'group', 'partition', 'duplicate', 'size', 'layer', 'second',
                                     'outline_job_id', 'placement_job_id'])
async def test_reject_uncertain_board_without_edits(failure):
    h = synced()
    poly = h.scene['records'][0]['properties']
    if failure == 'implicit':
        h.p.pop('keep_outline')
    elif failure == 'mode':
        h.p.pop('mode')
    elif failure == 'type':
        h.p['keep_outline'] = 1
    elif failure == 'resize':
        h.p['board'].update(y_mm=-13.7, height_mm=26.4)
        poly['polyType'] = 'BOARD_OUTLINE'
    elif failure == 'origin':
        h.p['board']['x_mm'] = 1
    elif failure == 'locked':
        poly['locked'] = True
    elif failure == 'disabled':
        h.scene['records'][-2]['properties']['use'] = False
    elif failure == 'group':
        poly['groupId'] = 1
    elif failure == 'partition':
        poly['partitionId'] = 1
    elif failure == 'duplicate':
        h.layer_count = 2
    elif failure == 'size':
        h.text = '板子尺寸: 25.4mm x 12.7mm'
    elif failure == 'layer':
        h.scene['records'].append(row('LAYER', 'extra', layerId=12, layerType='OUTLINE'))
    elif failure == 'second':
        h.scene['records'].append(row('POLY', 'extra', **poly))
    else:
        h.p[failure] = 'old'
    h.data['snap'] = deepcopy(h.scene)
    with pytest.raises(ValueError):
        await h.pcb_placement_optimize(h.p)
    assert not h.writes


@pytest.mark.asyncio
async def test_recheck_before_edit():
    h = synced()
    plan = await h.pcb_placement_optimize(h.p)
    h.layer_count = 2
    r = await h.submit(plan)
    assert not h.writes and r['state'] == 'failed'


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['restore_role', 'stale_size', 'fixed', 'pad', 'silk', 'net'])
async def test_never_accept_an_unreviewed_change(fault):
    h = synced()
    plan = await h.pcb_placement_optimize(h.p)
    h.fault = fault
    r = await h.submit(plan, save=True)
    assert r['state'] == 'needs_review' and not r.get('verified')
    assert 'pcb_PrimitivePolyline.modify' not in h.writes


def test_plated_hole_requires_two_consistent_envelopes():
    old = dict(PrimitiveType='ComponentPad', PrimitiveId='Bp', ParentComponentPrimitiveId='B',
               Layer=12, Metallization=True, Rotation=90, Pad=['ELLIPSE', 1.8, 70.9],
               Hole=['ROUND', 39.37], HoleOffsetX=-.012, HoleOffsetY=0, X=0, Y=0)
    new = dict(old, X=20.1, Y=10.1)
    prior = dict(minX=-35.393, maxX=35.473, minY=-35.393, maxY=35.473)
    delta = dict(X=20.04, Y=10.04)
    post = {k: v+delta[k[-1]] for k, v in prior.items()}
    assert confirm_center(old, new, 'B', delta, post, prior=prior)
    assert not confirm_center(old, new, 'B', delta, post)
    assert not confirm_center(old, new, 'B', delta, dict(post, minX=post['minX']+.001), prior=prior)
    for fault in [dict(Metallization=False), dict(HoleOffsetX=19), dict(Hole=['ROUND', 80]),
                  dict(Pad=['ELLIPSE', 1.7, 70.9]), dict(ParentComponentPrimitiveId='A'),
                  dict(Layer=1), dict(SpecialPad=True), dict(X=20), dict(Rotation=60)]:
        assert not confirm_center(old, dict(new, **fault), 'B', delta, post, prior=prior)
