"""Manufacturing apertures stay attached to their actual copper and native layers."""
from copy import deepcopy
from importlib import import_module, util
import math

import pytest


def api():
    assert util.find_spec('exiaor_eda_mcp.library_apertures'), 'Explicit manufacturing apertures are not implemented'
    return import_module('exiaor_eda_mcp.library_apertures')


def pad(number='1', **values):
    return {'number': number, 'kind': 'smd', 'shape': 'rect', 'x': 0., 'y': 0.,
            'width': 2., 'height': 2., 'rotation': 0., **values}


def square(x=0., y=0., half=.4):
    return [[x-half, y-half], [x+half, y-half], [x+half, y+half], [x-half, y+half]]


def aperture(kind='solder_mask', pads=None, points=None):
    return {'kind': kind, 'pads': ['1'] if pads is None else pads,
            'points': square() if points is None else points}


def normalized(pads=None, apertures=None, **extra):
    pads = [pad(suppress_mask=True)] if pads is None else pads
    fp = {'pads': pads, 'apertures': [aperture()] if apertures is None else apertures, **extra}
    return {**fp, **api().normalize_manufacturing(fp, pads)}


def test_normalization_closes_polygons_without_mutating_input_or_inventing_fields():
    fp = {'apertures': [aperture()]}
    before = deepcopy(fp)
    result = api().normalize_manufacturing(fp, [pad(suppress_mask=True)])
    assert fp == before
    assert result == {'apertures': [{'kind': 'solder_mask', 'pads': ['1'],
                                   'points': [[-.4, -.4], [.4, -.4], [.4, .4], [-.4, .4], [-.4, -.4]]}]}
    assert api().normalize_manufacturing({}, [pad()]) == {}


def test_connected_groups_allow_touching_chains_but_only_pairs_inside_each_group():
    pads = [pad(str(n), x=(n-1)*2) for n in range(1, 5)]
    fp = {'connected_pad_groups': [['1', '2', '3']]}
    result = api().normalize_manufacturing(fp, pads)
    assert result == fp
    assert api().connected_pairs(result) == {frozenset(('1', '2')), frozenset(('1', '3')), frozenset(('2', '3'))}
    assert api().connected_pairs({}) == set()


@pytest.mark.parametrize('groups', [None, {}, [['1']], [['1', '1']], [['1', '9']],
                                     [['1', '2'], ['2', '3']], [[1, '2']]])
def test_connected_groups_reject_malformed_duplicate_missing_or_shared_members(groups):
    with pytest.raises(ValueError, match='group|pad'):
        api().normalize_manufacturing({'connected_pad_groups': groups}, [pad('1'), pad('2', x=2), pad('3', x=4)])


@pytest.mark.parametrize('other', [pad('2', x=2.00001), pad('2', x=2, side='bottom'),
                                  pad('2', x=2, kind='tht', drill=.5),
                                  pad('2', x=1.9, y=1.9, shape='ellipse')])
def test_connected_groups_reject_separate_copper_sides_and_through_holes(other):
    with pytest.raises(ValueError, match='connected|side|SMD'):
        api().normalize_manufacturing({'connected_pad_groups': [['1', '2']]}, [pad('1', shape='ellipse'), other])


def test_group_connectivity_uses_rounded_rotated_copper_instead_of_bounding_boxes():
    pads = [pad('1', width=2, height=1, rotation=45, corner_radius=.4),
            pad('2', x=1.8, y=0, width=2, height=1, rotation=45, corner_radius=.4)]
    with pytest.raises(ValueError, match='connected'):
        api().normalize_manufacturing({'connected_pad_groups': [['1', '2']]}, pads)


@pytest.mark.parametrize('points', [[], [[0, 0], [.1, .1]], [[0, 0], [.1, .1], [.2, .2]],
    [[-.4, -.4], [.4, .4], [-.4, .4], [.4, -.4]],
    [[0, 0], [.1, 0], [.1, 0], [0, .1]],
    [[0, 0], [.1, 0], [0, float('nan')]],
    [[0, 0], [.1, 0], [float('inf'), .1]], [[False, 0], [.1, 0], [0, .1]],
    [[0, 0, 0], [.1, 0], [0, .1]]])
