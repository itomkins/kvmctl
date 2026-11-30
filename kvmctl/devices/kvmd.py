"""Shared code for GL.iNet KVMs running their fork of PiKVM kvmd (reports 4.82), HTTP API under /api.

Verified against a live GL-RM1 (read-only calls, pointer moves, ShiftLeft):
  GET /api/info, /api/streamer, /api/hid, /api/hid/keymaps, /api/streamer/snapshot
  POST /api/hid/events/send_mouse_move, /api/hid/events/send_shortcut
Route exists on the device (405 to GET) but the call itself is untested on hardware:
  POST /api/hid/print, /api/hid/events/send_mouse_button, /api/hid/events/send_mouse_wheel
Request shapes follow kvmd 4.82 source (kvmd/apps/kvmd/api/hid.py).
"""

from __future__ import annotations

import contextlib
import json
import math
import time
from abc import abstractmethod
from collections.abc import Iterator
from typing import TYPE_CHECKING

from .. import jpeg
from ..credentials import read_password
from ..errors import ConfigError, KvmctlError
from ..transport import Fingerprint, Response, Transport, fingerprints
from .base import MOUSE_BUTTONS, BootMenu, Kvm, Port, Screenshot, Status, Video

if TYPE_CHECKING:
    from ..config import KvmConfig

# Web key names accepted by kvmd 4.82 (WEB_TO_EVDEV in kvmd/keyboard/mappings.py). The device has
# no endpoint that lists them; this copy is from upstream source, not read from the fork.
KEY_NAMES = (
    "KeyA KeyB KeyC KeyD KeyE KeyF KeyG KeyH KeyI KeyJ KeyK KeyL KeyM KeyN KeyO KeyP KeyQ KeyR KeyS KeyT "
    "KeyU KeyV KeyW KeyX KeyY KeyZ Digit1 Digit2 Digit3 Digit4 Digit5 Digit6 Digit7 Digit8 Digit9 Digit0 "
    "Enter Escape Backspace Tab Space Minus Equal BracketLeft BracketRight Backslash Semicolon Quote "
    "Backquote Comma Period Slash CapsLock F1 F2 F3 F4 F5 F6 F7 F8 F9 F10 F11 F12 PrintScreen Insert Home "
    "PageUp Delete End PageDown ArrowRight ArrowLeft ArrowDown ArrowUp ControlLeft ShiftLeft AltLeft "
    "MetaLeft ControlRight ShiftRight AltRight MetaRight Pause ScrollLock NumLock ContextMenu NumpadDivide "
    "NumpadMultiply NumpadSubtract NumpadAdd NumpadEnter Numpad1 Numpad2 Numpad3 Numpad4 Numpad5 Numpad6 "
    "Numpad7 Numpad8 Numpad9 Numpad0 NumpadDecimal Power IntlBackslash IntlYen IntlRo KanaMode Convert "
    "NonConvert AudioVolumeMute AudioVolumeUp AudioVolumeDown F20"
).split()

_ABS_MIN = -32768  # kvmd absolute mouse range
_ABS_MAX = 32767
_STREAM_START_S = 8.0  # observed: about 0.8 s from opening a viewer to the streamer reporting
_STREAM_POLL_S = 0.25
_WHEEL_MAX = 127  # kvmd clamps wheel deltas to -127..127 without telling us; refuse instead
_BOOT_MENU_INTERVAL_S = 0.25  # measured on a mini PC with AMI firmware: menu caught 3/3 at this rate
_BOOT_MENU_MAX_S = 600.0


def to_absolute(pixel: int, size: int) -> int:
    """Screen pixel 0..size-1 to kvmd's -32768..32767, as the kvmd web UI does (tools.remap)."""
    assert 0 <= pixel < size
    if size == 1:
        return _ABS_MIN
    return math.floor(pixel * (_ABS_MAX - _ABS_MIN) / (size - 1) + _ABS_MIN + 0.5)


def field(obj: object, path: str, kind: type | tuple[type, ...], where: str) -> object:
    current = obj
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            raise KvmctlError(f"unexpected response from {where}: no {path}")
        current = current[part]
    if isinstance(current, bool) and kind is int or not isinstance(current, kind):
        raise KvmctlError(f"unexpected response from {where}: {path} is {current!r}")
    return current


