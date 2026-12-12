"""Caller prerequisites for public close; these do not provide a native UI lock."""

EDITOR_CONTROL_ASSUMPTION = 'Caller confirms no manual editing from submission until return; no atomic UI lock is provided'


def require_exclusive_editor_control(service, p):
    """Require explicit caller confirmation and its exact, unexpired document lease."""
    if p.get('exclusive_editor_control') is not True:
        raise ValueError('Document close requires exclusive_editor_control=True: caller confirms no manual editing from submission until return; this is not an atomic UI lock')
    active = service.coordinator.current()
    owner = (active or {}).get('client') or p.get('_client') or {}
    owner_id = owner.get('id') if isinstance(owner, dict) else None
    leases = [row for row in service.coordinator.snapshot()['leases']
              if (row['session'], row['project_id'], row['document_id']) == (p.get('session'), p.get('project_id'), p.get('document_id'))
              and isinstance(owner_id, str) and owner_id
              and row['owner']['id'] == owner_id and row['expires_in_seconds'] > 0]
    if len(leases) != 1:
        raise ValueError('Document close requires the current caller to hold a valid lease for the exact session/project/document')
    return leases[0]