def test_apertures_reject_degenerate_self_intersecting_and_nonfinite_polygons(points):
    with pytest.raises(ValueError, match='polygon|point|finite|vert'):
        normalized(apertures=[aperture(points=points)])


def test_vertex_and_aperture_limits_accept_the_boundary_and_reject_one_more():
    ring = [[.4*math.cos(i*2*math.pi/256), .4*math.sin(i*2*math.pi/256)] for i in range(256)]
    assert len(normalized(apertures=[aperture(points=ring)])['apertures'][0]['points']) == 257
    ring.insert(1, [.4*math.cos(math.pi/256), .4*math.sin(math.pi/256)])
    with pytest.raises(ValueError, match='256|vert'):
        normalized(apertures=[aperture(points=ring)])
    assert len(normalized(apertures=[aperture() for _ in range(128)])['apertures']) == 128
    with pytest.raises(ValueError, match='128'):
        normalized(apertures=[aperture() for _ in range(129)])


@pytest.mark.parametrize('values', [None, {}, [{'kind': 'unknown', 'pads': ['1'], 'points': square()}],
    [aperture(pads=[])], [aperture(pads=['1', '1'])], [aperture(pads=['missing'])],
    [aperture(pads=[1])], [{**aperture(), 'layer': 5}], [{k: v for k, v in aperture().items() if k != 'pads'}]])
def test_apertures_reject_unknown_fields_kinds_and_invalid_pad_references(values):
    with pytest.raises(ValueError, match='aperture|pad'):
        normalized(apertures=values) if values is not None else api().normalize_manufacturing({'apertures': None}, [pad()])


@pytest.mark.parametrize('pads, apertures', [
    ([pad()], [aperture()]),
    ([pad(suppress_paste=True)], [aperture('paste')]),
    ([pad(suppress_mask=True)], []),
    ([pad(suppress_paste=True)], []),
    ([pad(kind='tht', suppress_mask=True)], [aperture()]),
    ([pad('1', suppress_mask=True), pad('2', suppress_mask=True, side='bottom')], [aperture(pads=['1', '2'])]),
    ([pad('1', suppress_mask=True), pad('2', x=5, suppress_mask=True)], [aperture(pads=['1', '2'])]),
])
def test_apertures_cannot_bypass_automatic_openings_sides_or_leave_pads_unopened(pads, apertures):
    with pytest.raises(ValueError, match='suppress|SMD|side|overlap|mask|aperture'):
        normalized(pads, apertures)


def test_aperture_can_span_connected_assigned_copper_but_cannot_bridge_a_gap():
    pads = [pad('1', x=-1, suppress_mask=True), pad('2', x=1, suppress_mask=True)]
    a = aperture(pads=['1', '2'], points=[[-1.5, -.4], [1.5, -.4], [1.5, .4], [-1.5, .4]])
    assert normalized(pads, [a])['apertures'][0]['pads'] == ['1', '2']
    pads[1]['x'] = 1.1
    with pytest.raises(ValueError, match='copper'):
        normalized(pads, [a])


def test_coverage_uses_rounded_copper_and_absolute_footprint_rotation():
    with pytest.raises(ValueError, match='copper'):
        normalized([pad(corner_radius=.5, suppress_mask=True)], [aperture(points=square(.9, .9, .05))])
    p = pad(x=3, y=4, width=2, height=1, rotation=90, suppress_mask=True)
    assert normalized([p], [aperture(points=square(3, 4.7, .1))])['apertures']
    with pytest.raises(ValueError, match='copper'):
        normalized([p], [aperture(points=square(3.7, 4, .1))])


def test_copper_coverage_accepts_roundoff_but_rejects_physical_excess():
    a = aperture(points=[[-1, -.4], [1+.5e-6, -.4], [1+.5e-6, .4], [-1, .4]])
    assert normalized(apertures=[a])['apertures']
    a['points'][1][0] = a['points'][2][0] = 1+2e-6
    with pytest.raises(ValueError, match='copper'):
        normalized(apertures=[a])


def test_paste_requires_known_mask_and_is_limited_to_custom_mask_opening():
    p = pad(suppress_mask=True, suppress_paste=True)
    assert normalized([p], [aperture(), aperture('paste', points=square(half=.2))])['apertures']
    with pytest.raises(ValueError, match='solder mask'):
        normalized([p], [aperture(), aperture('paste', points=square(half=.5))])
    p.pop('suppress_mask')
    with pytest.raises(ValueError, match='explicit|inherited'):
        normalized([p], [aperture('paste')])


