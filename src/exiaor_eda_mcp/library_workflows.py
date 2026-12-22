"""Create isolated native library assets, journal every mutation, then verify reopening."""
import base64
from copy import deepcopy
from .library_identity import matches_schema, PLAN_SCHEMA, plan_owner
from .library_classification import classification_matches
import hashlib
import math
import os

from .library_spec import validate_spec, preview_svg, commands, MIL, footprint_lines, pad_layer
from .store import fingerprint, now
from .updates import version
from .jobs import JobCancelled

_preview_app = None


def utf16_length(value):
    """Count JavaScript string units without silently accepting lone surrogates."""
    if not isinstance(value,str):raise ValueError('Native library text must be a string')
    try:return len(value.encode('utf-16-le'))//2
    except UnicodeError as error:raise ValueError('Native library text contains an unpaired Unicode surrogate') from error


def bounded_native_text(value,limit=255,suffix='...'):
    if utf16_length(value)<=limit:return value
    remaining=limit-utf16_length(suffix)
    if remaining<0:raise ValueError('Native metadata suffix exceeds its field limit')
    result=[]
    for char in value:
        size=2 if ord(char)>0xffff else 1
        if size>remaining:break
        result.append(char);remaining-=size
    return ''.join(result)+suffix


def native_library_metadata(plan_id,spec,plan=None):
    """Fit native 255-unit fields while preserving complete provenance in the plan.

    V3's device validator counts JavaScript string length.  Our full local spec
    deliberately allows longer descriptions, so compact only the native copy.
    """
    source=spec['source'];description=spec['description']
    utf16_length(source);utf16_length(description)
    digest=hashlib.sha256(source.encode('utf-8')).hexdigest()
    owner=plan_owner(plan or {})
    marker=f'{owner} plan {plan_id}; source: '
    original=description+'\n'+marker+source
    compact=utf16_length(original)>255
    if compact:
        suffix=f'; source_sha256={digest}; full text in plan'
        budget=255-utf16_length(marker+suffix)
        if budget<3:raise ValueError('Creation plan marker exceeds the native metadata limit')
        native_description=marker+bounded_native_text(source,budget)+suffix
        # Source and its full hash have priority; use remaining space for a
        # readable description prefix only when those fields fit completely.
        remaining=255-utf16_length(native_description)-1
        if remaining>=4:native_description=bounded_native_text(description,remaining)+'\n'+native_description
    else:native_description=original
    native_source=bounded_native_text(source,suffix=f'... [full source in plan {plan_id}]')
    properties={f'{owner} Origin':'custom-library',f'{owner} Plan':plan_id,f'{owner} Source':native_source,
                f'{owner} Source SHA256':digest}
    if utf16_length(native_description)>255 or any(utf16_length(v)>255 for v in properties.values()):
        raise ValueError('Native library metadata exceeds its 255-unit limit')
    return {'description':native_description,'other_property':properties,'source_text_sha256':digest,
            'field_limit_utf16':255,'description_compacted':compact,'source_property_compacted':native_source!=source,
            'full_text_plan_id':plan_id}


def comparable_items(kind, items):
    if not isinstance(items, list):
        raise ValueError('Host returned no library geometry')
    rows=[]
    for item in items:
        if not isinstance(item,dict):raise ValueError('Invalid native geometry object')
        if kind=='symbol':
            rows.append({k:item.get(v) for k,v in {'number':'PinNumber','name':'PinName','x':'X','y':'Y','rotation':'Rotation','length':'PinLength'}.items()}
                        | {'type':item.get('pinType',item.get('PinType'))})
        else:
            rows.append({k:item.get(v) for k,v in {'id':'PrimitiveId','number':'PadNumber','x':'X','y':'Y','rotation':'Rotation','pad':'Pad','hole':'Hole','plated':'Metallization','layer':'Layer','mask_expansion':'SolderMaskAndPasteMaskExpansion','special_pad':'SpecialPad'}.items()})
    return rows


def close(a,b,tolerance=.01):
    return isinstance(a,(int,float)) and not isinstance(a,bool) and math.isfinite(a) and abs(a-b)<=tolerance


def match_physical_pads(planned, actual, tolerance):
    """Match every contact once; never collapse repeated electrical numbers."""
    remaining=list(actual)
    if len(remaining)!=len(planned):raise ValueError('Physical pad count differs')
    pairs=[]
    for pad in planned:
        hits=[r for r in remaining if r.get('number')==pad['number'] and r.get('layer')==pad_layer(pad)
              and close(r.get('x'),pad['x']*MIL,tolerance) and close(r.get('y'),pad['y']*MIL,tolerance)]
        if len(hits)!=1:raise ValueError(f'Physical pad {pad["number"]} identity/position/layer differs or is ambiguous')
        row=hits[0];remaining.remove(row);pairs.append((pad,row))
    return pairs


def verify_pad_manufacturing(pad, actual, *, tolerance, prefix, exported=True):
    """Check exact manufacturing values in the selected native representation."""
    shape=actual.get('pad') or []
    if pad['shape']=='rect':
        from .library_pad_geometry import native_corner_radius, corner_percent, PERCENT_TOLERANCE
        radius=native_corner_radius(shape)
        if not close(radius,pad.get('corner_radius',0)*MIL,tolerance):
            raise ValueError(f'{prefix} pad corner radius differs')
        if not close(shape[3] if len(shape)==4 else 0,corner_percent(pad),PERCENT_TOLERANCE):
            raise ValueError(f'{prefix} pad corner radius percentage differs')
    if actual.get('special_pad') not in (None,[]):
        raise ValueError(f'{prefix} pad has unexpected special manufacturing/copper shapes')
    masks=actual.get('mask_expansion')
    fields=('topSolderMask','bottomSolderMask','topPasteMask','bottomPasteMask')
    if not isinstance(masks,dict) or set(masks)!=set(fields):
        raise ValueError(f'{prefix} pad mask expansion was not inspected')
    from .library_apertures import export_expansions, native_expansions
    expected=export_expansions(pad) if exported else native_expansions(pad)
    for key in fields:
        value=masks[key]
        if (key in expected and not close(value,expected[key]*MIL,tolerance)
                or key not in expected and value is not None):
            raise ValueError(f'{prefix} pad mask expansion differs: {key}')


def verify_editor_pad_manufacturing(pad, actual, raw):
    shape=raw.get('defaultPad') or {}
    fields={'topSolderMask':'topSolderExpansion','bottomSolderMask':'bottomSolderExpansion',
            'topPasteMask':'topPasteExpansion','bottomPasteMask':'bottomPasteExpansion'}
    precise={'pad':[shape.get('padType'),shape.get('width'),shape.get('height'),shape.get('radius',0)],
             'special_pad':raw.get('specialPad'),
             'mask_expansion':{key:raw.get(source_key) for key,source_key in fields.items()}}
    verify_pad_manufacturing(pad,precise,tolerance=.0002,prefix='Precise source',exported=False)
    getter_shape=actual.get('pad') or []
    if pad['shape']=='rect':
        from .library_pad_geometry import native_corner_radius, corner_percent, PERCENT_TOLERANCE
        native_corner_radius(getter_shape)
        # WK/JK return ratio*100 unchanged; the 0.1-mil dimension rounding does
        # not apply to this percentage. Precise source proves physical radius.
        if len(getter_shape)!=4 or not close(getter_shape[3],corner_percent(pad),PERCENT_TOLERANCE):
            raise ValueError('Native pad corner radius differs')
    if actual.get('special_pad') not in (None,[]):
        raise ValueError('Native pad has unexpected special manufacturing/copper shapes')
    # The current getter resolves inherited rules (for example 2 mil solder
    # and 0 paste); source/export preserve null. Never bake those rule values
    # into the spec or mistake an explicit zero for rule inheritance.
    masks=actual.get('mask_expansion')
    from .library_apertures import native_expansions
    expected=native_expansions(pad)
    if masks is None:
        if expected:raise ValueError('Native pad mask expansion was not inspected')
        return
    if (not isinstance(masks,dict) or set(masks)-set(fields)
            or any(not close(value,value) for value in masks.values())):
        raise ValueError('Native pad mask expansion is invalid')
    if any(not close(masks.get(key),value*MIL,.051) for key,value in expected.items()):
        raise ValueError('Native pad mask expansion differs')


