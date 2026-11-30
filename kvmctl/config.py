"""Strict loading of ~/.config/kvmctl/config.json. Unknown, missing or duplicate keys are an error."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .devices import DEVICE_TYPES
from .errors import ConfigError

DEFAULT_PATH = Path.home() / ".config" / "kvmctl" / "config.json"

UNPINNED = "unpinned"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_RESERVED_NAMES = frozenset({"list"})
# Keys every type has; each type adds its own (DEVICE_TYPES[type].SETTINGS_KEYS).
_KEYS = ("type", "urls", "user", "password_file", "password_key", "tls_sha256")


@dataclass(frozen=True)
class KvmConfig:
    name: str
    type: str
    urls: tuple[str, ...]
    user: str
    password_file: Path
    password_key: str
    tls_sha256: str | None  # None: the config says "unpinned"; only `fingerprint` will run
    settings: object  # the type's own settings, from its parse_settings()


def load(path: Path) -> dict[str, KvmConfig]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read config {path}: {e.strerror}") from None
    try:
        raw = json.loads(text, object_pairs_hook=_no_duplicates)
    except ValueError as e:  # json.JSONDecodeError and our duplicate-key error
        raise ConfigError(f"config {path}: invalid JSON: {e}") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"config {path}: must be a JSON object")
    extra = set(raw) - {"kvm"}
    if extra:
        raise ConfigError(f"config {path}: unknown top-level key(s): {', '.join(sorted(extra))}")
    if "kvm" not in raw or not isinstance(raw["kvm"], dict) or not raw["kvm"]:
        raise ConfigError(f'config {path}: needs a non-empty "kvm" object of named KVMs')
    return {name: _kvm(path, name, table) for name, table in raw["kvm"].items()}


def _kvm(path: Path, name: str, table: object) -> KvmConfig:
    where = f"config {path}: kvm.{name}"
    if not _NAME_RE.match(name) or name in _RESERVED_NAMES:
        raise ConfigError(f"{where}: name must match {_NAME_RE.pattern} and not be one of {sorted(_RESERVED_NAMES)}")
    if not isinstance(table, dict):
        raise ConfigError(f"{where}: must be an object")

    def string(key: str) -> str:
        value = table[key]
        if not isinstance(value, str) or not value:
            raise ConfigError(f"{where}: {key} must be a non-empty string")
        return value

    if "type" not in table:
        raise ConfigError(f"{where}: missing key(s): type")
    kvm_type = string("type")
    if kvm_type not in DEVICE_TYPES:
        raise ConfigError(f"{where}: type {kvm_type!r} is not supported (supported: {', '.join(sorted(DEVICE_TYPES))})")
    device = DEVICE_TYPES[kvm_type]
    keys = _KEYS + device.SETTINGS_KEYS
    unknown = set(table) - set(keys)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) for type {kvm_type}: {', '.join(sorted(unknown))}")
    missing = [k for k in keys if k not in table]
    if missing:
        raise ConfigError(f"{where}: missing key(s): {', '.join(missing)}")

    urls = table["urls"]
    if not isinstance(urls, list) or not urls or not all(isinstance(u, str) for u in urls):
        raise ConfigError(f"{where}: urls must be a non-empty list of strings")
    urls = [_url(where, u) for u in urls]
    if len(set(urls)) != len(urls):
        raise ConfigError(f"{where}: urls has duplicates")

    password_file = Path(string("password_file"))
    if not password_file.is_absolute():
        raise ConfigError(f"{where}: password_file must be an absolute path")

    return KvmConfig(
        name=name,
        type=kvm_type,
        urls=tuple(urls),
        user=string("user"),
        password_file=password_file,
        password_key=string("password_key"),
        tls_sha256=_pin(where, string("tls_sha256")),
        settings=device.parse_settings(where, {k: table[k] for k in device.SETTINGS_KEYS}),
    )


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _url(where: str, url: str) -> str:
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ConfigError(f"{where}: url {url!r} must be https://host[:port] with no path, query or credentials")
    return f"https://{parts.netloc}"


def _pin(where: str, value: str) -> str | None:
    if value == UNPINNED:
        return None
    hexed = value.replace(":", "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", hexed):
        raise ConfigError(f'{where}: tls_sha256 must be a SHA-256 fingerprint (64 hex digits, colons allowed) or "{UNPINNED}"')
    return hexed
