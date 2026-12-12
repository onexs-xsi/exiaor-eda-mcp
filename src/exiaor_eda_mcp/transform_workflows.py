"""Verified geometry-only transforms on unwired schematic pages."""
from copy import deepcopy
from .engineering_values import close_coordinate, close_angle
from .updates import version

IDENTITY_FIELDS = ('ComponentType','Component','Symbol','Footprint','SubPartName','Designator','Name','UniqueId','Manufacturer','ManufacturerId','Supplier','SupplierId','OtherProperty','AddIntoBom','AddIntoPcb','Net')


def identity(component):
    from .workflows import plain
    return {key: plain(component.get(key)) for key in IDENTITY_FIELDS}


def check_transform_changes(changes, components):
    import math
    if not isinstance(changes,list) or not 1 <= len(changes) <= 100:
        raise ValueError('Provide 1..100 explicit component geometry changes')
    selected = set()
    for change in changes:
        key=change.get('primitive_id')
        if key in selected or key not in components or components[key].get('ComponentType')!='part':
            raise ValueError('Transforms require distinct existing ordinary parts')
        selected.add(key)
        if set(change)-{'primitive_id','x','y','rotation','mirror'} or len(change)<2:
            raise ValueError('Only x/y/rotation/mirror are supported in a geometry transform')
        for field in ['x','y','rotation']:
            if field in change and (isinstance(change[field],bool) or not isinstance(change[field],(int,float)) or not math.isfinite(change[field])):
                raise ValueError('Transform geometry must be finite numeric values')
        if 'mirror' in change and not isinstance(change['mirror'],bool):raise ValueError('mirror must be boolean')


