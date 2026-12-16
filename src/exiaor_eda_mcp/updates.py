"""Validate and compare application versions."""
import re


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+\.\d+', value):
        raise ValueError('Release version must be major.minor.patch')
    return tuple(map(int, value.split('.')))
