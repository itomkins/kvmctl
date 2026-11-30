"""The four-port type (glkvm-rm4pe): ports, switch and the --on guard, against the stub server."""

from __future__ import annotations

import json

import pytest

from conftest import SwitchSim, quad_routes
from kvmctl.devices import glkvm_rm4pe


@pytest.fixture
def sim(stub) -> SwitchSim:
    s = SwitchSim()
    stub.routes = quad_routes(s)
    return s


def switch_posts(stub):
    return [r for r in stub.posts() if r.path == "/api/switch/set_active"]


# ----- ports / status


def test_ports_human(stub, sim, write_quad_config, run):
    code, out, _ = run(write_quad_config([stub.url]), "quad", "ports")
    assert code == 0
    lines = out.splitlines()
    assert lines[0].startswith("1  desk") and "ACTIVE" in lines[0]
    assert lines[2].startswith("3  nas") and "video link no" in lines[2]
    assert "ACTIVE" not in lines[1]


def test_ports_json(stub, sim, write_quad_config, run):
    sim.active = 1
    code, out, _ = run(write_quad_config([stub.url]), "quad", "ports", "--json")
    assert code == 0
    ports = json.loads(out)
    assert ports[1] == {"number": 2, "name": "server", "active": True, "video_link": True, "keymap": "en-us"}
    assert [p["active"] for p in ports] == [False, True, False, False]


def test_ports_rejects_unexpected_device_model(stub, sim, write_quad_config, run):
    stub.routes[("GET", "/api/switch")] = lambda s: (200, "application/json", json.dumps({"ok": True, "result": {
        "model": {"ports": [{"channel": i} for i in range(3)]}, "video": {"links": [True] * 3},
        "summary": {"active_port": 0, "synced": True}}}).encode())
    code, _, err = run(write_quad_config([stub.url]), "quad", "ports")
    assert code == 1 and "port channels [0, 1, 2]" in err


def test_status_names_active_port(stub, sim, write_quad_config, run):
    sim.active = 3
    code, out, _ = run(write_quad_config([stub.url]), "quad", "status")
    assert code == 0 and "port      4 (lab) active" in out
    code, out, _ = run(write_quad_config([stub.url]), "quad", "status", "--json")
    assert json.loads(out)["active_port"]["name"] == "lab"


# ----- switch


@pytest.mark.parametrize("ref", ["server", "2"])
def test_switch_sends_and_waits_for_active_synced_and_video(stub, sim, write_quad_config, run, ref):
    code, out, _ = run(write_quad_config([stub.url]), "quad", "switch", ref)
    assert code == 0, out
    (post,) = switch_posts(stub)
    assert post.query == {"port": "1"}  # the device counts from 0
    assert sim.active == 1
    assert out.startswith("switched to server (port 2) in ")
    seconds = float(out.split(" in ")[1].split(" s")[0])
    assert seconds >= sim.delay
    # it polled after sending, holding a viewer open so the streamer runs
    after = stub.requests[stub.requests.index(post) + 1:]
    assert any(r.path == "/api/switch" for r in after)
    assert any(r.path == "/api/ws" for r in after)


def test_switch_to_active_port_sends_nothing(stub, sim, write_quad_config, run):
    code, out, _ = run(write_quad_config([stub.url]), "quad", "switch", "desk")
    assert code == 0
    assert out.strip() == "desk (port 1) is already the active port; nothing sent"
    assert stub.posts() == []


def test_switch_that_never_completes_fails_bounded(stub, sim, write_quad_config, run, monkeypatch):
    monkeypatch.setattr(glkvm_rm4pe, "_SWITCH_SETTLE_S", 0.6)
    sim.never = True
    code, _, err = run(write_quad_config([stub.url]), "quad", "switch", "lab")
    assert code == 1
    assert "switch to lab (port 4) sent, but after 0.6 s: active port is 1, synced false, video signal no" in err
    assert len(switch_posts(stub)) == 1  # no retry


@pytest.mark.parametrize("ref,message", [("5", "port number must be 1..4"), ("0", "port number must be 1..4"),
                                         ("printer", "no port named 'printer'")])
def test_switch_bad_port_sends_nothing(stub, sim, write_quad_config, run, ref, message):
    code, _, err = run(write_quad_config([stub.url]), "quad", "switch", ref)
    assert code == 1 and message in err
    assert stub.posts() == []


def test_switch_device_error_reported(stub, sim, write_quad_config, run):
    stub.routes[("POST", "/api/switch/set_active")] = (
        500, "application/json", json.dumps({"ok": False, "result": {"error": "DeviceError", "error_msg": "boom"}}).encode())
    code, _, err = run(write_quad_config([stub.url]), "quad", "switch", "2")
    assert code == 1 and "HTTP 500: boom" in err


# ----- the --on guard


@pytest.mark.parametrize("args", [["screenshot", "x.jpg"], ["type", "a"], ["key", "KeyA"], ["move", "1", "1"],
                                  ["click", "1", "1"], ["scroll", "1"]])
def test_on_is_required_on_quad(stub, sim, write_quad_config, run, args):
    with pytest.raises(SystemExit) as e:
        run(write_quad_config([stub.url]), "quad", *args)
    assert e.value.code == 2
    assert stub.requests == []


def test_on_not_accepted_on_single_port(stub, write_config, run):
    with pytest.raises(SystemExit) as e:
        run(write_config([stub.url]), "office", "key", "KeyA", "--on", "1")
    assert e.value.code == 2


