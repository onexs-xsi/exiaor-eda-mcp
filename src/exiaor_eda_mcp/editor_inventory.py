"""Bounded editor identities without serializing the native split-screen tree."""

MAX_OPEN_TABS = 200
TAB_IDENTITY_PROJECTION = 'editor-tab-identity-v1'


def _identity(tab):
    return tuple(tab.get(key) for key in ('tab_id','split_screen_id','type','document_id','project_id','unsaved'))


async def compact_editor_tabs(service,p):
    inventory=await service.call(p['session'],'documents.list',{
        'project_id':p['project_id'],'include_projects':False})
    return validate_compact_tabs(inventory)


def validate_compact_tabs(inventory):
    """Validate one already-read nonempty inventory; absence is not proof."""
    tabs=inventory.get('tabs') if isinstance(inventory,dict) else None
    if (not isinstance(tabs,list) or not tabs or not isinstance(inventory.get('warnings'),list)
            or inventory['warnings'] or 'current' not in inventory):
        raise ValueError('Native editor inventory is unavailable or incomplete')
    if len(tabs)>MAX_OPEN_TABS:
        raise ValueError('Native editor inventory exceeds its tab bound')
    found={}
    for tab in tabs:
        if (not isinstance(tab,dict) or not isinstance(tab.get('tab_id'),str) or not tab['tab_id']
                or not isinstance(tab.get('split_screen_id'),str) or not tab['split_screen_id']
                or type(tab.get('type')) is not int
                or any(tab.get(key) is not None and not isinstance(tab[key],str) for key in ('document_id','project_id'))
                or tab.get('unsaved') is not None and type(tab['unsaved']) is not bool):
            raise ValueError('Native editor inventory has an unreadable tab or split identity')
        if tab['tab_id'] in found:
            raise ValueError('Native editor inventory has duplicate tab identities')
        found[tab['tab_id']]=tab
    # The runtime's compact projection can be empty when a native tree read
    # returns an invalid value. That is not evidence that a tab was closed.
    current=inventory['current']
    if current is not None:
        if not isinstance(current,dict) or current.get('tab_id') not in found:
            raise ValueError('Native editor inventory omits its current tab')
        active=found[current['tab_id']]
        if (active['type']!=current.get('type') or active.get('project_id')!=current.get('project_id')
                or active.get('document_id') is not None and active['document_id']!=current.get('id')):
            raise ValueError('Native editor inventory contradicts its current document identity')
    return found


async def native_split_tabs(w,p,split):
    """Require a projected independent native read, never an old raw fallback."""
    result=await w.api(p,'dmt_EditorControl.getTabsBySplitScreenId',[split],
                       result_projection=TAB_IDENTITY_PROJECTION)
    if not isinstance(result,dict) or result.get('projection')!=TAB_IDENTITY_PROJECTION:
        raise ValueError('Native tab identity projection is unavailable; update the connected runtime')
    tabs=result.get('tabs')
    if not isinstance(tabs,list) or len(tabs)>MAX_OPEN_TABS:
        raise ValueError('Native editor split tabs are unreadable or exceed their bound')
    return tabs


async def native_editor_tabs(w,p):
    """Read shallow native tabs, bracketed by matching complete inventories."""
    before=await compact_editor_tabs(w.service,p)
    found={}
    for split in sorted({tab['split_screen_id'] for tab in before.values()}):
        tabs=await native_split_tabs(w,p,split)
        for tab in tabs:
            if not isinstance(tab,dict) or not isinstance(tab.get('data'),dict):
                raise ValueError('Native editor split has unreadable tab metadata')
            tab_id=tab.get('tabId');data=tab['data']
            if not isinstance(tab_id,str) or tab_id not in before or tab_id in found:
                raise ValueError('Native editor scope has missing, unexpected or duplicate tab identities')
            known=before[tab_id]
            if known['split_screen_id']!=split or data.get('containerId') not in (None,split):
                raise ValueError('Native editor tab split identity changed')
            typ=tab.get('documentType',data.get('doctype'))
            if (type(typ) is not int or typ!=known['type']
                    or data.get('doctype') is not None and data['doctype']!=typ):
                raise ValueError('Native editor tab document type identity changed')
            if any(value is not None and value!=known['project_id']
                   for value in (tab.get('parentProjectUuid'),data.get('pid'))):
                raise ValueError('Native editor tab project identity changed')
            if known.get('document_id') is not None and any(
                    value is not None and value!=known['document_id']
                    for value in (tab.get('uuid'),tab.get('documentUuid'),data.get('data-model-sheet-uuid'))):
                raise ValueError('Native editor tab document identity changed')
            dirty=tab.get('isUnSaved')
            normalized=True if dirty is True or dirty==1 else False if dirty is False or dirty==0 else None
            if normalized!=known.get('unsaved'):
                raise ValueError('Native editor tab save state changed during inventory')
            found[tab_id]=tab
    if set(found)!=set(before):
        raise ValueError('Native editor scope has missing tab identities')
    after=await compact_editor_tabs(w.service,p)
    if {key:_identity(value) for key,value in before.items()}!={key:_identity(value) for key,value in after.items()}:
        raise ValueError('Native editor inventory changed while reading its save scope')
    return {'tabs':list(found.values())}
