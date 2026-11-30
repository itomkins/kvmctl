"""KVM types. Add a new type by writing a Kvm subclass and registering it here."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import Kvm
from .glkvm_rm1 import GlkvmRm1
from .glkvm_rm4pe import GlkvmRm4pe

if TYPE_CHECKING:
    from ..config import KvmConfig

DEVICE_TYPES: dict[str, type[Kvm]] = {
    "glkvm-rm1": GlkvmRm1,
    "glkvm-rm4pe": GlkvmRm4pe,
}


def open_kvm(cfg: KvmConfig) -> Kvm:
    return DEVICE_TYPES[cfg.type](cfg)
