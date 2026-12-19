"""Names in saved plan hashes and native ownership records must remain exact."""
from . import APP_ID

LEGACY_OWNER = 'OTool'
PLAN_SCHEMA = f'{APP_ID}-library-v1'
LEGACY_PLAN_SCHEMA = 'otool-library-v1'


def matches_schema(value, schema):
    return value in (schema, schema.replace(APP_ID, 'otool', 1))


def plan_owner(plan):
    return LEGACY_OWNER if plan.get('schema') == LEGACY_PLAN_SCHEMA else APP_ID


def has_marker(description, plan_id, plan):
    return isinstance(description, str) and f'{plan_owner(plan)} plan {plan_id}; source:' in description
