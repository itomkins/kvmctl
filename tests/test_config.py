from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from conftest import CERT_SHA256, PASSWORD, make_jpeg
from kvmctl import config, jpeg
from kvmctl.credentials import read_password
from kvmctl.devices.glkvm_rm1 import SinglePortSettings
from kvmctl.errors import ConfigError, KvmctlError

ENTRY = {
    "type": "glkvm-rm1",
    "urls": ["https://a.example", "https://b.example:8443/"],
    "user": "admin",
    "password_file": "/tmp/x.env",
    "password_key": "K",
    "tls_sha256": CERT_SHA256,
    "keymap": "en-gb",
    "boot_menu_key": "F7",
}
NULL = object()  # doc()/quad() sentinel: set the key to JSON null (None deletes it)


def load(tmp_path: Path, text: str) -> dict[str, config.KvmConfig]:
    p = tmp_path / "c.json"
    p.write_text(text)
    return config.load(p)


def doc(**changes: object) -> str:
    entry = copy.deepcopy(ENTRY)
    for key, value in changes.items():
        if value is None:
            del entry[key]
        else:
            entry[key] = None if value is NULL else value
    return json.dumps({"kvm": {"office": entry}})


def test_good_config(tmp_path):
    kvm = load(tmp_path, doc())["office"]
    assert kvm.urls == ("https://a.example", "https://b.example:8443")
    assert kvm.tls_sha256 == CERT_SHA256
    assert kvm.password_file == Path("/tmp/x.env")
    assert kvm.settings == SinglePortSettings("en-gb", "F7")
    assert load(tmp_path, doc(boot_menu_key=NULL))["office"].settings == SinglePortSettings("en-gb", None)


def test_several_kvms(tmp_path):
    text = json.dumps({"kvm": {"office": ENTRY, "desk": ENTRY}})
    assert list(load(tmp_path, text)) == ["office", "desk"]


@pytest.mark.parametrize("bad,message", [
    (doc(extra=1), "unknown key(s) for type glkvm-rm1: extra"),
    (doc(user=None), "missing key(s): user"),
    (doc(keymap=None), "missing key(s): keymap"),
    (doc(keymap=""), "keymap must be a non-empty string"),
    (doc(boot_menu_key=None), "missing key(s): boot_menu_key"),
    (doc(boot_menu_key="F13"), "boot_menu_key must be a key name"),
    (doc(boot_menu_key=7), "boot_menu_key must be a key name"),
    (doc(type="pikvm-v4"), "not supported"),
    (doc(urls=["http://a.example"]), "must be https://host"),
    (doc(urls=["https://a.example/api"]), "must be https://host"),
    (doc(urls=["https://u:p@a.example"]), "must be https://host"),
    (doc(urls=["https://a.example", "https://a.example/"]), "duplicates"),
    (doc(urls=[]), "non-empty list"),
    (doc(tls_sha256="abc"), "tls_sha256 must be"),
    (doc(password_file="x.env"), "absolute path"),
    (doc(user=3), "user must be a non-empty string"),
    (json.dumps({"kvm": {"list": ENTRY}}), "name must match"),
    (json.dumps({"kvm": {"office": ENTRY}, "other": {}}), "unknown top-level key(s): other"),
    ("{}", 'needs a non-empty "kvm" object'),
    ("[]", "must be a JSON object"),
    ('{"kvm": {"office": {}, "office": {}}}', "duplicate key 'office'"),
    ("{", "invalid JSON"),
])
def test_bad_config_is_an_error(tmp_path, bad, message):
    with pytest.raises(ConfigError) as e:
        load(tmp_path, bad)
    assert message in str(e.value)


def test_missing_config_file(tmp_path):
    with pytest.raises(ConfigError, match="cannot read config"):
        config.load(tmp_path / "nope.json")


def test_unpinned(tmp_path):
    assert load(tmp_path, doc(tls_sha256="unpinned"))["office"].tls_sha256 is None


