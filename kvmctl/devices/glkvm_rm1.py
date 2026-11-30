"""GL.iNet GL-RM1: one machine. All the kvmd code is shared (kvmd.py)."""

from __future__ import annotations

from dataclasses import dataclass

from ..errors import ConfigError
from .base import Port
from .kvmd import KvmdKvm, parse_boot_menu_key


@dataclass(frozen=True)
class SinglePortSettings:
    keymap: str  # keyboard layout of the attached computer, e.g. "en-gb"; checked against the device on use
    boot_menu_key: str | None  # the firmware's boot-menu key, e.g. "F7"; None: no keyboard boot menu


class GlkvmRm1(KvmdKvm):
    SETTINGS_KEYS = ("keymap", "boot_menu_key")

    @classmethod
    def parse_settings(cls, where: str, table: dict[str, object]) -> SinglePortSettings:
        keymap = table["keymap"]
        if not isinstance(keymap, str) or not keymap:
            raise ConfigError(f"{where}: keymap must be a non-empty string")
        return SinglePortSettings(keymap, parse_boot_menu_key(where, table["boot_menu_key"]))

    def _machine(self, on: str | None) -> str | None:
        assert on is None, "argparse offers no --on for a single-port type"
        return None

    def _keymap(self, on: str | None) -> str:
        assert on is None
        settings = self._cfg.settings
        assert isinstance(settings, SinglePortSettings)
        return settings.keymap

    def _boot_menu_key(self, on: str | None) -> str | None:
        assert on is None
        settings = self._cfg.settings
        assert isinstance(settings, SinglePortSettings)
        return settings.boot_menu_key

    def _active_port(self) -> Port | None:
        return None
