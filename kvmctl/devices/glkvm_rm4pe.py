"""GL.iNet Comet X (GL-RM4PE): four machines, one active at a time. Shares the kvmd code (kvmd.py).

Switching, from GL.iNet's source (github.com/gl-inet/glkvm, kvmd/apps/kvmd/api/switch.py and
switch/sysfs_chain.py, switch/sysfs_device.py, switch/state.py):
- GET /api/switch: result.summary.active_port is the 0-based channel, read live from the
  hardware; summary.synced is always true in this fork. result.video.links: per-port HDMI link.
- POST /api/switch/set_active?port=N (N = 0..3): answers only after the switch is done
  (mux written, USB gadget unbound and rebound; longer when the camera/UVC function is on).
  A port outside 0..3 is ignored and still answered 200, so it is checked here first.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from ..errors import ConfigError, KvmctlError
from .base import MultiPortKvm, Port, Switched
from .kvmd import KvmdKvm, field, parse_boot_menu_key

PORT_COUNT = 4
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")  # never all digits, so a name never reads as a number
_SWITCH_REQUEST_S = 60.0  # the set_active request returns only when the hardware switch is done
_SWITCH_SETTLE_S = 20.0  # then: the port active and synced, and video back
_SWITCH_POLL_S = 0.5


@dataclass(frozen=True)
class PortSettings:
    name: str
    keymap: str  # keyboard layout of the machine on this port
    boot_menu_key: str | None  # its firmware's boot-menu key, e.g. "F7"; None: no keyboard boot menu


@dataclass(frozen=True)
class MultiPortSettings:
    ports: tuple[PortSettings, ...]  # in port order: index 0 is port 1


@dataclass(frozen=True)
class _SwitchState:
    active: int  # 0-based
    synced: bool
    video_links: tuple[bool, ...]


class GlkvmRm4pe(KvmdKvm, MultiPortKvm):
    SETTINGS_KEYS = ("ports",)

    @classmethod
    def parse_settings(cls, where: str, table: dict[str, object]) -> MultiPortSettings:
        ports = table["ports"]
        if not isinstance(ports, list) or len(ports) != PORT_COUNT:
            raise ConfigError(f"{where}: ports must be a list of exactly {PORT_COUNT} entries, in port order")
        parsed = []
        for number, entry in enumerate(ports, start=1):
            at = f"{where}: ports[{number - 1}] (port {number})"
            if not isinstance(entry, dict):
                raise ConfigError(f"{at}: must be an object with name, keymap and boot_menu_key")
            if set(entry) != {"name", "keymap", "boot_menu_key"}:
                raise ConfigError(f"{at}: must have exactly the keys name, keymap and boot_menu_key, "
                                  f"has {', '.join(sorted(entry)) or 'none'}")
            name, keymap = entry["name"], entry["keymap"]
            if not isinstance(name, str) or not _NAME_RE.match(name):
                raise ConfigError(f"{at}: name must match {_NAME_RE.pattern}")
            if not isinstance(keymap, str) or not keymap:
                raise ConfigError(f"{at}: keymap must be a non-empty string")
            parsed.append(PortSettings(name, keymap, parse_boot_menu_key(at, entry["boot_menu_key"])))
        names = [p.name for p in parsed]
        if len(set(names)) != len(names):
            raise ConfigError(f"{where}: port names must be unique")
        return MultiPortSettings(tuple(parsed))

    # ----- ports

    def _settings(self) -> MultiPortSettings:
        settings = self._cfg.settings
        assert isinstance(settings, MultiPortSettings)
        return settings

    def _index(self, ref: str) -> int:
        """0-based index of the port named or numbered (1-based) `ref`."""
        names = [p.name for p in self._settings().ports]
        if ref.isdigit():
            number = int(ref)
            if not 1 <= number <= PORT_COUNT:
                raise KvmctlError(f"port number must be 1..{PORT_COUNT}, not {ref}")
            return number - 1
        if ref not in names:
            raise KvmctlError(f"no port named {ref!r} on '{self._cfg.name}' (ports: {', '.join(names)})")
        return names.index(ref)

    def _state(self) -> _SwitchState:
        where = "GET /api/switch"
        result = self._call("GET", "/api/switch")
        model_ports = field(result, "model.ports", list, where)
        channels = [field(p, "channel", int, where) for p in model_ports]
        if channels != list(range(PORT_COUNT)):
            raise KvmctlError(f"unexpected response from {where}: port channels {channels}, expected 0..{PORT_COUNT - 1}")
        links = field(result, "video.links", list, where)
        if len(links) != PORT_COUNT or not all(isinstance(x, bool) for x in links):
            raise KvmctlError(f"unexpected response from {where}: video.links is {links!r}")
        active = field(result, "summary.active_port", int, where)
        if not 0 <= active < PORT_COUNT:
            raise KvmctlError(f"unexpected response from {where}: summary.active_port is {active}")
        return _SwitchState(active, field(result, "summary.synced", bool, where), tuple(links))

    def _port(self, index: int, state: _SwitchState) -> Port:
        cfg = self._settings().ports[index]
        return Port(index + 1, cfg.name, cfg.keymap, state.active == index, state.video_links[index])

    def ports(self) -> list[Port]:
        state = self._state()
        return [self._port(i, state) for i in range(PORT_COUNT)]

    def _active_port(self) -> Port | None:
        state = self._state()
        return self._port(state.active, state)

    def _machine(self, on: str | None) -> str | None:
        assert on is not None, "argparse requires --on for a multi-port type"
        wanted = self._index(on)
        state = self._state()
        target = self._port(wanted, state)
        if state.active != wanted or not state.synced:
            active = self._port(state.active, state)
            raise KvmctlError(
                f"'{self._cfg.name}': {target.label} is not the active port ({active.label} is"
                f"{'' if state.synced else ', not synced'}); nothing sent. Switching changes the unit's "
                f"local display: `kvmctl {self._cfg.name} switch {target.name}` only if the owner agrees"
            )
        return target.label

    def _keymap(self, on: str | None) -> str:
        assert on is not None
        return self._settings().ports[self._index(on)].keymap

    def _boot_menu_key(self, on: str | None) -> str | None:
        assert on is not None
        return self._settings().ports[self._index(on)].boot_menu_key

    # ----- switching

    def switch(self, ref: str) -> Switched:
        wanted = self._index(ref)
        state = self._state()
        if state.active == wanted and state.synced:
            return Switched(self._port(wanted, state), sent=False, seconds=0.0)
        started = time.monotonic()
        self._call("POST", "/api/switch/set_active", {"port": str(wanted)}, timeout_s=_SWITCH_REQUEST_S)
        deadline = time.monotonic() + _SWITCH_SETTLE_S
        # Hold a viewer open so the video streamer runs and its signal can be read.
        with self._http.websocket("/api/ws", {"stream": "1"}):
            while True:
                state = self._state()
                streamer = self._streamer()
                video = streamer is not None and streamer[0].signal
                if state.active == wanted and state.synced and video:
                    break
                if time.monotonic() >= deadline:
                    target = self._port(wanted, state)
                    raise KvmctlError(
                        f"switch to {target.label} sent, but after {_SWITCH_SETTLE_S:g} s: active port is "
                        f"{state.active + 1}, synced {str(state.synced).lower()}, video signal "
                        f"{'yes' if video else 'no'} (HDMI link on that port: {'yes' if target.video_link else 'no'})"
                    )
                time.sleep(_SWITCH_POLL_S)
        return Switched(self._port(wanted, state), sent=True, seconds=time.monotonic() - started)
