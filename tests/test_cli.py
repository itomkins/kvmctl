"""End-to-end: the real CLI, real HTTPS client, against the local stub server."""

from __future__ import annotations

import json

import pytest

from conftest import CERT_SHA256, PASSWORD, hid, idle_streamer, make_jpeg, ok, streamer
from kvmctl.devices.kvmd import to_absolute


# ----- transport: TLS pin, failover, credentials


def test_credentials_sent_as_kvmd_headers(stub, write_config, run):
    code, _, _ = run(write_config([stub.url]), "office", "status")
    assert code == 0
    first = stub.requests[0]
    assert first.headers["X-KVMD-User"] == "admin"
    assert first.headers["X-KVMD-Passwd"] == PASSWORD


def test_pin_mismatch_refuses_before_any_request(stub, write_config, run):
    code, _, err = run(write_config([stub.url], pin="ab" * 32), "office", "status")
    assert code == 1
    assert "does not match tls_sha256" in err
    assert CERT_SHA256 in err
    assert stub.requests == []


def test_pin_accepts_colon_uppercase_form(stub, write_config, run):
    pin = ":".join(CERT_SHA256[i : i + 2] for i in range(0, 64, 2)).upper()
    assert run(write_config([stub.url], pin=pin), "office", "status")[0] == 0


def test_failover_on_refused_connection_and_says_which_url(stub, refused_port, write_config, run):
    down = f"https://127.0.0.1:{refused_port}"
    code, _, err = run(write_config([down, stub.url]), "office", "status")
    assert code == 0
    assert f"{stub.url} answered" in err
    assert down in err


def test_no_failover_on_http_error(stub, write_config, run, tmp_path):
    stub.routes[("GET", "/api/info")] = (401, "text/plain", b"401: Unauthorized")
    code, _, err = run(write_config([stub.url, "https://127.0.0.1:9"]), "office", "status")
    assert code == 1
    assert "credentials rejected" in err
    assert err.count("\n") == 2  # the "answered" note and the one error line


def test_no_failover_on_tls_error(stub, plain_http_port, write_config, run):
    code, _, err = run(write_config([f"https://127.0.0.1:{plain_http_port}", stub.url]), "office", "status")
    assert code == 1
    assert "TLS handshake failed" in err
    assert stub.requests == []


def test_all_urls_unreachable(refused_port, write_config, run):
    code, _, err = run(write_config([f"https://127.0.0.1:{refused_port}"]), "office", "status")
    assert code == 1
    assert "no URL reachable" in err


def test_unpinned_refuses_everything_but_fingerprint(stub, write_config, run):
    cfg = write_config([stub.url], pin="unpinned")
    code, _, err = run(cfg, "office", "status")
    assert code == 1 and "fingerprint" in err
    code, out, _ = run(cfg, "office", "fingerprint")
    assert code == 0
    assert f"{stub.url}\t{CERT_SHA256}\tno pin set" in out
    assert stub.requests == []


def test_fingerprint_reports_each_url(stub, refused_port, write_config, run):
    down = f"https://127.0.0.1:{refused_port}"
    code, out, _ = run(write_config([down, stub.url]), "office", "fingerprint", "--json")
    assert code == 0
    rows = json.loads(out)
    assert rows[0]["url"] == down and rows[0]["sha256"] is None and rows[0]["error"]
    assert rows[1] == {"url": stub.url, "sha256": CERT_SHA256, "matches_pin": True, "error": None}


def test_fingerprint_fails_when_no_url_answers(refused_port, write_config, run):
    assert run(write_config([f"https://127.0.0.1:{refused_port}"]), "office", "fingerprint")[0] == 1


# ----- status / list / screenshot


def test_status_json(stub, write_config, run):
    code, out, _ = run(write_config([stub.url]), "office", "status", "--json")
    assert code == 0
    assert json.loads(out) == {
        "kvm": "office", "type": "glkvm-rm1", "url": stub.url, "software": "kvmd 4.82",
        "video": {"signal": True, "width": 1920, "height": 1080},
        "keyboard_online": True, "mouse_online": True, "mouse_absolute": True, "active_port": None,
    }


def test_status_human_no_signal(stub, write_config, run):
    stub.routes[("GET", "/api/streamer")] = streamer(signal=False)
    code, out, _ = run(write_config([stub.url]), "office", "status")
    assert code == 0
    assert "NO SIGNAL" in out


def test_status_rejects_malformed_device_response(stub, write_config, run):
    stub.routes[("GET", "/api/hid")] = (200, "application/json", json.dumps({"ok": True, "result": {"keyboard": {}}}).encode())
    code, _, err = run(write_config([stub.url]), "office", "status")
    assert code == 1
    assert "unexpected response from GET /api/hid" in err


def test_list(stub, write_config, run):
    code, out, _ = run(write_config([stub.url]), "list", "--json")
    assert code == 0
    assert json.loads(out) == [{"name": "office", "type": "glkvm-rm1", "urls": [stub.url]}]
    assert stub.requests == []


