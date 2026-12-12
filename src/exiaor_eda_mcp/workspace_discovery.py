"""Collect independent inventory reads without inferring failures from warning text."""


async def discover_sessions(sessions, fetch):
    workspaces, errors, failed = [], [], []
    for session in sessions:
        try:
            workspace = await fetch(session)
            workspaces.append({**workspace, 'session': session})
        except (ValueError, RuntimeError, OSError) as error:
            workspaces.append({'session': session, 'projects': [], 'warnings': [str(error)]})
            failed.append(session)
            errors.append(str(error))
    return {'state': 'partial' if errors else 'completed', 'warnings': errors,
            'failed_sessions': failed, 'workspaces': workspaces}