class KvmdKvm(Kvm):
    """Everything but port handling. Subclasses say which machine input goes to, and its keymap."""

    @abstractmethod
    def _machine(self, on: str | None) -> str | None:
        """Check that `on` is where input would go now; return its label (None: single-port).
        Called immediately before each screen read and each input request."""

    @abstractmethod
    def _keymap(self, on: str | None) -> str:
        """The configured keymap for the machine `on`."""

    @abstractmethod
    def _boot_menu_key(self, on: str | None) -> str | None:
        """The configured boot-menu key for the machine `on` (None: it has none)."""

    @abstractmethod
    def _active_port(self) -> Port | None:
        """The active port, for status (None: single-port)."""

    def __init__(self, cfg: KvmConfig):
        self._cfg = cfg
        password = read_password(cfg.password_file, cfg.password_key)
        self._http = Transport(
            cfg.name, cfg.urls, cfg.tls_sha256, {"X-KVMD-User": cfg.user, "X-KVMD-Passwd": password}
        )

    # ----- plumbing

    def _call(self, method: str, path: str, query: dict[str, str] | None = None,
              body: bytes = b"", content_type: str | None = None, timeout_s: float | None = None) -> object:
        if timeout_s is None:
            r = self._http.request(method, path, query, body, content_type)
        else:
            r = self._http.request(method, path, query, body, content_type, timeout_s)
        if r.status != 200:
            raise KvmctlError(describe_failure(method, path, r))
        if r.content_type is None or not r.content_type.startswith("application/json"):
            raise KvmctlError(f"{method} {path}: expected JSON, got {r.content_type}")
        try:
            doc = json.loads(r.body)
        except ValueError as e:
            raise KvmctlError(f"{method} {path}: invalid JSON: {e}") from None
        if not isinstance(doc, dict) or doc.get("ok") is not True or "result" not in doc:
            raise KvmctlError(f"{method} {path}: device did not report ok")
        return doc["result"]

    def _hid(self) -> object:
        return self._call("GET", "/api/hid")

    def _streamer(self) -> tuple[Video, bool] | None:
        """(video, still starting) from the streamer's state; None while the streamer is not running."""
        where = "GET /api/streamer"
        streamer = field(self._call("GET", "/api/streamer"), "streamer", (dict, type(None)), where)
        if streamer is None:
            return None
        online = field(streamer, "source.online", bool, where)
        hdmi_signal = field(streamer, "hdmi.signal", bool, where)  # GL.iNet addition to kvmd
        if not (online and hdmi_signal):
            # HDMI sees a signal but the capture is not online yet: the encoder is still starting.
            return Video(False, None, None), hdmi_signal and not online
        width = field(streamer, "source.resolution.width", int, where)
        height = field(streamer, "source.resolution.height", int, where)
        if width <= 0 or height <= 0:
            raise KvmctlError(f"unexpected response from {where}: resolution {width}x{height}")
        return Video(True, width, height), False

    @contextlib.contextmanager
    def _viewing(self) -> Iterator[Video]:
        """Video state, with the streamer running for the duration of the block.

        kvmd runs its video streamer only while a viewer is connected (it reports `streamer: null`
        and answers snapshots with 503 otherwise). If nobody is viewing, hold a viewer WebSocket
        open, as the web UI does, until the streamer reports. kvmd stops the streamer by itself
        a few seconds after the last viewer leaves.
        Send no input inside the block: closing the viewer makes kvmd clear its pending HID events.
        """
        state = self._streamer()
        if state is not None and not state[1]:
            yield state[0]
            return
        with self._http.websocket("/api/ws", {"stream": "1"}):
            deadline = time.monotonic() + _STREAM_START_S
            while state is None or state[1]:
                if time.monotonic() >= deadline:
                    break
                time.sleep(_STREAM_POLL_S)
                state = self._streamer()
            if state is None:
                raise KvmctlError(f"video streamer did not start within {_STREAM_START_S:g} s of opening a viewer")
            yield state[0]

    def _video(self) -> Video:
        with self._viewing() as video:
            return video

    def _input(self, on: str | None, path: str, query: dict[str, str],
               body: bytes = b"", content_type: str | None = None) -> str | None:
        """Send one input request, after checking (immediately before) that `on` is the target."""
        machine = self._machine(on)
        self._call("POST", path, query, body, content_type)
        return machine

    def _require_keyboard(self) -> None:
        if not field(self._hid(), "keyboard.online", bool, "GET /api/hid"):
            raise KvmctlError("keyboard is offline (target computer's USB not connected or asleep)")

    def _require_pointer(self) -> None:
        hid = self._hid()
        if not field(hid, "mouse.online", bool, "GET /api/hid"):
            raise KvmctlError("mouse is offline (target computer's USB not connected or asleep)")
        if not field(hid, "mouse.absolute", bool, "GET /api/hid"):
            raise KvmctlError("mouse is in relative mode; pixel coordinates need absolute mode (usb output)")

    def _screen_point(self, x: int, y: int) -> tuple[int, int]:
        video = self._video()
        if not video.signal:
            raise KvmctlError("no video signal, so no screen resolution to map coordinates onto")
        assert video.width is not None and video.height is not None
        if not (0 <= x < video.width and 0 <= y < video.height):
            raise KvmctlError(f"({x}, {y}) is outside the screen, 0..{video.width - 1} x 0..{video.height - 1}")
        return to_absolute(x, video.width), to_absolute(y, video.height)

    # ----- Kvm

    def fingerprints(self) -> list[Fingerprint]:
        return fingerprints(self._cfg.urls)

    def status(self) -> Status:
        version = field(self._call("GET", "/api/info"), "system.kvmd.version", str, "GET /api/info")
        video = self._video()
        hid = self._hid()
        return Status(
            url=self._http.url,
            software=f"kvmd {version}",
            video=video,
            keyboard_online=field(hid, "keyboard.online", bool, "GET /api/hid"),
            mouse_online=field(hid, "mouse.online", bool, "GET /api/hid"),
            mouse_absolute=field(hid, "mouse.absolute", bool, "GET /api/hid"),
            active_port=self._active_port(),
        )

    def screenshot(self, on: str | None) -> Screenshot:
        machine = self._machine(on)
        with self._viewing() as video:
            if not video.signal:
                raise KvmctlError("no video signal from the attached computer (off, asleep or unplugged); nothing saved")
            # allow_offline=0: kvmd answers 503 rather than a placeholder image if the signal drops meanwhile.
            r = self._http.request("GET", "/api/streamer/snapshot", {"allow_offline": "0"})
        # Again afterwards: if the port changed while the image was taken, it may show another machine.
        self._machine(on)
        if r.status != 200:
            raise KvmctlError(describe_failure("GET", "/api/streamer/snapshot", r))
        if r.content_type != "image/jpeg":
            raise KvmctlError(f"GET /api/streamer/snapshot: expected image/jpeg, got {r.content_type}")
        width, height = jpeg.size(r.body)
        if (width, height) != (video.width, video.height):
            raise KvmctlError(
                f"snapshot is {width}x{height} but the video source is {video.width}x{video.height}; "
                "not saving what may be a placeholder"
            )
        return Screenshot(r.body, width, height, machine)

    def key_names(self) -> tuple[str, ...]:
        return tuple(KEY_NAMES)

    def type_text(self, on: str | None, text: str, keymap: str | None) -> tuple[str, str | None]:
        if not text:
            raise KvmctlError("nothing to type")
        layout = keymap if keymap is not None else self._keymap(on)
        result = self._call("GET", "/api/hid/keymaps")
        available = field(result, "keymaps.available", list, "GET /api/hid/keymaps")
        if layout not in available:
            raise KvmctlError(f"keymap {layout!r} is not on the device; available: {', '.join(available)}")
        self._require_keyboard()
        # kvmd truncates to `limit` characters (default 1024) without saying so: send the exact length.
        query = {"limit": str(len(text)), "keymap": layout}
        machine = self._input(on, "/api/hid/print", query, text.encode("utf-8"), "text/plain; charset=utf-8")
        return layout, machine

    def press_keys(self, on: str | None, names: list[str]) -> str | None:
        if not names:
            raise KvmctlError("no keys given")
        unknown = [n for n in names if n not in KEY_NAMES]
        if unknown:
            raise KvmctlError(f"unknown key name(s): {', '.join(unknown)}; valid: {' '.join(KEY_NAMES)}")
        if len(set(names)) != len(names):
            raise KvmctlError("a key is repeated in the chord")
        self._require_keyboard()
        # send_shortcut presses in order and releases in reverse, even for one key. send_key is not
        # used: for a modifier (ShiftLeft, ControlLeft, ...) without `state` it presses and never
        # releases (kvmd BaseHid.send_key_event), leaving the modifier held on the target.
        return self._input(on, "/api/hid/events/send_shortcut", {"keys": ",".join(names)})

    def move(self, on: str | None, x: int, y: int) -> str | None:
        self._machine(on)  # before reading the resolution: it must be the right machine's screen
        to_x, to_y = self._screen_point(x, y)
        self._require_pointer()
        return self._input(on, "/api/hid/events/send_mouse_move", {"to_x": str(to_x), "to_y": str(to_y)})

    def click(self, on: str | None, x: int, y: int, button: str, double: bool) -> str | None:
        assert button in MOUSE_BUTTONS  # argparse choices
        machine = self.move(on, x, y)
        # Without `state`, kvmd sends press then release.
        for _ in range(2 if double else 1):
            machine = self._input(on, "/api/hid/events/send_mouse_button", {"button": button})
        return machine

    def boot_menu(self, on: str | None, seconds: float) -> BootMenu:
        if not 1 <= seconds <= _BOOT_MENU_MAX_S:
            raise KvmctlError(f"seconds must be 1..{_BOOT_MENU_MAX_S:g}")
        key = self._boot_menu_key(on)
        if key is None:
            raise KvmctlError("no boot_menu_key is configured for this machine (it has no keyboard boot menu); nothing sent")
        machine = self._machine(on)
        started = time.monotonic()
        sent = 0
        online_at = None
        was_online = None
        while (elapsed := time.monotonic() - started) < seconds:
            online = field(self._hid(), "keyboard.online", bool, "GET /api/hid")
            if online and not was_online:
                online_at = round(elapsed, 1)
            was_online = online
            # No _require_keyboard(): the device reports the keyboard offline while the machine
            # resets, yet the firmware receives the presses. _input() still checks the port first.
            machine = self._input(on, "/api/hid/events/send_shortcut", {"keys": key})
            sent += 1
            time.sleep(_BOOT_MENU_INTERVAL_S)
        return BootMenu(machine, key, sent, round(time.monotonic() - started, 1), online_at)

    def scroll(self, on: str | None, dy: int) -> str | None:
        if dy == 0 or abs(dy) > _WHEEL_MAX:
            raise KvmctlError(f"scroll steps must be 1..{_WHEEL_MAX} or -1..-{_WHEEL_MAX}")
        self._require_pointer()
        # HID wheel: positive is up. Ours: positive is down, like screen y. Hence the minus.
        return self._input(on, "/api/hid/events/send_mouse_wheel", {"delta_x": "0", "delta_y": str(-dy)})


def describe_failure(method: str, path: str, r: Response) -> str:
    if r.status in (401, 403):
        return f"{method} {path}: HTTP {r.status}, credentials rejected (check user and password_file)"
    detail = r.body[:300].decode("utf-8", "replace").strip()
    if r.content_type is not None and r.content_type.startswith("application/json"):
        try:
            doc = json.loads(r.body)
        except ValueError:
            doc = None  # report the raw body below
        if isinstance(doc, dict) and isinstance(doc.get("result"), dict) and "error_msg" in doc["result"]:
            detail = str(doc["result"]["error_msg"])
    return f"{method} {path}: HTTP {r.status}: {detail}"


def parse_boot_menu_key(where: str, value: object) -> str | None:
    """A config boot_menu_key: a key name the device accepts, or null for a machine without one."""
    if value is None:
        return None
    if not isinstance(value, str) or value not in KEY_NAMES:
        raise ConfigError(f"{where}: boot_menu_key must be a key name (e.g. F7, F11, F12, Escape) or null")
    return value
