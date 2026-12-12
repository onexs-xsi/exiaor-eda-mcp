"""Strict read-only preview identities observed on the current V4 host."""

SYSTEM_LIBRARY = '0819f05c4eef4c71ace90d822a990e87'


def is_read_only_preview(tab):
    """Keep the existing library-save exception limited to proven viewers.

    An omitted dirty flag alone never proves that an editor is read-only.
    Personal/team library editors must not inherit the system-viewer exception.
    """
    if not isinstance(tab,dict) or not isinstance(tab.get('data'),dict):
        return False
    data=tab['data'];doctype=data.get('doctype');tab_id=tab.get('tabId')
    clean_view=tab.get('isUnSaved') in (None,False)
    return bool(clean_view and (
        doctype==15 and isinstance(data.get('pcbid'),str) and tab_id=='2d-'+data['pcbid']
        or doctype in (2,4) and data.get('owner')==SYSTEM_LIBRARY
        and data.get('creator')==SYSTEM_LIBRARY and data.get('pid') is None
        and isinstance(tab_id,str) and tab_id.endswith('@'+SYSTEM_LIBRARY)))
