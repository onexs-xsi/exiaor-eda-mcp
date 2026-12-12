"""Explicit selectors and conservative, unit-aware component constraints."""
import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


# Keep ratings distinct from generic or operating values: a Voltage attribute
# cannot establish a rated maximum, and input/output voltages are not aliases.
PARAMETER_ALIASES = {
    'voltage_rating': ('Voltage Rating', 'Rated Voltage', '额定电压', '耐压'),
    'current_rating': ('Current Rating', 'Rated Current', '额定电流'),
    'power_rating': ('Power Rating', 'Rated Power', '额定功率'),
    'voltage': ('Voltage', '电压'), 'current': ('Current', '电流'), 'power': ('Power', '功率'),
    'resistance': ('Resistance', '阻值', '电阻值'),
    'capacitance': ('Capacitance', '容值', '电容量'),
    'inductance': ('Inductance', '感值', '电感量'),
    'tolerance': ('Tolerance', '精度', '容差'),
    'input_voltage': ('Input Voltage', '输入电压'),
    'output_voltage': ('Output Voltage', '输出电压'),
    'operating_temperature': ('Operating Temperature', '工作温度'),
    'working_voltage': ('Working Voltage', '工作电压', 'Voltage - Supply'),
    'max_working_voltage': ('Maximum Working Voltage', '最大工作电压'),
    'frequency': ('Frequency', '频率'),
    'footprintName': ('Footprint Name', 'Package', '封装'),
    'manufacturer': ('Manufacturer', '制造商', '品牌'),
    'manufacturerId': ('Manufacturer Part', 'MPN', '制造商型号'),
    'supplierId': ('Supplier Part', 'LCSC Part', 'LCSC', '立创编号'),
}


def parameter_key(value):
    return re.sub(r'[\s_-]+', '', value).casefold()


def canonical_field(value):
    folded = parameter_key(value)
    for canonical, aliases in PARAMETER_ALIASES.items():
        if folded in {parameter_key(key) for key in (canonical, *aliases)}:
            return canonical
    return value


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True, allow_inf_nan=False)


class DeviceProperties(Model):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    value: str | None = Field(default=None, min_length=1, max_length=160)
    symbolName: str | None = Field(default=None, min_length=1, max_length=160)
    footprintName: str | None = Field(default=None, min_length=1, max_length=160)
    supplierFootprint: str | None = Field(default=None, min_length=1, max_length=160)
    supplierId: str | None = Field(default=None, min_length=1, max_length=160)
    partNumber: str | None = Field(default=None, min_length=1, max_length=160)
    partCode: str | None = Field(default=None, min_length=1, max_length=160)


def quantity(value):
    """Parse a single stated scalar only; ranges, lists and ambiguous units stay unknown."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return (float(value), 'number') if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r'\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([^\s]*)\s*', value)
    if not match:
        return None
    number, unit = float(match[1]), match[2]
    if not math.isfinite(number):
        return None
    aliases = {'ohm': 'Ω', 'Ohm': 'Ω', 'ohms': 'Ω', 'Ω': 'Ω', '℃': '°C'}
    unit = aliases.get(unit, unit)
    bases = {'': 'number', 'V': 'voltage', 'A': 'current', 'W': 'power', 'Ω': 'resistance',
             'F': 'capacitance', 'H': 'inductance', 'Hz': 'frequency', '°C': 'temperature',
             '%': 'percent', 'm': 'length'}
    if unit in bases:
        return number, bases[unit]
    if unit == 'mil':
        return number * 0.0000254, 'length'
    prefixes = {'p': 1e-12, 'n': 1e-9, 'u': 1e-6, 'µ': 1e-6, 'μ': 1e-6,
                'm': 1e-3, 'k': 1e3, 'K': 1e3, 'M': 1e6, 'G': 1e9}
    suffix = aliases.get(unit[1:], unit[1:])
    if unit[:1] in prefixes and suffix in bases and suffix not in ('', '%', '°C'):
        result = number * prefixes[unit[0]]
        return (result, bases[suffix]) if math.isfinite(result) else None
    return None


def quantity_interval(value, field=''):
    """Parse stated bounds only; an omitted endpoint unit may share its peer's."""
    if canonical_field(field) == 'tolerance' and isinstance(value, str) and value.strip().startswith('±'):
        scalar = quantity(value.strip()[1:])
        return (scalar[0], scalar[0], scalar[1]) if scalar and scalar[0] >= 0 else None
    scalar = quantity(value)
    if scalar is not None:
        return scalar[0], scalar[0], scalar[1]
    if not isinstance(value, str):
        return None
    number = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'
    unit = r'[A-Za-zΩΩµμ%°℃]*'
    match = re.fullmatch(rf'\s*({number})\s*({unit})\s*(?:~|～|至|(?i:to)|–|—|-)\s*({number})\s*({unit})\s*', value)
    if not match:
        return None
    a, au, b, bu = match.groups()
    left, right = quantity(a + (au or bu)), quantity(b + (bu or au))
    if left is None or right is None or left[1] != right[1] or left[0] > right[0]:
        return None
    return left[0], right[0], left[1]


class SelectionFilter(Model):
    field: str = Field(min_length=1, max_length=80, description='Returned key or known English/Chinese alias, e.g. voltage_rating, Rated Voltage, 额定电压. Generic Voltage is distinct from voltage_rating.')
    op: Literal['eq', 'contains', 'gte', 'lte', 'covers', 'within']
    value: str | float = Field(description='Include units for numeric bounds, e.g. 30V, 500mA or 10kΩ. Missing/ambiguous data never matches.')

    @model_validator(mode='after')
    def valid_value(self):
        if isinstance(self.value, str) and (not self.value or len(self.value) > 240):
            raise ValueError('Filter value must contain 1..240 characters')
        if self.op in ('gte', 'lte', 'covers', 'within'):
            interval = quantity_interval(self.value, self.field)
            if interval is None:
                raise ValueError('Numeric filters require a finite scalar/range with explicit units when applicable')
            if self.op in ('gte', 'lte') and interval[0] != interval[1]:
                raise ValueError('gte/lte require a scalar; use covers/within for ranges')
        return self


class SearchQuery(Model):
    keyword: str = Field(default='', max_length=160)
    limit: int = Field(default=10, ge=1, le=10)
    page: Literal[1] = 1
    library_uuid: str = Field(default='', max_length=160)
    properties: DeviceProperties | None = None
    lcsc_ids: list[str] | None = Field(default=None, min_length=1, max_length=100)
    filters: list[SelectionFilter] = Field(default_factory=list, max_length=12)

    @model_validator(mode='after')
    def selectors(self):
        props = self.properties.model_dump(exclude_none=True) if self.properties else {}
        if not self.keyword and not props and not self.lcsc_ids:
            raise ValueError('Provide a keyword, precise properties or lcsc_ids')
        if self.lcsc_ids:
            if self.keyword or props:
                raise ValueError('lcsc_ids cannot be combined with keyword/properties; use filters to narrow exact IDs')
            if any(not re.fullmatch(r'C[0-9]{1,12}', value) for value in self.lcsc_ids):
                raise ValueError('lcsc_ids must be LCSC C numbers, e.g. C42459160')
            self.lcsc_ids = list(dict.fromkeys(self.lcsc_ids))
        return self
