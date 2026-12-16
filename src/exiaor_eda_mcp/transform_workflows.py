"""Schematic pose changes and native identity helpers."""

IDENTITY_FIELDS = ('ComponentType','Component','Symbol','Footprint','SubPartName','Designator','Name','UniqueId','Manufacturer','ManufacturerId','Supplier','SupplierId','OtherProperty','AddIntoBom','AddIntoPcb','Net')


def identity(component):
    from .workflows import plain
    return {key: plain(component.get(key)) for key in IDENTITY_FIELDS}


def check_transform_changes(changes, components, *, markers=False):
    import math
    if not isinstance(changes,list) or not 1 <= len(changes) <= 100:
        raise ValueError('Provide 1..100 explicit component geometry changes')
    selected = set()
    for change in changes:
        key=change.get('primitive_id')
        kind = components.get(key, {}).get('ComponentType')
        if key in selected or not (kind == 'part' or markers and kind in ('netflag', 'netport')):
            raise ValueError('Transforms require distinct existing ordinary parts or verified markers')
        if kind != 'part' and 'mirror' in change:
            raise ValueError('Ports and flags support movement and rotation only')
        selected.add(key)
        if set(change)-{'primitive_id','x','y','rotation','mirror'} or len(change)<2:
            raise ValueError('Only x/y/rotation/mirror are supported in a geometry transform')
        for field in ['x','y','rotation']:
            if field in change and (isinstance(change[field],bool) or not isinstance(change[field],(int,float)) or not math.isfinite(change[field])):
                raise ValueError('Transform geometry must be finite numeric values')
        if 'mirror' in change and not isinstance(change['mirror'],bool):raise ValueError('mirror must be boolean')


class TransformWorkflows:
    async def component_transform_plan(self, p):
        from .schematic_pose_job import preview
        return await preview(self, p)

    async def component_transform_apply(self, p):
        from .schematic_persistence_job import verify
        return await verify(self.service, p, mutation='transform')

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
