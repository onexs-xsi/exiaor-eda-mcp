"""Shared pure helper functions for EDA workflow modules."""
from __future__ import annotations

import base64
import json
import math


def finite(value: object, name: str) -> float:
    """Validate a JSON number at the precision used by the EDA host."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = float(value)
        except OverflowError:
            pass  # An integer may exceed the host's double precision range.
        else:
            if math.isfinite(number):
                return number
    raise ValueError(f'{name} must be a finite number')


def plain(value):
    if isinstance(value, list):
        return [plain(item) for item in value]
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items() if k != '$handle'}
    return value


def decode_netlist(value):
    if not isinstance(value, dict) or value.get('kind') != 'file':
        raise ValueError('EDA returned no manufacturing netlist; check DRC, device designators and unique IDs')
    document = json.loads(base64.b64decode(value['base64'], validate=True).decode('utf-8-sig'))
    if not isinstance(document.get('components'), dict):
        raise ValueError('Unsupported manufacturing netlist format')
    return document
