"""Independent, explicit inputs for bounded engineering checks; no name-based voltages."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False, str_strip_whitespace=True)


class Rail(Model):
    net: str = Field(min_length=1)
    voltage: float = Field(ge=0)
    available_ma: float | None = Field(default=None, ge=0)
    required_peak_ma: float | None = Field(default=None, ge=0)
    source: str = Field(min_length=1)


class PinRule(Model):
    ref: str = Field(min_length=1)
    pin: str = Field(min_length=1)
    role: Literal['input', 'output', 'open_drain', 'power_input', 'power_output', 'ground', 'passive', 'unknown'] = 'unknown'
    required: bool = True
    min_voltage: float | None = None
    max_voltage: float | None = None
    source: str = Field(min_length=1)

    @model_validator(mode='after')
    def ordered(self):
        if self.min_voltage is not None and self.max_voltage is not None and self.min_voltage > self.max_voltage:
            raise ValueError('min_voltage must not exceed max_voltage')
        return self


class BiasRule(Model):
    ref: str = Field(min_length=1)
    pin: str = Field(min_length=1)
    rail: str = Field(min_length=1)
    min_ohm: float = Field(default=100, gt=0)
    max_ohm: float = Field(default=100000, gt=0)
    source: str = Field(min_length=1)

    @model_validator(mode='after')
    def ordered(self):
        if self.min_ohm > self.max_ohm: raise ValueError('Invalid resistance range')
        return self


class DecouplingRule(Model):
    ref: str = Field(min_length=1)
    pin: str = Field(min_length=1)
    min_farad: float = Field(default=1e-7, gt=0)
    source: str = Field(min_length=1)


class RegulatorRule(Model):
    ref: str = Field(min_length=1)
    input_pin: str = Field(min_length=1)
    output_pin: str = Field(min_length=1)
    load_ma: float = Field(ge=0)
    max_current_ma: float = Field(gt=0)
    theta_ja: float | None = Field(default=None, gt=0)
    ambient_c: float | None = None
    max_junction_c: float | None = None
    source: str = Field(min_length=1)


class ReviewConstraints(Model):
    ground_nets: list[str] = Field(default_factory=lambda: ['GND'], max_length=20)
    rails: list[Rail] = Field(default_factory=list, max_length=100)
    pins: list[PinRule] = Field(default_factory=list, max_length=2000)
    biases: list[BiasRule] = Field(default_factory=list, max_length=200)
    decoupling: list[DecouplingRule] = Field(default_factory=list, max_length=200)
    regulators: list[RegulatorRule] = Field(default_factory=list, max_length=50)
    # Opt-in profile, exact bare-chip manufacturer part and full 57-pin mapping required.
    esp32_s3_refs: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode='after')
    def unique(self):
        nets=[r.net for r in self.rails]
        if len(nets)!=len(set(nets)):raise ValueError('Duplicate rail definitions')
        pins=[(p.ref,p.pin) for p in self.pins]
        if len(pins)!=len(set(pins)):raise ValueError('Duplicate pin constraints')
        if any(r.net in self.ground_nets and r.voltage!=0 for r in self.rails):
            raise ValueError('Ground cannot have a nonzero rail voltage')
        return self