class TransformWorkflows:
    async def component_transform_plan(self,p):
        await self.check_target(p)
        if version(self.service.extensions[p['session']].get('version','0.0.0')) < (0,1,19):
            raise ValueError('Metadata-preserving transforms require EDA runtime 0.1.19 or newer')
        before=await self.capture(p)
        if before.get('wire'):
            raise ValueError('This transform tool requires an unwired page; connected parts need coordinated wire planning')
        components=await self.api(p,'sch_PrimitiveComponent.getAll')
        by_id={c['PrimitiveId']:c for c in components}
        changes=deepcopy(p.get('changes'));check_transform_changes(changes,by_id)
        locked={r['id'] for r in before['records'] if r['properties'].get('locked')}
        if any(c['primitive_id'] in locked for c in changes):raise ValueError('Locked components cannot be transformed')
        details={}
        for c in changes:
            key=c['primitive_id'];attrs=await self.api(p,'sch_PrimitiveAttribute.getAll',[key]);pins=await self.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[key])
            details[key]={'runtime':by_id[key],'attributes':attrs,'pins':pins}
        all_parts=await self.api(p,'sch_PrimitiveComponent.getAll',[{'$undefined':True},True])
        data={'document':before['document'],'fingerprint':before['fingerprint'],'changes':changes,'details':details,
              'all_identities':{c['PrimitiveId']:identity(c) for c in all_parts if c.get('ComponentType')=='part'},'source':before}
        if (await self.capture(p))['fingerprint']!=before['fingerprint']:raise ValueError('Document changed during transform planning')
        key=self.store.save('component-transform-plan',data)
        return {'state':'planned','plan_id':key,'fingerprint':before['fingerprint'],'changes':changes,'scope':'Unwired page; geometry only, effective identity and source differences verified'}

    async def component_transform_apply(self,p):
        await self.check_target(p);plan=self.store.get(p['plan_id']);before=await self.capture(p)
        if before['document']!=plan['document'] or before['fingerprint']!=plan['fingerprint']:raise ValueError('Transform plan is stale or belongs to another document')
        if version(self.service.extensions[p['session']].get('version','0.0.0'))<(0,1,19):raise ValueError('Runtime no longer supports preserving transforms')
        backup=await self.backup(p);completed=[]
        result={'state':'partial',**backup,'plan_id':p['plan_id'],'changed_components':completed,'recovery_scope':'Document backup plus saved effective metadata; no unconfirmed write is replayed'}
        try:
            for change in plan['changes']:
                key=change['primitive_id'];props={k:v for k,v in change.items() if k!='primitive_id'}
                original=plan['details'][key]['runtime']
                updated=await self.api(p,'sch_PrimitiveComponent.modify',[key,props])
                if not updated or identity(updated)!=identity(original):raise ValueError('Transform changed effective component identity')
                for field,getter in [('x','X'),('y','Y'),('rotation','Rotation')]:
                    check=close_angle if field=='rotation' else close_coordinate
                    if not check(updated.get(getter),props.get(field,original.get(getter))):raise ValueError(f'Transform did not preserve requested {field}')
                if updated.get('Mirror')!=props.get('mirror',original.get('Mirror')):raise ValueError('Mirror result differs')
                pins=await self.api(p,'sch_PrimitiveComponent.getAllPinsByPrimitiveId',[key])
                fields=('PinNumber','PinName','PinLength','PinShape','NoConnected','pinType')
                signature=lambda rows:sorted([tuple(str(x.get(f)) for f in fields) for x in rows])
                if signature(pins)!=signature(plan['details'][key]['pins']):raise ValueError('Transform changed pin identity or NC state')
                attrs=await self.api(p,'sch_PrimitiveAttribute.getAll',[key])
                values=lambda rows:{a['Key']:a.get('Value') for a in rows}
                if values(attrs)!=values(plan['details'][key]['attributes']):raise ValueError('Transform changed effective attribute values')
                completed.append(key)
            current=await self.api(p,'sch_PrimitiveComponent.getAll',[{'$undefined':True},True])
            if {c['PrimitiveId']:identity(c) for c in current if c.get('ComponentType')=='part'}!=plan['all_identities']:
                raise ValueError('Transform changed another instance or shared effective library metadata')
            after=await self.capture(p);materialized=self._verify_transform_source(plan,after)
            if await self.api(p,'sch_Document.save') is not True:raise ValueError('Host did not confirm saving the transform')
            result.update(state='transformed',fingerprint=after['fingerprint'],materialized_metadata=materialized,verification='Requested pose, pin identity, effective attributes, all-instance metadata and bounded source changes passed')
        except Exception as error:
            result['error']=str(error)
        return {**result,'artifact_id':self.store.save('component-transform-result',result)}

    @staticmethod
    def _verify_transform_source(plan, after):
        left={(r['type'],r['id']):r['properties'] for r in plan['source']['records'] if r['type']!='DOCHEAD'}
        right={(r['type'],r['id']):r['properties'] for r in after['records'] if r['type']!='DOCHEAD'}
        roots=set(plan['details'])
        attrs={a['PrimitiveId']:a for d in plan['details'].values() for a in d['attributes']}
        effective={root:{a['Key']:a.get('Value') for a in d['attributes']} for root,d in plan['details'].items()}
        materialized=[]
        for key in left.keys()|right.keys():
            a,b=left.get(key),right.get(key)
            if a==b:continue
            if a is None and b is not None and key[0]=='ATTR' and b.get('parentId') in roots:
                values=effective[b['parentId']]
                if (b.get('key') in values and b.get('value')==values[b['key']]
                        and all(value in (None,False) for field,value in b.items() if field not in {'parentId','key','value','zIndex'})):
                    materialized.append({'primitive_id':key[1],'parent_id':b['parentId'],'key':b['key']})
                    continue
            if a is None or b is None:raise ValueError(f'Transform added or removed an unplanned source record: {key}')
            fields={f for f in a.keys()|b.keys() if a.get(f)!=b.get(f)}
            if key[0]=='COMPONENT' and key[1] in roots and fields<={'x','y','rotation','isMirror','zIndex'}:continue
            if key[0]=='ATTR' and a.get('parentId') in roots:
                for f in fields:
                    if f in {'x','y','rotation','align','zIndex'}:continue
                    if f=='value' and a.get(f) is None and key[1] in attrs and b.get(f)==attrs[key[1]].get('Value'):continue
                    raise ValueError(f'Transform changed unapproved attribute data: {key}, {f}')
                continue
            raise ValueError(f'Transform changed unrelated source data: {key}')
        return materialized
