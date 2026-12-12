"""Boundary between captured host evidence and the canonical board model."""
from typing import Protocol

from ..ir import BoardSnapshot


class BoardAdapter(Protocol):
    def decode(self, capture: dict) -> BoardSnapshot:
        """Map a verified host capture into an immutable, millimetre board snapshot."""
        ...
