"""Offline official CLI fixtures: real PNG validation and isolated SVG renderer."""
import base64
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from exiaor_eda_mcp import __version__, cli_host, document_persistence, native_svg_capture as svg
from exiaor_eda_mcp.document_source import parse_source, content_fingerprint
from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.workflows import Workflows
from exiaor_eda_mcp.schematic_auto_workflows import _view_contract_errors


REGION = dict(left=115, right=1070, top=740, bottom=430)
TARGET = dict(session='offline', document_id='page', project_id='project')
IMAGE = 'dmt_EditorControl.getCurrentRenderedAreaImage'
ZOOM = 'dmt_EditorControl.zoomToRegion'
EXPORT = 'sch_ManufactureData.getExportDocumentFile'
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -800 1200 800"><rect x="330" y="-620" width="90" height="48" fill="#008000"/></svg>'


def blob(raw, extension):
    return dict(kind='file', name='capture.'+extension, size=len(raw), mime='image/'+extension,
                base64=base64.b64encode(raw).decode('ascii'))


def png(alpha=0):
    data = BytesIO()
    Image.new('RGBA', (48,32), (0,0,0,alpha)).save(data, format='PNG')
    return blob(data.getvalue(), 'png')


class Offline(Workflows):
    def __init__(self, path):
        self.store = Store(path)
        self.peer = dict(transport='official-cli', instance_id=sha256(b'offline/4').hexdigest(),
                         render_id=4, eda_version='4.1.128', version=__version__)
        self.service = SimpleNamespace(extensions={'offline':self.peer},
            settings=SimpleNamespace(directory=path), activate_target=self.activate,
            cli_host=SimpleNamespace(adapter_sha256=sha256(b'fake adapter').hexdigest()))
        self.calls = []
        self.images = [png()]*3
        self.editor = '4.1.128'
        self.fault = ''
        rows = [('DOCHEAD', None, dict(uuid='page',docType='SCH_PAGE')),
                ('COMPONENT','c',dict(partId='X',x=400,y=-540)),
                ('WIRE','w',{}),('LINE','l',dict(lineGroup='w',startX=220,startY=-540,endX=360,endY=-540)),
                ('ATTR','a',dict(parentId='c',key='Name',value='J2',valueVisible=True,rotation=90))]
        src = '|\n'.join(json.dumps(dict(type=kind,id=k))+'||'+json.dumps(v) for kind,k,v in rows)
        self.page = parse_source(src, dict(type=1, id='page', project_id='project', tab_id='page@project'), 'sch')
        self.page['fingerprint'] = content_fingerprint(self.page)

    async def activate(self, sid, project, document):
        assert (sid, project, document) == ('offline','project','page')
        self.calls.append('target')

    async def check_target(self, p):
        assert p['document_id']=='page'
        return dict(uuid='page',parentProjectUuid='project',documentType=1,tabId='page@project')

    async def capture(self, p):
        return deepcopy(self.page)

    async def api(self, p, path, args=None):
        self.calls.append(path)
        if path == 'sys_Environment.getEditorCurrentVersion':
            if self.fault == 'switch':
                self.peer['render_id'] = 8
            return self.editor
        if path == 'dmt_Schematic.getCurrentSchematicInfo':
            return dict(uuid='sch', parentProjectUuid='project',page=[dict(uuid='page')])
        if path == 'sch_PrimitiveComponent.getAll':
            return [dict(PrimitiveId='c', ComponentType='part', Designator='J2')]
        if path == IMAGE:
            assert args == ['page@project']
            if self.fault == 'drift':
                self.page['fingerprint'] = 'moved'
            return self.images.pop(0)
        if path == ZOOM:
            return self.fault != 'zoom'
        if path == EXPORT:
            assert args[1] == 'SVG' and args[3] == 'Current Schematic Page'
            if self.fault == 'lost':
                raise ConnectionError('response lost')
            if self.fault == 'stale':
                self.page['source'] = self.page['source'].replace('J2','J3')
            return blob(SVG,'svg')
        raise AssertionError(path)

    async def api_reads(self, p, calls):
        out=[]
        for path,args in calls:
            self.calls.append(path)
            if path == 'sch_Primitive.getPrimitivesBBox':
                out.append(dict(minX=370,minY=518,maxX=430,maxY=562) if args[0]==['c']
                           else dict(minX=425,minY=564,maxX=435,maxY=584))
            elif path == 'sch_PrimitiveComponent.getAllPinsByPrimitiveId':
                out.append([dict(PrimitiveId='p1',X=360,Y=540,Rotation=0,PinLength=10)])
            else:
                raise AssertionError(path)
        return out


@pytest.fixture
def w(tmp_path,monkeypatch):
    async def tabs(w,p):
        return dict(tabs=[dict(tabId='page@project',data={'doctype':1,'pid':'project',
                    'data-model-sheet-uuid':'page','data-schematic-uuid':'sch'})])
    monkeypatch.setattr(cli_host,'adapter_source',lambda:'fake adapter')
    monkeypatch.setattr(document_persistence,'native_editor_tabs',tabs)
    host=Offline(tmp_path)
    yield host
    host.store.db.close()