@pytest.mark.parametrize('side, key', [('top', 'topSolderMask'), ('bottom', 'bottomSolderMask')])
def test_paste_uses_explicit_normal_solder_expansion_for_the_matching_side(side, key):
    p = pad(side=side, suppress_paste=True, mask_expansion={key: -.5})
    assert normalized([p], [aperture('paste')])['apertures']
    with pytest.raises(ValueError, match='solder mask'):
        normalized([p], [aperture('paste', points=square(half=.6))])


def test_unrelated_custom_solder_mask_cannot_authorize_paste_for_another_pad():
    pads = [pad('1', suppress_mask=True), pad('2', suppress_paste=True)]
    with pytest.raises(ValueError, match='explicit|inherited'):
        normalized(pads, [aperture(), aperture('paste', pads=['2'])])


def test_paste_can_use_union_of_custom_and_explicit_normal_mask_on_assigned_pads():
    pads = [pad('1', x=-1, suppress_mask=True, suppress_paste=True),
            pad('2', x=1, suppress_paste=True, mask_expansion={'topSolderMask': 0})]
    values = [aperture(points=[[-1.5, -.5], [0, -.5], [0, .5], [-1.5, .5]]),
              aperture('paste', pads=['1', '2'], points=[[-1.2, -.4], [1.2, -.4], [1.2, .4], [-1.2, .4]])]
    assert len(normalized(pads, values)['apertures']) == 2


@pytest.mark.parametrize('side, mask, paste', [('top', 'topSolderMask', 'topPasteMask'),
                                            ('bottom', 'bottomSolderMask', 'bottomPasteMask')])
def test_suppression_expansions_use_only_active_side_and_hide_the_full_pad(side, mask, paste):
    p = pad(side=side, width=2.54, height=1.27, suppress_mask=True, suppress_paste=True)
    assert api().suppressed_expansions(p) == {mask: -2.54, paste: -2.54}
    assert api().suppressed_expansions(pad(kind='tht')) == {}
    p['mask_expansion'] = {mask: 0}
    with pytest.raises(ValueError, match='mask_expansion|conflict'):
        api().suppressed_expansions(p)


def test_suppression_does_not_overwrite_independent_explicit_expansion():
    p = pad(suppress_paste=True, mask_expansion={'topSolderMask': .1})
    assert api().suppressed_expansions(p) == {'topPasteMask': -2.}
    assert p['mask_expansion'] == {'topSolderMask': .1}
    with pytest.raises(ValueError, match='SMD'):
        api().suppressed_expansions(pad(kind='tht', suppress_mask=True))


def test_native_planning_preserves_order_side_units_and_the_native_pad_y_sign():
    pads = [pad('1', x=2.54, y=5.08, width=2.54, height=2.54, suppress_mask=True, suppress_paste=True),
            pad('2', side='bottom', width=2.54, height=2.54, suppress_mask=True, suppress_paste=True)]
    p1 = [[1.905, 4.445], [3.175, 4.445], [3.175, 5.715], [1.905, 5.715]]
    p2 = [[-.635, -.635], [.635, -.635], [.635, .635], [-.635, .635]]
    fp = normalized(pads, [aperture(points=p1), aperture('paste', points=p1),
                           aperture(pads=['2'], points=p2), aperture('paste', pads=['2'], points=p2)])
    planned = api().planned_apertures(fp)
    assert [row['layer'] for row in planned] == [5, 7, 6, 8]
    assert [(row['kind'], row['fill_mode'], row['width'], row['pad_numbers']) for row in planned] == [
        ('FILL', 0, 1., ['1']), ('FILL', 0, 1., ['1']), ('FILL', 0, 1., ['2']), ('FILL', 0, 1., ['2'])]
    path = planned[0]['paths'][0]
    assert path[2] == 'L'
    assert path[:2]+path[3:] == pytest.approx([75, 175, 125, 175, 125, 225, 75, 225, 75, 175])


