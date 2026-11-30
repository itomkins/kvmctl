"""The interface every KVM type implements. Commands in cli.py use only this.

A type is single-port (Kvm) or switches between several machines (MultiPortKvm). For a
multi-port type, every screen or input call names the machine it is meant for (`on`), and the
type refuses unless that machine's port is the active one. Single-port types take on=None.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..transport import Fingerprint

if TYPE_CHECKING:
    from ..config import KvmConfig


@dataclass(frozen=True)
class Video:
    signal: bool
    width: int | None  # None when there is no signal: no resolution to report
    height: int | None


@dataclass(frozen=True)
class Port:
    number: int  # 1-based, as people count
    name: str
    keymap: str
    active: bool
    video_link: bool

    @property
    def label(self) -> str:
        return f"{self.name} (port {self.number})"


@dataclass(frozen=True)
class Status:
    url: str
    software: str  # e.g. "kvmd 4.82"
    video: Video
    keyboard_online: bool
    mouse_online: bool
    mouse_absolute: bool
    active_port: Port | None  # None for single-port types


@dataclass(frozen=True)
class Screenshot:
    jpeg: bytes
    width: int
    height: int
    machine: str | None  # the port's label on a multi-port type


@dataclass(frozen=True)
class Switched:
    port: Port
    sent: bool  # False: the port was already active, nothing was sent
    seconds: float


@dataclass(frozen=True)
class BootMenu:
    machine: str | None  # the port's label on a multi-port type
    key: str
    sent: int  # presses the device accepted
    seconds: float
    keyboard_online_at: float | None  # seconds in when the device last reported the keyboard online; None: never


MOUSE_BUTTONS = ("left", "right", "middle")


class Kvm(ABC):
    """One configured KVM. Coordinates are pixels of the current video resolution.

    Input methods return the label of the machine acted on (None for a single-port type).
    """

    # Type-specific config keys, which parse_settings() turns into KvmConfig.settings.
    SETTINGS_KEYS: tuple[str, ...]

    @classmethod
    @abstractmethod
    def parse_settings(cls, where: str, table: dict[str, object]) -> object:
        """Validate this type's config keys (exactly SETTINGS_KEYS); raise ConfigError."""

    @abstractmethod
    def __init__(self, cfg: KvmConfig): ...

    @abstractmethod
    def fingerprints(self) -> list[Fingerprint]:
        """Certificate fingerprint each configured URL presents. Works without a pin."""

    @abstractmethod
    def status(self) -> Status: ...

    @abstractmethod
    def screenshot(self, on: str | None) -> Screenshot:
        """Raise KvmctlError if there is no video signal."""

    @abstractmethod
    def key_names(self) -> tuple[str, ...]:
        """Key names press_keys accepts."""

    @abstractmethod
    def type_text(self, on: str | None, text: str, keymap: str | None) -> tuple[str, str | None]:
        """Type text; keymap None means the configured one. Return (keymap used, machine)."""

    @abstractmethod
    def press_keys(self, on: str | None, names: list[str]) -> str | None:
        """Press the keys together in order, then release them in reverse order."""

    @abstractmethod
    def move(self, on: str | None, x: int, y: int) -> str | None: ...

    @abstractmethod
    def click(self, on: str | None, x: int, y: int, button: str, double: bool) -> str | None: ...

    @abstractmethod
    def scroll(self, on: str | None, dy: int) -> str | None:
        """Wheel steps at the current pointer position; positive scrolls down, negative up."""

    @abstractmethod
    def boot_menu(self, on: str | None, seconds: float) -> BootMenu:
        """Press the machine's configured boot-menu key repeatedly for `seconds`, while it reboots or
        powers on. Unlike the other input, this does not require the keyboard to be online: the
        device reports it offline while the machine resets, but the firmware hears it (see README).
        Raise KvmctlError if the machine has no boot_menu_key."""


class MultiPortKvm(Kvm):
    """A KVM switch: several machines, one active at a time."""

    @abstractmethod
    def ports(self) -> list[Port]: ...

    @abstractmethod
    def switch(self, ref: str) -> Switched:
        """Make the port named or numbered `ref` active and wait until it is usable."""