def device_association_refs(metadata,library):
    """Decode both public native association shapes, rejecting contradictions."""
    from .library_cleanup import _association
    result={}
    for kind in ('symbol','footprint'):
        value=_association(metadata,kind,library)
        if value is not None:result[kind]={'libraryUuid':value[0],'uuid':value[1]}
    return result


def verify_geometry(kind, spec, response, *, pins_only=False, pads_only=False):
    rows=comparable_items(kind,response.get('items'))
    graphics=response.get('graphics')
    if not isinstance(graphics,list):raise ValueError('Native library graphics were not inspected')
    if kind=='symbol':
        pins=spec['pins']
        if len(rows)!=len(pins):raise ValueError('Native symbol pin count differs')
        by_number={r['number']:r for r in rows}
        if len(by_number)!=len(rows):raise ValueError('Native symbol pin numbers repeat')
        for p in pins:
            r=by_number.get(p['number'])
            if not r or any(r[k]!=p[k] for k in ['name','type']) or any(not close(r[k],p[k]) for k in ['x','y','length']) or not close((r['rotation'] or 0)%360,(p['rotation']+180)%360):
                raise ValueError(f'Native pin {p["number"]} differs from the plan')
        if not pins_only:
            if len(graphics)!=1:raise ValueError('Symbol body rectangle is missing or duplicated')
            body=graphics[0]
            expected={'TopLeftX':-spec['width']/2,'Width':spec['width'],'Height':spec['height'],'Rotation':0}
            if any(not close(body.get(k),v) for k,v in expected.items()):raise ValueError('Symbol body dimensions differ')
            if 'fill_color' in spec and (str(body.get('FillColor', '')).lower() != spec['fill_color']
                                         or body.get('FillStyle') not in (None, 'Solid')):
                raise ValueError('Symbol body fill differs from the plan')
            # V3 Rectangle.getAll exposes source Y, unlike its create arguments and
            # pin getters. Verify actual persisted-axis bounds and part association.
            from .document_source import parse_source
            native=parse_source(response.get('source',''),{},'sch')
            parts={r['id'] for r in native.get('part',[])}
            rects=[r for r in native.get('rect',[]) if r.get('id')==body.get('PrimitiveId')]
            if len(parts)!=1 or len(rects)!=1:raise ValueError('Symbol body has no unambiguous native identity')
            props=rects[0]['properties']
            bounds={'dotX1':-spec['width']/2,'dotX2':spec['width']/2,'dotY1':-spec['height']/2,'dotY2':spec['height']/2}
            if props.get('partId') not in parts or any(not close(props.get(k),v) for k,v in bounds.items()):
                raise ValueError('Symbol body source bounds or part association differs')
            # Current 4.1.99 omits the mode from Rectangle.getAll even when its
            # complete native source contains SOLID. The source is mandatory;
            # a null getter must never be accepted without this independent check.
            if 'fill_color' in spec and (str(props.get('fillColor', '')).lower() != spec['fill_color']
                                         or props.get('fillStyle') != 'SOLID'):
                raise ValueError('Symbol body source fill differs from the plan')
    else:
        from .document_source import parse_source
        native=parse_source(response.get('source',''),{},'pcb')
        sources={r['id']:r['properties'] for r in native.get('pad',[])}
        if len(rows)!=len(spec['pads'])+len(spec['holes']):raise ValueError('Native footprint pad/hole count differs')
        electrical=[r for r in rows if r['number'] not in ('',None)]
        if {r['number'] for r in electrical}!={p['number'] for p in spec['pads']}:raise ValueError('Native footprint numbering differs')
        for p,r in match_physical_pads(spec['pads'],electrical,.051):
            pad=r.get('pad') or []
            expected=p['shape'].upper()
            # V3's pad-shape getter rounds to 0.1 mil; source retains four decimals.
            # Current V4 ELLIPSE/OVAL getter reports width in mm, height in mil.
            # Validate both dimensions from precise native source and export below.
            if len(pad)<3 or pad[0]!=expected or not close(pad[1],p['width']*(1 if expected in {'ELLIPSE','OVAL'} else MIL),.051) or not close(pad[2],p['height']*MIL,.051):
                raise ValueError(f'Pad {p["number"]} shape differs')
            raw=sources.get(r['id'],{});shape=raw.get('defaultPad') or {}
            if raw.get('num')!=p['number'] or shape.get('padType')!=expected or not close(shape.get('width'),p['width']*MIL,.0002) or not close(shape.get('height'),p['height']*MIL,.0002):
                raise ValueError('Precise source pad dimensions/identity differ')
            verify_editor_pad_manufacturing(p,r,raw)
            if not close(r['x'],p['x']*MIL,.051) or not close(r['y'],p['y']*MIL,.051) or not close((r['rotation'] or 0)%360,p['rotation']):
                raise ValueError(f'Pad {p["number"]} position differs')
            if not close(raw.get('centerX'),p['x']*MIL,.0002) or not close(raw.get('centerY'),p['y']*MIL,.0002) or not close((raw.get('padAngle') or 0)%360,p['rotation']):
                raise ValueError('Precise source pad position differs')
            if r['layer']!=pad_layer(p):raise ValueError('Pad layer differs')
            hole=r.get('hole')
            if p['kind']=='tht':
                if not r['plated'] or not isinstance(hole,list):raise ValueError('Finished hole/metallization differs')
                slot=p.get('slot')
                if slot:
                    if len(hole)!=3 or hole[0]!='SLOT' or not close(hole[1],slot['width']*MIL) or not close(hole[2],slot['length']*MIL):raise ValueError('Finished slot differs')
                    native_hole=raw.get('hole') or {}
                    if native_hole.get('holeType')!='SLOT' or not close(native_hole.get('width'),slot['length']*MIL,.0002) or not close(native_hole.get('height'),slot['width']*MIL,.0002) or not close(raw.get('relativeAngle'),slot['rotation']):raise ValueError('Precise source slot dimensions/rotation differ')
                elif hole[0]!='ROUND' or not close(hole[1],p['drill']*MIL):raise ValueError('Finished hole/metallization differs')
            elif hole:raise ValueError('SMD pad unexpectedly has a hole')
        holes=[r for r in rows if r['number'] in ('',None)]
        for h in spec['holes']:
            found=[r for r in holes if close(r['x'],h['x']*MIL) and close(r['y'],h['y']*MIL)]
            if len(found)!=1 or found[0]['plated'] or not isinstance(found[0]['hole'],list) or found[0]['hole'][0]!='ROUND' or not close(found[0]['hole'][1],h['diameter']*MIL):
                raise ValueError('NPTH mechanical hole differs')
            r=found[0];pad=r.get('pad') or []
            if r['layer']!=12 or len(pad)!=3 or pad[0]!='ELLIPSE' or not close(pad[1],h['diameter']*MIL,.051) or not close(pad[2],h['diameter']*MIL,.051) or not close((r['rotation'] or 0)%360,0):
                raise ValueError('NPTH layer/outer geometry differs')
            raw=sources.get(r['id'],{});shape=raw.get('defaultPad') or {}
            if raw.get('plated') is not False or raw.get('layerId')!=12 or shape.get('padType')!='ELLIPSE' or not close(shape.get('width'),h['diameter']*MIL,.0002) or not close(shape.get('height'),h['diameter']*MIL,.0002):
                raise ValueError('NPTH precise source geometry differs')
        from .library_outlines import editor_graphics
        graphics=editor_graphics(response)
        lines=footprint_lines(spec)
        if pads_only:
            return {'verified':False,'count':len(rows),'graphics':len(graphics),'scope':'Exact pads only; contours not accepted'}
        from .library_regions import editor_regions, verify_regions
        verify_regions(spec,editor_regions(response['source']))
        if len(graphics)!=len(lines):raise ValueError('Footprint line count differs')
        remaining=list(graphics)
        for line in lines:
            expected=[v*MIL for v in line['points']]
            hit=next((r for r in remaining if r.get('Layer')==line['layer'] and close(r.get('LineWidth'),line['width']*MIL)
                      and (all(close(r.get(k),v) for k,v in zip(['StartX','StartY','EndX','EndY'],expected))
                           or all(close(r.get(k),v) for k,v in zip(['EndX','EndY','StartX','StartY'],expected)))),None)
            if hit is None:raise ValueError('Footprint line geometry differs')
            remaining.remove(hit)
    if not isinstance(response.get('source'),str) or not response['source']:
        raise ValueError('Library editor returned no source')
    return {'geometry_hash':fingerprint({'items':rows,'graphics':[{k:v for k,v in g.items() if k!='$handle'} for g in graphics]}),'count':len(rows),'graphics':len(graphics),'verified':not pins_only}