def test_offset_aperture_and_pad_centres_share_the_installed_host_point_frame():
    p = pad(x=.1875, y=.254, suppress_mask=True)
    fp = normalized([p], [aperture(points=[[-.0665, .127], [.4415, .127],
                                          [.4415, .381], [-.0665, .381]])])
    path = api().planned_apertures(fp)[0]['paths'][0]
    # Installed Pad.create and EG (Polyline/Fill) both construct Point(x/10,
    # y/10). MathPolygon.getSource and the UI bridge return/forward unchanged
    # coordinates. A path-only Y inversion would detach this opening.
    native_points = [path[:2]]+[path[i:i+2] for i in range(3, len(path)-2, 2)]
    native_centre = [sum(point[i] for point in native_points)/4 for i in (0, 1)]
    assert native_centre == pytest.approx([7.381889763779528, 10.])
    assert [point[1] for point in native_points] == pytest.approx([5., 5., 15., 15.])


def native_fixture():
    p = pad(width=2.54, height=2.54, suppress_mask=True, suppress_paste=True)
    fp = normalized([p], [aperture(points=square(half=.635)), aperture('paste', points=square(half=.254))])
    actual = [
        {'kind': 'FILL', 'layer': 5, 'width': .2, 'fill_mode': 0,
         'paths': [[-25, 25, 'L', 25, 25, 25, -25, -25, -25, -25, 25]]},
        {'kind': 'FILL', 'layer': 7, 'width': .2, 'fill_mode': 0,
         'paths': [[-10, 10, 'L', 10, 10, 10, -10, -10, -10, -10, 10]]}]
    return fp, actual


def test_verification_accepts_cyclic_start_reversal_and_native_numeric_tolerance():
    fp, actual = native_fixture()
    actual[0]['paths'] = [[25, -25, 'L', 25, 25, -25, 25, -25, -25, 25, -25]]
    actual[1]['paths'][0][0] += .0001
    actual[1]['paths'][0][-2] += .0001
    assert api().verify_apertures(fp, actual) == 2
    assert api().verify_apertures(fp, actual[:1], prefix=True) == 1
    assert api().verify_apertures(fp, [], prefix=True) == 0
    for row in actual:row['width'] = .2
    assert api().verify_apertures(fp, actual, exported=True) == 2


def test_verification_tolerance_does_not_depend_on_which_vertex_sorts_first():
    fp, actual = native_fixture()
    # Shift the canonical lower-left vertex; the other left-hand vertex now
    # sorts first even though the physical polygon differs only by roundoff.
    actual[0]['paths'][0][7] += .0001
    assert api().verify_apertures(fp, actual) == 2


@pytest.mark.parametrize('fault', ['missing', 'extra', 'kind', 'layer', 'width', 'fill_mode',
                                   'nan', 'boolean', 'coordinate', 'extra_path', 'arc', 'shape', 'order'])
def test_verification_rejects_native_loss_extra_geometry_and_manufacturing_drift(fault):
    fp, actual = native_fixture()
    if fault == 'missing':actual.pop()
    elif fault == 'extra':actual.append(deepcopy(actual[0]))
    elif fault == 'kind':actual[0]['kind'] = 'REGION'
    elif fault == 'layer':actual[0]['layer'] = 6
    elif fault == 'width':actual[0]['width'] = .1
    elif fault == 'fill_mode':actual[0]['fill_mode'] = 1
    elif fault == 'nan':actual[0]['width'] = float('nan')
    elif fault == 'boolean':actual[0]['width'] = True
    elif fault == 'coordinate':actual[0]['paths'][0][3] += .001
    elif fault == 'extra_path':actual[0]['paths'].append(deepcopy(actual[0]['paths'][0]))
    elif fault == 'arc':actual[0]['paths'][0][2] = 'ARC'
    elif fault == 'shape':actual[0]['paths'][0][3:7] = [-25, -25, 25, 25]
    elif fault == 'order':actual.reverse()
    with pytest.raises(ValueError, match='aperture'):
        api().verify_apertures(fp, actual)


def test_prefix_verification_never_accepts_extra_apertures_or_incorrect_saved_width():
    fp, actual = native_fixture()
    with pytest.raises(ValueError, match='aperture'):
        api().verify_apertures(fp, actual+[deepcopy(actual[0])], prefix=True)
    for exported in (False, True):
        for width in (.1, 1., .201):
            actual[0]['width'] = width
            with pytest.raises(ValueError, match='aperture'):
                api().verify_apertures(fp, actual, exported=exported)