def test_ports_and_switch_not_offered_on_single_port(stub, write_config, run):
    with pytest.raises(SystemExit):
        run(write_config([stub.url]), "office", "switch", "1")


@pytest.mark.parametrize("args", [["key", "KeyA"], ["type", "a"], ["move", "5", "5"], ["click", "5", "5"],
                                  ["scroll", "1"]])
def test_input_refused_when_on_is_not_active(stub, sim, write_quad_config, run, args):
    code, _, err = run(write_quad_config([stub.url]), "quad", *args, "--on", "server")
    assert code == 1
    assert "server (port 2) is not the active port (desk (port 1) is); nothing sent" in err
    assert stub.posts() == []


def test_screenshot_refused_when_on_is_not_active(stub, sim, write_quad_config, run, tmp_path):
    target = tmp_path / "s.jpg"
    code, _, err = run(write_quad_config([stub.url]), "quad", "screenshot", str(target), "--on", "4")
    assert code == 1 and "lab (port 4) is not the active port" in err
    assert not target.exists()
    assert not any(r.path == "/api/streamer/snapshot" for r in stub.requests)


def test_screenshot_refused_if_port_changes_during_snapshot(stub, sim, write_quad_config, run, tmp_path):
    def snapshot_then_switch(s):
        sim.active = 2
        return 200, "image/jpeg", __import__("conftest").make_jpeg(1920, 1080)
    stub.routes[("GET", "/api/streamer/snapshot")] = snapshot_then_switch
    target = tmp_path / "s.jpg"
    code, _, err = run(write_quad_config([stub.url]), "quad", "screenshot", str(target), "--on", "desk")
    assert code == 1 and "desk (port 1) is not the active port (nas (port 3) is)" in err
    assert not target.exists()


def test_input_on_active_port_names_machine_and_checks_right_before(stub, sim, write_quad_config, run):
    code, out, _ = run(write_quad_config([stub.url]), "quad", "key", "KeyA", "--on", "desk")
    assert code == 0
    assert out.strip() == "pressed KeyA on desk (port 1)"
    (post,) = stub.posts()
    assert stub.requests[stub.requests.index(post) - 1].path == "/api/switch"


def test_click_checks_before_every_input_request(stub, sim, write_quad_config, run):
    code, out, _ = run(write_quad_config([stub.url]), "quad", "click", "5", "5", "--double", "--on", "1")
    assert code == 0 and out.strip() == "double-clicked left at 5,5 on desk (port 1)"
    posts = stub.posts()
    assert len(posts) == 3
    for p in posts:
        assert stub.requests[stub.requests.index(p) - 1].path == "/api/switch"


def test_screenshot_on_active_port(stub, sim, write_quad_config, run, tmp_path):
    target = tmp_path / "s.jpg"
    code, out, _ = run(write_quad_config([stub.url]), "quad", "screenshot", str(target), "--on", "desk")
    assert code == 0 and out.strip() == f"{target} 1920x1080 on desk (port 1)"


def test_type_uses_port_keymap(stub, sim, write_quad_config, run):
    sim.active = 1
    code, out, _ = run(write_quad_config([stub.url]), "quad", "type", "hi", "--on", "server")
    assert code == 0 and out.strip() == "typed 2 characters with keymap en-us on server (port 2)"
    assert stub.posts()[0].query == {"limit": "2", "keymap": "en-us"}


def test_type_keymap_option_overrides_port_keymap(stub, sim, write_quad_config, run):
    sim.active = 1
    assert run(write_quad_config([stub.url]), "quad", "type", "hi", "--on", "2", "--keymap", "en-gb")[0] == 0
    assert stub.posts()[0].query["keymap"] == "en-gb"


# ----- bootmenu


def shortcut_posts(stub):
    return [r for r in stub.posts() if r.path == "/api/hid/events/send_shortcut"]


def test_bootmenu_presses_the_ports_key_even_while_keyboard_offline(stub, sim, write_quad_config, run):
    from conftest import hid
    sim.active = 1
    stub.routes[("GET", "/api/hid")] = hid(keyboard=False)
    code, out, _ = run(write_quad_config([stub.url]), "quad", "bootmenu", "--on", "server", "--seconds", "1")
    assert code == 0, out
    posts = shortcut_posts(stub)
    assert len(posts) >= 2 and all(dict(p.query)["keys"] == "F7" for p in posts)
    assert "pressed F7" in out and "on server (port 2)" in out and "never reported online" in out


def test_bootmenu_refuses_a_port_without_boot_menu_key(stub, sim, write_quad_config, run):
    code, _, err = run(write_quad_config([stub.url]), "quad", "bootmenu", "--on", "desk", "--seconds", "1")
    assert code == 1 and "no boot_menu_key" in err and shortcut_posts(stub) == []


def test_bootmenu_refuses_unless_port_active(stub, sim, write_quad_config, run):
    code, _, err = run(write_quad_config([stub.url]), "quad", "bootmenu", "--on", "lab", "--seconds", "1")
    assert code == 1 and "not the active port" in err and shortcut_posts(stub) == []


def test_bootmenu_bounds_seconds(stub, sim, write_quad_config, run):
    sim.active = 1
    code, _, err = run(write_quad_config([stub.url]), "quad", "bootmenu", "--on", "server", "--seconds", "0.5")
    assert code == 1 and "seconds must be 1..600" in err and shortcut_posts(stub) == []