def test_password_read(tmp_path):
    p = tmp_path / "e.env"
    p.write_text(f"A=1\n\n# note\nK={PASSWORD}\n")
    assert read_password(p, "K") == PASSWORD


def test_password_in_single_quotes_is_read_as_a_shell_would(tmp_path):
    p = tmp_path / "e.env"
    p.write_text("K='a&b $c \"d\" \\e'\n")
    assert read_password(p, "K") == 'a&b $c "d" \\e'


@pytest.mark.parametrize("text,message", [
    ("A=1\n", "no K= line"),
    ("K=\n", "K is empty"),
    ('K="secret"\n', "double quotes"),
    ("K='secret\n", "unbalanced single quotes"),
    ("K='sec'ret'\n", "unbalanced single quotes"),
    ("K=''\n", "K is empty"),
    ("secret-without-equals\n", "line 1: not a KEY=VALUE line"),
])
def test_password_file_errors_never_echo_contents(tmp_path, text, message):
    p = tmp_path / "e.env"
    p.write_text(text)
    with pytest.raises(ConfigError) as e:
        read_password(p, "K")
    assert message in str(e.value)
    assert "secret" not in str(e.value)


def test_jpeg_size():
    assert jpeg.size(make_jpeg(1920, 1080)) == (1920, 1080)
    with pytest.raises(KvmctlError, match="not a JPEG"):
        jpeg.size(b"GIF89a")
    with pytest.raises(KvmctlError, match="no frame header"):
        jpeg.size(b"\xff\xd8\xff\xd9")


# ----- glkvm-rm4pe

QUAD = {k: v for k, v in ENTRY.items() if k not in ("keymap", "boot_menu_key")}
QUAD["type"] = "glkvm-rm4pe"
QUAD["ports"] = [{"name": f"port{i}", "keymap": "en-gb", "boot_menu_key": "F7" if i > 1 else None} for i in range(1, 5)]


def quad(**changes: object) -> str:
    entry = copy.deepcopy(QUAD)
    for key, value in changes.items():
        if value is None:
            del entry[key]
        else:
            entry[key] = None if value is NULL else value
    return json.dumps({"kvm": {"quad": entry}})


def test_good_quad_config(tmp_path):
    from kvmctl.devices.glkvm_rm4pe import MultiPortSettings, PortSettings
    kvm = load(tmp_path, quad())["quad"]
    assert kvm.settings == MultiPortSettings(tuple(PortSettings(f"port{i}", "en-gb", "F7" if i > 1 else None) for i in range(1, 5)))


def _ports(**change: object) -> list[dict[str, object]]:
    ports = copy.deepcopy(QUAD["ports"])
    ports[1].update(change)
    return ports


@pytest.mark.parametrize("bad,message", [
    (quad(keymap="en-gb"), "unknown key(s) for type glkvm-rm4pe: keymap"),
    (quad(ports=None), "missing key(s): ports"),
    (quad(ports=QUAD["ports"][:3]), "exactly 4 entries"),
    (quad(ports=QUAD["ports"] + [{"name": "x", "keymap": "en-gb", "boot_menu_key": None}]), "exactly 4 entries"),
    (quad(ports=_ports(name="port1")), "port names must be unique"),
    (quad(ports=_ports(name="2")), "ports[1] (port 2): name must match"),
    (quad(ports=_ports(name="My PC")), "name must match"),
    (quad(ports=_ports(keymap="")), "keymap must be a non-empty string"),
    (quad(ports=_ports(extra=1)), "exactly the keys name, keymap and boot_menu_key"),
    (quad(ports=_ports(boot_menu_key="F99")), "ports[1] (port 2): boot_menu_key must be a key name"),
    (quad(ports="port1"), "exactly 4 entries"),
    (doc(ports=QUAD["ports"]), "unknown key(s) for type glkvm-rm1: ports"),
])
def test_bad_quad_config(tmp_path, bad, message):
    with pytest.raises(ConfigError) as e:
        load(tmp_path, bad)
    assert message in str(e.value)