@pytest.mark.parametrize('mode,region', [('auto',None),('auto',REGION),('geometry',None),('geometry',REGION)])
async def test_preview_never_invokes_save_or_export(w,monkeypatch,mode,region):
    async def no_wait(_): pass
    monkeypatch.setattr('asyncio.sleep',no_wait)
    value=await w.dispatch('visual.image',dict(TARGET,region=region,capture_mode=mode))
    assert value['state']=='needs_review' and value['capture_method']=='measured_geometry'
    assert value['viewport_verified'] is False and value['drawn']==dict(wire=1,pin=1,part=1,label=1)
    if region:
        assert value['drawing_projection']['region']==region
    raw=base64.b64decode(value['base64'])
    assert sha256(raw).hexdigest()==value['sha256']
    im=Image.open(BytesIO(raw))
    assert im.size==(1600,1080) and im.crop((0,0,1600,1040)).getextrema()[0][0]<120
    assert w.calls.count(IMAGE)==(3 if mode=='auto' else 0)
    assert w.calls.count(ZOOM)==int(mode=='auto' and region is not None)
    assert EXPORT not in w.calls and 'target' not in w.calls
    assert len(value['invalid_image_attempts'])==w.calls.count(IMAGE)
    for record in value['invalid_image_attempts']:
        stored=w.store.get(record['artifact_id'],kind='schematic-image-invalid')
        assert stored['base64']==png()['base64'] and stored['sha256']==record['sha256']


@pytest.mark.parametrize('fault',['repaint','strict','pcb','internal','drift','zoom','corrupt','empty'])
async def test_native_only_and_inconsistent_frames_do_not_get_previews(w,monkeypatch,fault):
    async def no_wait(_): pass
    monkeypatch.setattr('asyncio.sleep',no_wait)
    w.fault=fault
    p=dict(TARGET,region=REGION)
    if fault=='repaint':
        w.images[-1]=png(255)
        r=await w.dispatch('visual.image',p)
        assert r['capture_method']=='viewport' and r['render_attempts']==3 and w.calls.count(ZOOM)==1
        return
    if fault=='strict':p['capture_mode']='viewport'
    if fault=='corrupt':w.images[0]=blob(b'invalid','png')
    if fault=='empty':p.update(capture_mode='geometry',region=dict(left=0,right=5,top=20,bottom=3))
    if fault=='pcb':p.update(kind='pcb',region=None)
    with pytest.raises(ValueError):
        if fault=='internal': await w.visual_image(p)
        else: await w.dispatch('visual.image',p)
    assert EXPORT not in w.calls and w.calls.count(ZOOM)<=1
    if fault in ('corrupt','drift'):assert w.calls.count(IMAGE)==1


@pytest.mark.parametrize('fault',['ok','adapter','runtime','instance','editor','switch','missing','shell'])
async def test_actual_host_is_transport_specific(w,fault):
    if fault=='adapter':w.service.cli_host.adapter_sha256='0'*64
    if fault=='runtime':w.peer['version']='other'
    if fault=='instance':w.peer['instance_id']='0'*64
    if fault=='editor':w.editor='4.1.121'
    if fault=='missing':del w.peer['eda_version']
    if fault=='shell':w.peer.update(transport='extension',runtime_hash='hash',shell_version='1')
    w.fault=fault
    if fault in ('ok','shell'):
        host=await svg._host(w,TARGET)
        assert svg.valid_host(host)
        assert ('shell' in host)==(fault=='shell')
        assert ('cli_host_sha256' in host)==(fault=='ok')
        assert not any('identity' in e and 'host' in e for e in _view_contract_errors(dict(host=host)))
        if fault=='ok':assert not svg.valid_host(dict(host,cli_host_sha256=''))
    else:
        with pytest.raises(ValueError):await svg._host(w,TARGET)
    assert EXPORT not in w.calls


@pytest.mark.parametrize('fault',['ok','lost','stale','identity','fingerprint'])
async def test_one_export_and_isolated_render(w,fault):
    w.fault=fault
    args=dict(TARGET,schematic_id='sch',region=REGION,pixel_width=960,pixel_height=320,
              expected_fingerprint=w.page['fingerprint'])
    if fault=='identity':w.service.cli_host.adapter_sha256=None
    if fault=='fingerprint':args['expected_fingerprint']='old'
    if fault in ('identity','fingerprint'):
        with pytest.raises(ValueError):await svg.capture_export_view(w,args)
        assert EXPORT not in w.calls
        return
    r=await svg.capture_export_view(w,args)
    assert w.calls.count(EXPORT)==1 and r['viewport_verified'] is False and r['backup_ids']['page']
    if fault=='ok':
        assert r['state']=='captured',r.get('error')
        assert r['current_state_verified'] and r['capture_method']=='native_svg_projection'
        with Image.open(r['image']['path']) as im:
            assert im.size==(960,320) and im.getextrema()[0][0]==0
    else:
        assert r['state']==('capture_uncertain' if fault=='lost' else 'capture_failed')
        assert r['requires_attention'] and not r['current_state_verified']