def test_screenshot_saves_jpeg(stub, write_config, run, tmp_path):
    target = tmp_path / "shot.jpg"
    code, out, _ = run(write_config([stub.url]), "office", "screenshot", str(target))
    assert code == 0
    assert out.strip() == f"{target} 1920x1080"
    assert target.read_bytes() == make_jpeg(1920, 1080)
    snap = [r for r in stub.requests if r.path == "/api/streamer/snapshot"][0]
    assert snap.query == {"allow_offline": "0"}


@pytest.mark.parametrize("state", [streamer(online=False, signal=False), streamer(online=False, signal=True)])
def test_screenshot_refuses_without_signal(stub, write_config, run, tmp_path, monkeypatch, state):
    from kvmctl.devices import kvmd
    monkeypatch.setattr(kvmd, "_STREAM_START_S", 0.3)  # HDMI signal but capture offline: waited for, bounded
    stub.routes[("GET", "/api/streamer")] = state
    target = tmp_path / "shot.jpg"
    code, _, err = run(write_config([stub.url]), "office", "screenshot", str(target))
    assert code == 1
    assert "no video signal" in err
    assert not target.exists()


def test_screenshot_refuses_placeholder_sized_image(stub, write_config, run, tmp_path):
    stub.routes[("GET", "/api/streamer/snapshot")] = (200, "image/jpeg", make_jpeg(640, 480))
    target = tmp_path / "shot.jpg"
    code, _, err = run(write_config([stub.url]), "office", "screenshot", str(target))
    assert code == 1
    assert "640x480" in err
    assert not target.exists()


def test_screenshot_refuses_non_jpeg(stub, write_config, run, tmp_path):
    stub.routes[("GET", "/api/streamer/snapshot")] = (200, "image/jpeg", b"<html>")
    assert run(write_config([stub.url]), "office", "screenshot", str(tmp_path / "x.jpg"))[0] == 1


# ----- input: request construction


def test_type_sends_text_body_with_exact_limit(stub, write_config, run):
    code, out, _ = run(write_config([stub.url]), "office", "type", "héllo wörld\n")
    assert code == 0
    assert "keymap en-gb" in out  # the configured keymap
    (post,) = stub.posts()
    assert post.path == "/api/hid/print"
    assert post.query == {"limit": "12", "keymap": "en-gb"}
    assert post.body == "héllo wörld\n".encode()
    assert post.headers["Content-Type"] == "text/plain; charset=utf-8"


def test_type_keymap_option_overrides_config(stub, write_config, run):
    assert run(write_config([stub.url]), "office", "type", "--keymap", "en-us", "@")[0] == 0
    assert stub.posts()[0].query == {"limit": "1", "keymap": "en-us"}


def test_type_configured_keymap_missing_on_device_rejected(stub, write_config, run):
    code, _, err = run(write_config([stub.url], keymap="de"), "office", "type", "a")
    assert code == 1
    assert "keymap 'de' is not on the device" in err
    assert stub.posts() == []


def test_type_unknown_keymap_rejected_locally(stub, write_config, run):
    code, _, err = run(write_config([stub.url]), "office", "type", "--keymap", "xx", "a")
    assert code == 1
    assert "en-gb, en-us" in err
    assert stub.posts() == []


def test_type_refuses_when_keyboard_offline(stub, write_config, run):
    stub.routes[("GET", "/api/hid")] = hid(keyboard=False)
    code, _, err = run(write_config([stub.url]), "office", "type", "a")
    assert code == 1 and "keyboard is offline" in err
    assert stub.posts() == []


def test_key_chord_uses_send_shortcut(stub, write_config, run):
    code, _, _ = run(write_config([stub.url]), "office", "key", "ControlLeft", "AltLeft", "Delete")
    assert code == 0
    (post,) = stub.posts()
    assert post.path == "/api/hid/events/send_shortcut"
    assert post.query == {"keys": "ControlLeft,AltLeft,Delete"}


def test_single_key_also_released(stub, write_config, run):
    assert run(write_config([stub.url]), "office", "key", "ShiftLeft")[0] == 0
    (post,) = stub.posts()
    assert (post.path, post.query) == ("/api/hid/events/send_shortcut", {"keys": "ShiftLeft"})


def test_unknown_key_rejected_locally_with_list(stub, write_config, run):
    code, _, err = run(write_config([stub.url]), "office", "key", "ControlLeft", "Ctrl")
    assert code == 1
    assert "unknown key name(s): Ctrl" in err and "ArrowUp" in err
    assert stub.requests == []


def test_device_validation_error_is_reported(stub, write_config, run):
    stub.routes[("POST", "/api/hid/events/send_shortcut")] = (
        400, "application/json", json.dumps({"ok": False, "result": {"error": "ValidatorError", "error_msg": "Bad key"}}).encode())
    code, _, err = run(write_config([stub.url]), "office", "key", "KeyA")
    assert code == 1
    assert "HTTP 400: Bad key" in err


