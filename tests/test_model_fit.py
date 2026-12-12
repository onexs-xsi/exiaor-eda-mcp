import pytest

from exiaor_eda_mcp import library_models


def test_model_fit_normalizes_xy_center_and_bottom_before_alignment():
    result = library_models.fit_transform(
        {'min': [-1, -18.872, -8.4], 'max': [18.2, 18.872, 0]},
        [[0, 17.272, 0], [0, -17.272, 0]],
        [[0, 17.272, 0], [0, -17.272, 0]],
    )
    assert result['transform'] == pytest.approx([19.2/.0254, 37.744/.0254, 8.4/.0254, 0, 0, 0, 8.6/.0254, 0, -8.4/.0254])
    assert result['max_anchor_error_mm'] == pytest.approx(0, abs=1e-10)
    assert result['fitted_bounds_mm']['min'] == pytest.approx([-1, -18.872, -8.4])
    assert result['fitted_bounds_mm']['max'] == pytest.approx([18.2, 18.872, 0])


def test_model_fit_uses_official_z_x_y_rotation_order():
    result = library_models.fit_transform(
        {'min': [-1, -1, 0], 'max': [1, 1, 2]},
        [[-1, 0, 0], [1, 0, 0]],
        [[0, -1, 0], [0, 1, 0]],
        rotation_zxy_deg=[90, 0, 0],
    )
    assert result['transform'][3:6] == [90, 0, 0]
    assert result['max_anchor_error_mm'] < 1e-9


def test_model_fit_refuses_to_stretch_model_to_wrong_pad_pitch():
    with pytest.raises(ValueError, match='anchor|pitch'):
        library_models.fit_transform(
            {'min': [-1, -1, 0], 'max': [1, 1, 2]},
            [[-1, 0, 0], [1, 0, 0]], [[-2, 0, 0], [2, 0, 0]],
        )


def test_mixed_axis_rotation_is_rejected_until_native_convention_is_verified():
    with pytest.raises(ValueError, match='Mixed-axis'):
        library_models.fit_transform(
            {'min':[-1,-1,0], 'max':[1,1,2]}, [[-1,0,0],[1,0,0]],
            [[-1,0,0],[1,0,0]], rotation_zxy_deg=[90,90,0])


@pytest.mark.parametrize('bounds,anchors', [
    ({'min': [0,0,0], 'max': [1,1,0]}, [[0,0,0], [1,0,0]]),
    ({'min': [0,0,0], 'max': [1,1,1]}, [[0,0,0], [2,0,0]]),
    ({'min': [0,0,0], 'max': [1,1,1]}, [[0,0,0], [0,0,0]]),
])
def test_model_fit_rejects_invalid_or_ambiguous_geometry(bounds, anchors):
    with pytest.raises(ValueError):
        library_models.fit_transform(bounds, anchors, [[0,0,0], [1,0,0]])


@pytest.mark.asyncio
async def test_fit_plan_reads_saved_pad_locations_and_returns_guarded_update_plan(tmp_path):
    from copy import deepcopy
    import base64
    import hashlib
    from types import SimpleNamespace
    from test_library_file_plan import bundle
    from exiaor_eda_mcp.model_fit import plan
    from exiaor_eda_mcp.store import Store
    archive=tmp_path/'battery.elibz';bundle(archive)
    step=tmp_path/'battery.step';step.write_bytes(b'ISO-10303-21;\n'+b' '*100)
    class Host:
        def __init__(self):
            self.store=Store(tmp_path)
            self.service=SimpleNamespace(extensions={'session':{'version':'0.1.77'}})
            self.meta={'uuid':'device','libraryUuid':'old-library','name':'Battery',
                       'association':{'symbolUuid':'symbol','footprintUuid':'foot'},'property':{'otherProperty':{}}}
        async def library_api(self,p,mode,**args):
            if mode=='libraries':return {'personal_library':'old-library'}
            if mode=='export':return {'kind':'file','base64':base64.b64encode(archive.read_bytes()).decode()}
            if mode=='get':
                if args['kind']=='model3d':return {'uuid':'model','libraryUuid':'old-library','name':'Battery_Model'}
                return deepcopy(self.meta)
            raise AssertionError('Fit planning attempted a write: '+mode)
    h=Host()
    p={'session':'session','library_uuid':'old-library','uuid':'device','source':'Hand checked source dimensional evidence',
       'model_ref':{'uuid':'model','libraryUuid':'old-library'},'path':str(step),'sha256':hashlib.sha256(step.read_bytes()).hexdigest(),
       'model_bounds_mm':{'min':[-1,-18.872,-8.4],'max':[18.2,18.872,0]},
       'anchors':[{'pad_number':'1','model_mm':[0,17.272,0]},{'pad_number':'2','model_mm':[0,-17.272,0]}]}
    result=await plan(h,p)
    assert result['state']=='planned' and result['next_tool']=='library_device_update_apply'
    assert result['fit']['max_anchor_error_mm']<1e-9
    assert library_models.saved(h,result['plan_id'])['values']['transform']==result['fit']['transform']
    assert h.store.get(result['fit_artifact_id'])['target_anchors_mm']==[[0,17.272,0],[0,-17.272,0]]
    with pytest.raises(ValueError,match='absent saved pad'):
        await plan(h,{**p,'anchors':[{'pad_number':'3','model_mm':[0,17.272,0]},{'pad_number':'2','model_mm':[0,-17.272,0]}]})