class LibraryWorkflows:
    def library_device_footprint_saved_plan(self, key):
        from .library_device_footprint import saved
        return saved(self, key)

    def library_device_update_saved_plan(self, key):
        from .library_models import saved
        return saved(self, key)

    def library_merge_saved_plan(self,key):
        from .library_merge import saved
        return saved(self,key)

    async def library_merge_plan(self,p):
        from .library_merge import plan
        return await plan(self,p)

    async def library_merge_repair_name(self,p):
        from .library_merge import repair_name
        return await repair_name(self,p)

    async def library_merge_apply(self,p):
        from .library_merge import apply
        return await apply(self,p)

    async def library_api(self,p,mode,**values):
        peer=self.service.extensions.get(p['session'],{})
        if version(peer.get('version','0.0.0'))<(0,1,28):
            raise ValueError('Library workflows require EDA runtime 0.1.28 or newer')
        timeout=values.pop('_timeout',60)
        if p.get('_job_id'):self.service.jobs.checkpoint(p['_job_id'],stage=mode,asset=values.get('kind'))
        async def raw(operation,**args):
            return await self.service.call(p['session'],'library.operation',{'mode':operation,**args},timeout=timeout)
        from .library_native import MODES,operate
        if mode in MODES:
            result=await operate(self,p,mode,values,raw)
        else:
            result=await raw(mode,**values)
        peer['force_activation']=True
        return result

    async def library_libraries(self,p):
        # These public reads already work on older runtimes as well.
        personal=await self.api(p,'lib_LibrariesList.getPersonalLibraryUuid')
        libraries=await self.api(p,'lib_LibrariesList.getAllLibrariesList')
        return {'personal_library':personal,'libraries':libraries,
                'last_library':self.store.library_preference('last_library'),
                'write_access':'Native create will check account permission; listing is not a write test'}

    def library_plan(self,p):
        from .symbol_design import review_symbol
        from .library_regions import host_blockers
        spec=validate_spec(p.get('spec'))
        from .library_pad_geometry import PAD_SHAPE_CONTRACT
        blockers=host_blockers(spec)
        library=p.get('library_uuid') or self.store.library_preference('last_library')
        if not isinstance(library,str) or not library:raise ValueError('Select a target library UUID using library_libraries')
        plan={'schema':PLAN_SCHEMA,'library_uuid':library,'spec':spec,'input_spec':deepcopy(p['spec']),
              'pad_shape_contract':PAD_SHAPE_CONTRACT,
              'spec_hash':fingerprint(spec),'created_at':now(),'state':'planned',
              'symbol_design_review':review_symbol(spec),
              'limitations':['Native save/reopen not yet performed','Fabrication clearances are selected plan rules, not a factory certification']}
        if spec.get('copy_from'):
            plan['limitations'] = ['Metadata-only copy preview; source geometry is independently exported before copying',
                                   'Copying does not certify manufacturing or placement compatibility']
        key=self.store.save('library-plan',plan)
        root=self.service.settings.directory/'visual';root.mkdir(exist_ok=True)
        preview=root/f'library-{key}.svg';preview.write_text(preview_svg(spec),encoding='utf-8')
        return {'plan_id':key,'state':'blocked' if blockers else 'planned','blockers':blockers,'library_uuid':library,'kind':spec['kind'],'name':spec['name'],'spec_hash':plan['spec_hash'],
                'preview_path':str(preview),'pins':len(spec.get('symbol',{}).get('pins',[])),
                'pads':len(spec.get('footprint',{}).get('pads',[])),'limitations':plan['limitations'],
                'symbol_design_review':plan['symbol_design_review'],
                **({'copy_from':spec['copy_from'],'pins':None,'pads':None} if spec.get('copy_from') else {})}

    def library_saved_plan(self,key):
        plan=self.store.get(key)
        if not matches_schema(plan.get('schema'), PLAN_SCHEMA) or fingerprint(plan.get('spec'))!=plan.get('spec_hash'):
            raise ValueError('Invalid library plan artifact')
        from .library_regions import accepted_host_plan
        return accepted_host_plan(plan,self.store.library_run(key))

    def library_preview(self,p):
        global _preview_app
        plan=self.library_saved_plan(p['plan_id'])
        from pathlib import Path
        from xml.etree import ElementTree
        from PySide6.QtCore import QByteArray
        from PySide6.QtGui import QFontDatabase,QGuiApplication,QImage,QPainter
        from PySide6.QtSvg import QSvgRenderer
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        _preview_app=QGuiApplication.instance() or QGuiApplication([])
        family=getattr(_preview_app,'_exiaor_eda_mcp_library_preview_family',None)
        if family is None:
            # Qt's offscreen platform on Windows starts with no system fonts.
            # Register a CJK font explicitly; it also covers Latin and numbers.
            fonts=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'Fonts'
            candidates=[fonts/name for name in ('msyh.ttc','msyh.ttf','simhei.ttf','simsun.ttc','arial.ttf')]
            if os.name=='nt':
                for path in candidates:
                    if not path.is_file():continue
                    identity=QFontDatabase.addApplicationFont(str(path))
                    families=QFontDatabase.applicationFontFamilies(identity) if identity>=0 else []
                    if families:
                        family=families[0]
                        break
            if family is None:
                available=QFontDatabase.families()
                family=next((name for name in ('Microsoft YaHei','Noto Sans CJK SC','WenQuanYi Zen Hei','DejaVu Sans','Arial') if name in available),None)
                if family is None and available:family=available[0]
            if family is None:raise ValueError('No font is available to render readable library labels')
            _preview_app._exiaor_eda_mcp_library_preview_family=family
        document=ElementTree.fromstring(preview_svg(plan['spec']))
        for label in document.iter('{http://www.w3.org/2000/svg}text'):
            label.set('font-family',family)
            size=float(label.get('font-size','12'))
            if 0<size<1:
                # QSvg truncates subpixel font sizes before the enclosing
                # footprint scale. Keep the physical size with a local scale.
                scale=size/10
                label.set('font-size','10')
                label.set('transform',label.get('transform','')+f' scale({scale})')
                for coordinate in ('x','y'):
                    if coordinate in label.attrib:
                        label.set(coordinate,str(float(label.get(coordinate))/scale))
        renderer=QSvgRenderer(QByteArray(ElementTree.tostring(document,encoding='utf-8')))
        if not renderer.isValid():raise ValueError('Plan preview did not render')
        canvas=QImage(1100,560,QImage.Format.Format_ARGB32);canvas.fill(0xffffffff)
        painter=QPainter(canvas);renderer.render(painter);painter.end()
        target=self.service.settings.directory/'visual'/f'library-{p["plan_id"]}.png';target.parent.mkdir(exist_ok=True)
        if not canvas.save(str(target),'PNG'):raise ValueError('Could not save plan preview')
        return {'plan_id':p['plan_id'],'state':'planned','path':str(target),'mime':'image/png','base64':base64.b64encode(target.read_bytes()).decode()}

    async def library_inspect(self,p):
        result={'kind':p['kind'],'uuid':p['uuid'],'libraryUuid':p['library_uuid']}
        args={'kind':p['kind'],'uuid':p['uuid'],'libraryUuid':p['library_uuid']}
        result['metadata']=await self.library_api(p,'get',**args)
        exported=await self.library_api(p,'export',**args)
        if not isinstance(exported,dict) or exported.get('kind')!='file':raise ValueError('Native library export is unavailable')
        result['export_artifact_id']=self.store.save('library-export',exported)
        if p.get('editor') and p['kind']!='device':
            current=await self.library_api(p,'current')
            try:
                await self.library_api(p,'open',**args)
                editor=await self.library_api(p,'inspect',**args)
                result['editor_artifact_id']=self.store.save('library-editor-inspection',editor)
            finally:
                if current and current.get('tabId'):await self.library_api(p,'restore',tab_id=current['tabId'])
        if p['kind']!='device':
            try:
                picture=await self.library_api(p,'render',**args)
                if isinstance(picture,dict) and picture.get('kind') in {'file','blob'}:
                    result['image_artifact_id']=self.store.save('library-image',picture)
            except (TimeoutError,ValueError,RuntimeError) as error:result['image_warning']=str(error)
        result['state']='inspected'
        result['artifact_id']=self.store.save('library-inspection',result)
        return result

    async def library_remove_test_assets(self,p):
        """Remove only this test plan's journaled assets, including recorded copies."""
        from .library_cleanup import remove_test_assets
        from .library_project_cleanup import ProjectCleanupAdapter
        key=p['plan_id']
        self.library_saved_plan(key)
        receipt=self.store.library_run(key)
        if not isinstance(receipt,dict):raise ValueError('Cleanup requires a persisted creation receipt')
        peer=self.service.extensions.get(p['session'],{})
        if version(peer.get('version','0.0.0'))<(0,1,28):
            raise ValueError('Library cleanup requires EDA runtime 0.1.28 or newer')
        copies=receipt.get('project_copies',[])
        if not isinstance(copies,list) or len(copies)>10 or any(not isinstance(v,dict) for v in copies):
            raise ValueError('Invalid bounded project-copy receipt')
        project_ids=[v.get('libraryUuid') for v in copies]
        adapter=ProjectCleanupAdapter(self,project_ids)
        for project in sorted(set(project_ids)):
            if any(session!=p['session'] and (value.get('document') or {}).get('project_id')==project
                   for session,value in self.service.extensions.items()):
                raise ValueError('Another EDA session has this test project active; cleanup cannot safely span hosts')
            # The existing coordinator holds this host and the primary library.
            # Project copies also require explicit local test authorization.
            await self._lab_info({**p,'project_id':project})
            self.service.assert_no_host_block(p['session'],project,None,'library.remove_test_assets')
        result=None
        try:
            result=await remove_test_assets(adapter,p)
        finally:
            if adapter.export_artifacts:
                latest=self.store.library_run(key)
                cleanup=latest.setdefault('cleanup',{})
                evidence=cleanup.setdefault('project_export_artifact_ids',[])
                evidence.extend(v for v in adapter.export_artifacts if v not in evidence)
                self.store.library_run(key,latest)
                if result is not None:result=latest
        return result

    async def library_apply(self,p):
        from .library_pad_geometry import require_current_pad_contract
        require_current_pad_contract(self.library_saved_plan(p['plan_id']))
        if p.get('accept_native_via_limit') is not None and not isinstance(p['accept_native_via_limit'],bool):
            raise ValueError('accept_native_via_limit must be boolean')
        if p.get('accept_native_via_limit'):
            key=p['plan_id']; original=self.store.get(key)
            if not matches_schema(original.get('schema'), PLAN_SCHEMA) or fingerprint(original.get('spec'))!=original.get('spec_hash'):
                raise ValueError('Invalid library plan artifact')
            previous=self.store.library_run(key)
            if not (previous or {}).get('native_limitations') and ('device' in (previous or {}).get('attempted_creates',[]) or (previous or {}).get('stage')=='creating_device'):
                raise ValueError('Uncertain device creation must be reconciled before accepting host limitations')
            if not p.get('resume') or (previous or {}).get('assets',{}).get('device'):
                raise ValueError('Host limitation requires explicit resume before any device was created')
            if previous and previous.get('state')!='partial' and not previous.get('native_limitations'):
                raise ValueError('Native limitation may only be accepted before creation or for a partial plan')
            policy={'via_keepout':'pcb_rule_required'}
            from .library_regions import accepted_host_plan
            accepted_host_plan(original,{'native_limitations':policy})
            if not previous:
                raise ValueError('Create a new plan without vias; limitation acceptance is reserved for an owned partial plan')
            if not previous.get('native_limitations'):
                previous['native_limitations_backup']=self.store.save('library-host-limit-before',{'plan':original,'receipt':previous})
                previous['native_limitations']=policy
                previous['native_limitations_accepted_at']=now()
                self.store.library_run(key,previous)
        key=p['plan_id'];plan=self.library_saved_plan(key);spec=plan['spec'];library=plan['library_uuid']
        from .library_regions import host_blockers
        blockers=host_blockers(spec)
        if blockers:raise ValueError('; '.join(blockers))
        from .library_apertures import native_expansions
        for pad in spec.get('footprint',{}).get('pads',[]):native_expansions(pad)
        previous=self.store.library_run(key)
        if previous and (previous.get('state') in {'deleted','deleting','delete_partial'} or previous.get('cleanup')):
            return {**previous,'reused':True,'current_state_verified':False,
                    'note':'Cleanup has started for this plan. Its objects cannot be recreated by apply or resume; use a new plan.'}
        if previous and previous['state']=='created' and p.get('repair_classification'):
            from .library_classification import repair_completed_classification
            return await repair_completed_classification(self,p,key,plan,previous)
        if previous and (previous['state']=='created' or not p.get('resume')):
            return {**previous,'reused':True,'current_state_verified':False,
                    'note':'This plan was already attempted. Inspect its UUIDs; create calls are never replayed.'}
        if spec.get('copy_from'):
            from .library_copy import apply_library_copy
            return await apply_library_copy(self,p,plan,previous)
        from .library_resume import pending_symbol, check_drawn_symbol, verify_symbol_export
        drawn_symbol=pending_symbol(previous)
        if previous and any(v.get('accepted') is not True for v in previous.get('native_dispatches',{}).values()):
            raise ValueError('Previous native library write is uncertain; inspect the receipt before continuing')
        native_metadata=native_library_metadata(key,spec,plan)
        current=await self.library_api(p,'current')
        selected=await self.library_api(p,'libraries')
        valid={v.get('uuid') for v in selected.get('libraries',[]) if isinstance(v,dict)} | {selected.get('personal_library')}
        if library not in valid:raise ValueError('Target library is not available in the connected account')
        names={kind:spec['name']+(('_SYM' if kind=='symbol' else '_FP') if spec['kind']=='device' else '')
               for kind in ('symbol','footprint') if kind in spec}
        if spec['kind']=='device':names['device']=spec['name']
        # Bounded exact-name duplicate search. Never overwrite an existing asset.
        found_names={}
        for kind,name in names.items():
            for page in range(1,11):
                rows=await self.library_api(p,'search',kind=kind,libraryUuid=library,classification=[],query='',page=page)
                if not isinstance(rows,list):raise ValueError('Library enumeration failed before creating anything')
                matches=[v for v in rows if str(v.get('name','')).casefold()==name.casefold()]
                for found in matches:
                    if kind in found_names:raise ValueError('Multiple matching names require manual library inspection')
                    found_names[kind]=found
                    known=(previous or {}).get('assets',{}).get(kind,{})
                    if not previous or known and known.get('uuid')!=found.get('uuid'):
                        raise ValueError(f'{kind} {name} already exists; reuse it or choose another name')
                if len(rows)<100:break
            else:raise ValueError('Library classification is too large for duplicate checking; select a narrower classification')
        from .library_export import inspect_library_export
        if drawn_symbol:
            symbol=previous['assets']['symbol']
            ident={k:symbol[k] for k in ('uuid','libraryUuid','kind')}
            if ident['libraryUuid']!=library or selected.get('personal_library')!=library or ident['kind']!='symbol':
                raise ValueError('Drawn symbol does not belong to this personal library')
            meta=await self.library_api(p,'get',**ident)
            saved=await self.library_api(p,'export',**ident)
            library_source=await self.library_api(p,'source',**ident)
            original_proof=check_drawn_symbol(self.store,key,plan,previous,meta,
                               inspect_library_export(saved,'symbol',ident['uuid'],library),library_source)
        references={};number_sets={};reference_evidence={}
        for kind in ('symbol','footprint'):
            if kind+'_ref' in spec:
                refs=spec[kind+'_ref'];source_meta=await self.library_api(p,'get',kind=kind,**refs)
                persisted=await self.library_api(p,'export',kind=kind,**refs)
                inspected=inspect_library_export(persisted,kind,refs['uuid'],refs['libraryUuid'])
                nums=inspected['pin_numbers' if kind=='symbol' else 'pad_numbers']
                if kind=='symbol' and len(inspected.get('parts',[]))!=1:raise ValueError('Reuse of multipart symbols needs an explicit mapping and is not supported yet')
                if not nums or len(set(nums))!=len(nums):raise ValueError('Existing association has ambiguous pin/pad numbers')
                number_sets[kind]=set(nums)
                references[kind]=refs
                reference_evidence[kind]={'source_ref':deepcopy(refs),'metadata':source_meta,'export':persisted}
            elif kind in spec:number_sets[kind]={v['number'] for v in spec[kind]['pins' if kind=='symbol' else 'pads']}
        if 'footprint' in number_sets and 'symbol' in number_sets and number_sets['symbol']!=number_sets['footprint']:
            raise ValueError('Associated symbol pins and footprint pads do not match')
        foreign_refs={kind:ref for kind,ref in references.items() if ref['libraryUuid']!=library} if spec['kind']=='device' else {}
        if foreign_refs:
            if selected.get('personal_library')!=library:
                raise ValueError('Cross-library device associations require the explicit personal target library')
            if version(self.service.extensions.get(p['session'],{}).get('version','0.0.0'))<(0,1,38):
                raise ValueError('Verified device association localization requires EDA runtime 0.1.38 or newer')
        receipt=deepcopy(previous) if previous else {'plan_id':key,'spec_hash':plan['spec_hash'],'library_uuid':library,'state':'applying','assets':{},'started_at':now(),
                 'owner':deepcopy(p.get('_client')),'stage':'starting','warnings':[]}
        receipt.update(state='applying',warnings=[],native_metadata=native_metadata);receipt.pop('error',None)
        receipt.setdefault('attempted_creates',[])
        if previous and previous.get('stage','').startswith('creating_'):
            receipt['attempted_creates'].append(previous['stage'].removeprefix('creating_'))
        def journal(stage):
            receipt['stage']=stage;self.store.library_run(key,receipt)
        async def ensure(kind,**extra):
            identity=receipt['assets'].get(kind)
            if not identity and kind in found_names:
                found=found_names[kind]
                identity={'uuid':found['uuid'],'libraryUuid':library,'kind':kind}
            if identity:
                args={k:identity[k] for k in ['uuid','libraryUuid','kind']}
                await self.library_api(p,'adopt',**args,plan_id=key)
                if kind=='symbol' and drawn_symbol:
                    # Recheck live geometry before any further mutation. Category
                    # verification already runs after save and reopen.
                    return args
            else:
                if kind in receipt['attempted_creates']:
                    raise ValueError('Previous create outcome is unknown and no matching object was found; no create retry was made')
                args=None
            journal(f'classifying_{kind}')
            classification=await self.library_api(p,'classification',kind=kind,libraryUuid=library,names=spec['classification'])
            if args:
                await self.library_api(p,'classify',**args,classification=classification)
            else:
                receipt['attempted_creates'].append(kind);journal(f'creating_{kind}')
                args=await self.library_api(p,'create',kind=kind,libraryUuid=library,name=names[kind],classification=classification,
                    description=native_metadata['description'],**extra)
            receipt['assets'][kind]={**receipt['assets'].get(kind,{}),**args};journal(f'created_{kind}')
            meta=await self.library_api(p,'get',**args)
            if str(meta.get('name','')).casefold()!=names[kind].casefold():raise ValueError('Created library name differs')
            actual=meta.get('classification') or ([] if isinstance(classification,list) else {})
            if not classification_matches(actual,classification):
                raise ValueError('Library classification was not preserved')
            return args
        async def check_export(kind,identity):
            exported=await self.library_api(p,'export',**identity)
            receipt['assets'][kind]['export_artifact_id']=self.store.save('library-export',exported)
            inspected=inspect_library_export(exported,kind,identity['uuid'],library)
            if set(inspected['pin_numbers' if kind=='symbol' else 'pad_numbers'])!=number_sets[kind]:
                raise ValueError('Persisted library pin/pad numbers differ from the plan')
            if kind=='symbol':
                verify_symbol_export(spec[kind],inspected)
            else:
                fp=spec[kind]
                from .library_outlines import export_graphics
                from .library_regions import verify_regions
                verify_regions(fp,[g for g in inspected['graphics'] if g['kind'] in {'FILL','REGION'}],exported=True)
                persisted_graphics=export_graphics([g for g in inspected['graphics'] if g['kind'] not in {'FILL','REGION'}])
                if inspected['electrical_pad_count']!=len(fp['pads']) or inspected['npth_count']!=len(fp['holes']) or len(persisted_graphics)!=len(footprint_lines(fp)):
                    raise ValueError('Persisted footprint pad/hole/silk count differs')
                saved=[v for v in inspected['pads'] if v['number']]
                for pad,v in match_physical_pads(fp['pads'],saved,.001):
                    shape=v['pad']
                    if not close(v['x'],pad['x']*MIL,.001) or not close(v['y'],pad['y']*MIL,.001) or not close(v['rotation']%360,pad['rotation']):raise ValueError('Persisted pad position differs')
                    if shape[0]!=pad['shape'].upper() or not close(shape[1],pad['width']*MIL,.001) or not close(shape[2],pad['height']*MIL,.001):raise ValueError('Persisted pad shape differs')
                    verify_pad_manufacturing(pad,v,tolerance=.001,prefix='Persisted')
                    if pad['kind']=='tht':
                        if not v['plated'] or v['layer']!=12 or not v['has_hole']:raise ValueError('Persisted plated hole differs')
                        slot=pad.get('slot')
                        expected=['SLOT',slot['length']*MIL,slot['width']*MIL] if slot else ['ROUND',pad['drill']*MIL,pad['drill']*MIL]
                        if v['hole'][0]!=expected[0] or any(not close(a,b,.001) for a,b in zip(v['hole'][1:],expected[1:])) or not close(v['hole_rotation']%360,slot['rotation'] if slot else 0) or not close(v['hole_offset_x'],0,.001) or not close(v['hole_offset_y'],0,.001):raise ValueError('Persisted hole dimensions/rotation differ')
                    if pad['kind']=='smd' and (v['has_hole'] or v['layer']!=pad_layer(pad)):raise ValueError('Persisted SMD layer/hole differs')
                remaining=list(persisted_graphics)
                for line in footprint_lines(fp):
                    expected=[v*MIL for v in line['points']]
                    hit=next((g for g in remaining if g['kind']=='LINE' and g['layer']==line['layer'] and close(g['width'],line['width']*MIL,.001)
                              and (all(close(g[k],v,.001) for k,v in zip(['start_x','start_y','end_x','end_y'],expected))
                                   or all(close(g[k],v,.001) for k,v in zip(['end_x','end_y','start_x','start_y'],expected)))),None)
                    if hit is None:raise ValueError('Persisted footprint line geometry/layer differs')
                    remaining.remove(hit)
            receipt['assets'][kind]['persisted_export']=inspected
            self.store.library_run(key,receipt)
            return inspected
        async def localization_preflight():
            from .library_copy import copy_geometry
            sources=receipt.setdefault('association_sources',{})
            inventories=receipt.setdefault('localization_inventory',{})
            for kind,ref in foreign_refs.items():
                evidence=reference_evidence[kind]
                saved=sources.get(kind)
                if saved:
                    if saved.get('source_ref')!=ref:
                        raise ValueError('Recorded device association source differs from the plan')
                    original=self.store.get(saved['source_export_artifact_id'])
                    if copy_geometry(original,kind,ref)['source_content_hash']!=copy_geometry(evidence['export'],kind,ref)['source_content_hash']:
                        raise ValueError('Cross-library association source changed since the original attempt')
                else:
                    if 'device' in receipt['attempted_creates']:
                        raise ValueError('Previous device create has no original localization evidence; no create retry was made')
                    sources[kind]={'source_ref':deepcopy(ref),
                        'source_export_artifact_id':self.store.save('library-association-source-export',evidence['export']),
                        'source_metadata_artifact_id':self.store.save('library-association-source-metadata',evidence['metadata'])}
                if kind not in inventories:
                    if 'device' in receipt['attempted_creates']:
                        raise ValueError('Previous device create has no pre-create library inventory; localization ownership is unknown')
                    seen=set();inventory=[]
                    for page in range(1,11):
                        rows=await self.library_api(p,'search',kind=kind,libraryUuid=library,classification=[],query='',page=page)
                        if not isinstance(rows,list) or len(rows)>100:
                            raise ValueError('Association localization inventory returned an invalid page')
                        for row in rows:
                            if (not isinstance(row,dict) or row.get('libraryUuid')!=library
                                    or not isinstance(row.get('uuid'),str) or not row['uuid'] or row['uuid'] in seen
                                    or not isinstance(row.get('name'),str)):
                                raise ValueError('Association localization inventory has ambiguous identities or repeated pages')
                            seen.add(row['uuid']);inventory.append({'uuid':row['uuid'],'name':row['name']})
                        if len(rows)<100:break
                    else:raise ValueError('Association localization inventory exceeds the bounded ten pages')
                    inventories[kind]={'libraryUuid':library,'source_ref':deepcopy(ref),'items':inventory,
                        'artifact_id':self.store.save('library-association-before-inventory',{'kind':kind,'libraryUuid':library,'items':inventory})}
                inventory=inventories[kind]
                if inventory.get('libraryUuid')!=library or inventory.get('source_ref')!=ref or not isinstance(inventory.get('items'),list):
                    raise ValueError('Persisted localization inventory does not match this source and target')
                source_name=evidence['metadata'].get('name')
                if not isinstance(source_name,str) or not source_name.strip():
                    raise ValueError('Cross-library association source name is unavailable')
                conflicts=[row for row in inventory['items'] if row['name'].strip().casefold()==source_name.strip().casefold()]
                if conflicts and 'device' not in receipt['attempted_creates']:
                    receipt.setdefault('association_name_conflicts',{})[kind]=conflicts
                    journal('association_name_conflict')
                    raise ValueError(f'{kind} source name already exists in the personal library: {conflicts}; verify and pass an explicit personal reference to avoid the native same-name dialog')
            journal('association_localization_preflight')

        async def verify_device_associations(identity,metadata,requested):
            from .library_copy import verify_copy,copy_geometry
            actual=device_association_refs(metadata,library)
            if set(actual)!=set(requested):
                raise ValueError('Saved device has missing or unrequested symbol/footprint associations')
            localized=receipt.setdefault('association_localization',{})
            candidates=receipt['assets']['device'].get('localization_candidates',{})
            for kind,source_ref in requested.items():
                local_ref=actual[kind]
                if local_ref==source_ref:continue
                if source_ref['libraryUuid']==library or local_ref['libraryUuid']!=library or selected.get('personal_library')!=library:
                    raise ValueError('Saved device association differs outside the permitted personal-library localization')
                candidate=candidates.get(kind)
                if (not isinstance(candidate,dict) or candidate.get('kind')!=kind
                        or candidate.get('uuid')!=local_ref['uuid'] or candidate.get('libraryUuid')!=library
                        or candidate.get('source_ref')!=source_ref or type(candidate.get('newly_created')) is not bool):
                    raise ValueError('Changed device association has no matching native localization candidate')
                inventory=receipt.get('localization_inventory',{}).get(kind)
                if not inventory or inventory.get('source_ref')!=source_ref:
                    raise ValueError('Changed association lacks its original pre-create inventory')
                existed=any(row['uuid']==local_ref['uuid'] for row in inventory['items'])
                owned=candidate['newly_created']
                if existed==owned:
                    raise ValueError('Native localization ownership contradicts the pre-create library inventory')
                entry=localized.get(kind)
                if entry and (entry.get('source_ref')!=source_ref or entry.get('local_ref')!=local_ref or entry.get('newly_created')!=owned):
                    raise ValueError('Recorded localized association changed; no metadata write was attempted')
                source_evidence=receipt['association_sources'][kind]
                if not entry:
                    entry=localized[kind]={'source_ref':deepcopy(source_ref),'local_ref':deepcopy(local_ref),'newly_created':owned,
                        'source_export_artifact_id':source_evidence['source_export_artifact_id'],'target_export_artifact_ids':[]}
                if owned:
                    existing=receipt['assets'].get(kind)
                    if existing and any(existing.get(k)!=v for k,v in local_ref.items()):
                        raise ValueError('Localization would overwrite another recorded owned asset identity')
                    receipt['assets'][kind]={**(existing or {}),'kind':kind,**local_ref,'source_ref':deepcopy(source_ref),'origin':'native-device-localization'}
                journal('checking_localized_'+kind)
                target_meta=await self.library_api(p,'get',kind=kind,**local_ref)
                if not isinstance(target_meta,dict) or target_meta.get('uuid')!=local_ref['uuid'] or target_meta.get('libraryUuid')!=library:
                    raise ValueError('Localized asset metadata does not belong to the personal target')
                target_file=await self.library_api(p,'export',kind=kind,**local_ref)
                artifact=self.store.save('library-association-localized-export',target_file);entry['target_export_artifact_ids'].append(artifact)
                original=self.store.get(source_evidence['source_export_artifact_id'])
                entry['verification']=verify_copy(original,target_file,kind,source_ref,local_ref)
                journal('localized_geometry_verified_'+kind)
                if owned:
                    if target_meta.get('description')!=native_metadata['description']:
                        if entry.get('mark_attempted_at'):
                            from .library_native import marker_guard_was_undispatched
                            if not marker_guard_was_undispatched(previous,kind,local_ref['uuid']):
                                raise ValueError('Localized asset marker outcome is unconfirmed; no write retry was made')
                            entry.setdefault('undispatched_guard_rejections',[]).append({
                                'attempted_at':entry.pop('mark_attempted_at'),
                                'error':previous['error'],'confirmed_before_dispatch':True})
                        entry['mark_attempted_at']=now();journal('marking_localized_'+kind)
                        marked=await self.library_api(p,'copy_mark',kind=kind,**local_ref,plan_id=key,description=native_metadata['description'])
                        if not isinstance(marked,dict) or marked.get('accepted') is not True:
                            raise ValueError('Host did not confirm localized asset marker')
                        target_meta=await self.library_api(p,'get',kind=kind,**local_ref)
                        if target_meta.get('description')!=native_metadata['description']:
                            raise ValueError('Localized asset plan/source marker did not persist')
                    entry['mark_confirmed_at']=now();journal('localized_marker_verified_'+kind)
                    await self.library_api(p,'adopt',kind=kind,**local_ref,plan_id=key)
                    if 'classification' not in entry:
                        entry['classification']=await self.library_api(p,'classification',kind=kind,libraryUuid=library,names=spec['classification'])
                        journal('localized_classification_selected_'+kind)
                    classification=entry['classification']
                    got=target_meta.get('classification') or ([] if isinstance(classification,list) else {})
                    if not classification_matches(got,classification):
                        if entry.get('classify_attempted_at'):
                            raise ValueError('Localized classification outcome is unconfirmed; no metadata retry was made')
                        entry['classify_attempted_at']=now();journal('classifying_localized_'+kind)
                        await self.library_api(p,'classify',kind=kind,**local_ref,classification=classification)
                        target_meta=await self.library_api(p,'get',kind=kind,**local_ref)
                        got=target_meta.get('classification') or ([] if isinstance(classification,list) else {})
                        if not classification_matches(got,classification):
                            raise ValueError('Localized asset classification did not persist')
                    entry['classify_confirmed_at']=now()
                    if target_meta.get('description')!=native_metadata['description']:
                        raise ValueError('Localized asset marker changed during classification')
                    final_file=await self.library_api(p,'export',kind=kind,**local_ref)
                    final_artifact=self.store.save('library-association-localized-final-export',final_file);entry['target_export_artifact_ids'].append(final_artifact)
                    entry['verification']=verify_copy(original,final_file,kind,source_ref,local_ref)
                    receipt['assets'][kind].update(export_artifact_id=final_artifact,verification=entry['verification'])
                source_after=await self.library_api(p,'export',kind=kind,**source_ref)
                entry['source_after_artifact_id']=self.store.save('library-association-source-after',source_after)
                if copy_geometry(original,kind,source_ref)['source_content_hash']!=copy_geometry(source_after,kind,source_ref)['source_content_hash']:
                    raise ValueError('Original association source changed during device localization')
                source_meta_after=await self.library_api(p,'get',kind=kind,**source_ref)
                source_meta_before=self.store.get(source_evidence['source_metadata_artifact_id'])
                fields=('uuid','libraryUuid','libraryType','type','name','description','classification','subPartNames')
                if fingerprint({field:source_meta_after.get(field) for field in fields})!=fingerprint({field:source_meta_before.get(field) for field in fields}):
                    raise ValueError('Original association metadata changed during device localization')
                entry['source_after_metadata_artifact_id']=self.store.save('library-association-source-metadata-after',source_meta_after)
                entry['metadata_artifact_id']=self.store.save('library-association-localized-metadata',target_meta)
                journal('localized_association_verified_'+kind)
            again=await self.library_api(p,'get',**identity)
            if device_association_refs(again,library)!=actual:
                raise ValueError('Device associations changed during localization verification')
            receipt['association_refs']=deepcopy(actual)
            journal('device_associations_verified')
            return again
        journal('starting')
        try:
            for kind in ('symbol','footprint'):
                if kind not in spec:continue
                identity=await ensure(kind)
                if receipt.get('native_limitations'):
                    await self.library_api(p,'copy_mark',**identity,description=native_metadata['description'])
                    checked_meta=await self.library_api(p,'get',**identity)
                    if checked_meta.get('description')!=native_metadata['description']:
                        raise ValueError('Native limitation description was not persisted')
                journal(f'opening_{kind}')
                await self.library_api(p,'open',**identity)
                before=await self.library_api(p,'inspect',**identity)
                if previous and receipt['assets'][kind].get('drawn_artifact_id'):
                    # An empty or changed editor is not permission to redraw.
                    verify_geometry(kind,spec[kind],before)
                else:
                    receipt['assets'][kind]['before_artifact_id']=self.store.save('library-blank',before)
                if (previous and receipt['assets'][kind].get('verification',{}).get('verified') is True
                        and receipt['assets'][kind].get('persisted_export',{}).get('verified') is True):
                    # Recheck completed assets without another Save All, which
                    # could include the separate incomplete footprint editor.
                    verify_geometry(kind,spec[kind],before)
                    await check_export(kind,identity)
                    await self.library_api(p,'close',**identity)
                    references[kind]={'uuid':identity['uuid'],'libraryUuid':library}
                    journal(f'reverified_{kind}')
                    continue
                from .library_regions import editor_regions
                if before.get('items') or before.get('graphics') or (kind=='footprint' and editor_regions(before.get('source',''))):
                    if not previous:raise ValueError('New library asset unexpectedly contains geometry')
                    if kind=='symbol':
                        intended={v['number']:v for v in spec[kind]['pins']}
                        if any(not close((v.get('Rotation') or 0)%360,(intended.get(v.get('PinNumber'),{}).get('rotation',-999)+180)%360) for v in before['items']):
                            await self.library_api(p,'symbol_orient',**identity,pins=spec[kind]['pins'])
                            before=await self.library_api(p,'inspect',**identity)
                    if kind=='symbol' and not before.get('graphics'):
                        # Validate every pin first; then repair only the known missing V3 body.
                        verify_geometry(kind,spec[kind],before,pins_only=True)
                        await self.library_api(p,'symbol_body',**identity,width=spec[kind]['width'],height=spec[kind]['height'],pin_numbers=sorted(number_sets[kind]))
                        before=await self.library_api(p,'inspect',**identity)
                    if kind=='footprint' and footprint_lines(spec[kind]):
                        # Complete pads are independently checked before filling only
                        # absent, journaled POLY contours. Never replay pad batches.
                        verify_geometry(kind,spec[kind],before,pads_only=True)
                        await self.library_api(p,'outline_draw',**identity)
                        before=await self.library_api(p,'inspect',**identity)
                    if kind=='footprint' and (spec[kind].get('cutouts') or spec[kind].get('keepouts') or spec[kind].get('apertures')):
                        await self.library_api(p,'region_draw',**identity)
                        before=await self.library_api(p,'inspect',**identity)
                    verify_geometry(kind,spec[kind],before)
                else:
                    geometry=commands(spec,kind)
                    native_outlines=kind=='footprint' and bool(footprint_lines(spec[kind]))
                    if native_outlines:geometry=[c for c in geometry if c['path']=='pcb_PrimitivePad.create']
                    for offset in range(0,len(geometry),32):
                        journal(f'drawing_{kind}_{offset}')
                        await self.library_api(p,'draw',**identity,commands=geometry[offset:offset+32],defer_symbol_body=kind=='symbol')
                    if native_outlines:await self.library_api(p,'outline_draw',**identity)
                    if kind=='footprint' and (spec[kind].get('cutouts') or spec[kind].get('keepouts') or spec[kind].get('apertures')):
                        await self.library_api(p,'region_draw',**identity)
                journal(f'checking_{kind}')
                before_save=await self.library_api(p,'inspect',**identity)
                if drawn_symbol and kind=='symbol':
                    verify_geometry(kind,spec[kind],before_save)
                if kind=='symbol' and not before_save.get('graphics'):
                    await self.library_api(p,'symbol_body',**identity,width=spec[kind]['width'],height=spec[kind]['height'],pin_numbers=sorted(number_sets[kind]))
                    before_save=await self.library_api(p,'inspect',**identity)
                asset=receipt['assets'][kind]
                first_drawing=not asset.get('drawn_artifact_id')
                if first_drawing:
                    asset['drawn_artifact_id']=self.store.save('library-drawn-editor',before_save)
                journal(f'checking_{kind}')
                verify_geometry(kind,spec[kind],before_save)
                if drawn_symbol and kind=='symbol':
                    from .library_sources import require_match
                    # The original editor and the library can serialize different
                    # views. Prove the old drawing, then pin this attempt separately.
                    asset['library_source_check']=original_proof['library_source']
                    asset['editor_source_check']=require_match(self.store,library_source,before_save['source'],
                        kind,identity['uuid'],'Resumed symbol differs from library',pin_defaults=True)
                    require_match(self.store,before['source'],before_save['source'],kind,identity['uuid'],
                                  'Symbol changed during live inspection')
                if first_drawing:
                    asset['verified_save_artifact_id']=asset['drawn_artifact_id']
                else:
                    asset['verified_save_artifact_id']=self.store.save('library-verified-editor',before_save)
                journal(f'saving_{kind}')
                save_result=await self.library_api(p,'save',**identity)
                if isinstance(save_result,dict) and save_result.get('save_scope_artifact_id'):
                    asset['save_scope_artifact_id']=save_result['save_scope_artifact_id']
                journal(f'exporting_{kind}')
                await check_export(kind,identity)  # Must prove persistence BEFORE closing a possibly unsaved editor.
                journal(f'closing_{kind}')
                await self.library_api(p,'close',**identity)
                journal(f'reopening_{kind}')
                await self.library_api(p,'open',**identity)
                after=await self.library_api(p,'inspect',**identity)
                verified=verify_geometry(kind,spec[kind],after)
                receipt['assets'][kind].update(verification=verified,source_artifact_id=self.store.save('library-saved-editor',after))
                # Export is a separate read of persisted library data.
                await check_export(kind,identity)
                try:
                    image=await self.library_api(p,'render',**identity)
                    if isinstance(image,dict) and image.get('base64'):
                        receipt['assets'][kind]['image_artifact_id']=self.store.save('library-image',image)
                    else:receipt['warnings'].append(f'{kind}: native preview unavailable')
                except (TimeoutError,RuntimeError,ValueError) as error:receipt['warnings'].append(f'{kind}: native preview: {error}')
                await self.library_api(p,'close',**identity)
                # Current V4 native Save All can clear the library category even
                # though the saved symbol source and labels are correct.
                from .library_classification import ensure_owned_classification
                await ensure_owned_classification(self,p,key,plan,receipt,kind,identity)
                references[kind]={'uuid':identity['uuid'],'libraryUuid':library}
                journal(f'verified_{kind}')
            if spec['kind']=='device':
                association=deepcopy(references)
                if foreign_refs:await localization_preflight()
                identity=await ensure('device',association=association,
                    property={'designator':spec['designator']+'?','addIntoBom':True,'addIntoPcb':'footprint' in references,
                              'otherProperty':native_metadata['other_property']})
                journal('checking_device')
                meta=await self.library_api(p,'get',**identity)
                meta=await verify_device_associations(identity,meta,association)
                receipt['assets']['device']['metadata_artifact_id']=self.store.save('library-device',meta)
                if spec.get('mechanical'):
                    from .library_regions import mechanical_device_inspection
                    inspected=mechanical_device_inspection(receipt['assets'])
                else:
                    inspected=await self.inspect_device({'session':p['session'],'refresh':True},identity)
                receipt['component']={'origin':'custom-library','uuid':identity['uuid'],'libraryUuid':library,
                                      'supplierId':inspected['supplierId'],'source_sha256':inspected['source_sha256']}
            receipt.update(state='created',kind=spec['kind'],finished_at=now(),scope='Library geometry, persistence, reopen and device associations; manufacturing/placement validation is separate')
            receipt['usage'] = {
                'device': ('Use component to place this saved device in a schematic; its footprint association is retained for PCB placement.'
                           if 'footprint' in references else 'Use component to place this saved device in a schematic. This device has no PCB footprint association.'),
                'symbol': 'This is a saved symbol. Create a device with symbol_ref before placing it in a schematic.',
                'footprint': 'This is a saved standalone footprint. Create a device with footprint_ref to associate it with a symbol before schematic placement.',
            }[spec['kind']]
            if spec.get('mechanical') and spec['kind']=='device':
                receipt['usage']='Place the saved device through the native library. Zero-contact mechanical devices are not electrical circuit parts. Via exclusion requires PCB native local spacing rules; edge/corner holes require board-outline conversion.'
            if spec['kind'] in ('symbol', 'footprint'):
                receipt[spec['kind']+'_ref'] = references[spec['kind']]
            self.store.library_preference('last_library',library)
            journal('complete')
        except BaseException as error:
            receipt.update(state='partial',error=f'{type(error).__name__}: {error}',finished_at=now())
            self.store.library_run(key,receipt)
            if isinstance(error,(JobCancelled,KeyboardInterrupt,SystemExit)) or not isinstance(error,Exception):raise
        finally:
            if current and current.get('tabId'):
                try:
                    await self.library_api({k:v for k,v in p.items() if k!='_job_id'},'restore',tab_id=current['tabId'])
                except Exception as error:receipt['warnings'].append(f'Could not restore previous focus: {error}')
            self.store.library_run(key,receipt)
        return receipt