@pytest.mark.parametrize("x,y,to_x,to_y", [
    (0, 0, "-32768", "-32768"),
    (1919, 1079, "32767", "32767"),
    (960, 540, "17", "30"),
])
def test_move_maps_pixels_to_absolute_range(stub, write_config, run, x, y, to_x, to_y):
    assert run(write_config([stub.url]), "office", "move", str(x), str(y))[0] == 0
    (post,) = stub.posts()
    assert post.path == "/api/hid/events/send_mouse_move"
    assert post.query == {"to_x": to_x, "to_y": to_y}


def test_move_uses_device_resolution(stub, write_config, run):
    stub.routes[("GET", "/api/streamer")] = streamer(width=1280, height=720)
    assert run(write_config([stub.url]), "office", "move", "1279", "0")[0] == 0
    assert stub.posts()[0].query == {"to_x": "32767", "to_y": "-32768"}


@pytest.mark.parametrize("x,y", [("1920", "0"), ("0", "1080"), ("-1", "5")])
def test_move_outside_screen_rejected(stub, write_config, run, x, y):
    code, _, err = run(write_config([stub.url]), "office", "move", "--", x, y)
    assert code == 1 and "outside the screen" in err
    assert stub.posts() == []


def test_move_refused_in_relative_mode(stub, write_config, run):
    stub.routes[("GET", "/api/hid")] = hid(absolute=False)
    assert run(write_config([stub.url]), "office", "move", "5", "5")[0] == 1
    assert stub.posts() == []


def test_click_moves_then_presses_button(stub, write_config, run):
    assert run(write_config([stub.url]), "office", "click", "100", "200", "--button", "right")[0] == 0
    move, button = stub.posts()
    assert move.path == "/api/hid/events/send_mouse_move"
    assert move.query == {"to_x": str(to_absolute(100, 1920)), "to_y": str(to_absolute(200, 1080))}
    assert (button.path, button.query) == ("/api/hid/events/send_mouse_button", {"button": "right"})


def test_double_click(stub, write_config, run):
    assert run(write_config([stub.url]), "office", "click", "1", "1", "--double")[0] == 0
    assert [p.path for p in stub.posts()].count("/api/hid/events/send_mouse_button") == 2
    assert stub.posts()[-1].query == {"button": "left"}


def test_scroll_positive_is_down(stub, write_config, run):
    assert run(write_config([stub.url]), "office", "scroll", "3")[0] == 0
    (post,) = stub.posts()
    assert (post.path, post.query) == ("/api/hid/events/send_mouse_wheel", {"delta_x": "0", "delta_y": "-3"})


@pytest.mark.parametrize("dy", ["0", "128", "-128"])
def test_scroll_out_of_range_rejected(stub, write_config, run, dy):
    assert run(write_config([stub.url]), "office", "scroll", "--", dy)[0] == 1
    assert stub.posts() == []


def test_unknown_kvm_name(stub, write_config, run):
    code, _, err = run(write_config([stub.url]), "desk", "status")
    assert code == 1 and "no kvm named 'desk'" in err


# ----- streamer idle until a viewer connects (kvmd stops it when nobody watches)


def test_screenshot_starts_streamer_with_viewer_session(stub, write_config, run, tmp_path):
    stub.routes[("GET", "/api/streamer")] = idle_streamer
    target = tmp_path / "shot.jpg"
    code, out, _ = run(write_config([stub.url]), "office", "screenshot", str(target))
    assert code == 0, out
    assert stub.viewer_sessions == 1
    snap = [r for r in stub.requests if r.path == "/api/streamer/snapshot"][0]
    assert snap.viewers == 1
    ws = [r for r in stub.requests if r.path == "/api/ws"][0]
    assert ws.query == {"stream": "1"}
    assert ws.headers["X-KVMD-Passwd"] == PASSWORD


def test_no_viewer_session_when_streamer_already_running(stub, write_config, run, tmp_path):
    assert run(write_config([stub.url]), "office", "screenshot", str(tmp_path / "s.jpg"))[0] == 0
    assert stub.viewer_sessions == 0


def test_input_sent_after_viewer_session_closed(stub, write_config, run):
    stub.routes[("GET", "/api/streamer")] = idle_streamer
    assert run(write_config([stub.url]), "office", "click", "5", "5")[0] == 0
    assert stub.viewer_sessions == 1
    assert [p.viewers for p in stub.posts()] == [0, 0]


def test_status_reports_signal_via_viewer_session(stub, write_config, run):
    stub.routes[("GET", "/api/streamer")] = idle_streamer
    code, out, _ = run(write_config([stub.url]), "office", "status", "--json")
    assert code == 0
    assert json.loads(out)["video"] == {"signal": True, "width": 1920, "height": 1080}


def test_streamer_that_never_starts_is_an_error(stub, write_config, run, monkeypatch):
    from kvmctl.devices import kvmd
    monkeypatch.setattr(kvmd, "_STREAM_START_S", 0.3)
    stub.routes[("GET", "/api/streamer")] = ok({"streamer": None})
    code, _, err = run(write_config([stub.url]), "office", "status")
    assert code == 1
    assert "did not start" in err
