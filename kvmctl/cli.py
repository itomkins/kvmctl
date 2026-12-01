"""Command line: kvmctl [--config PATH] list | <kvm-name> <command> ...

Each run makes its requests and exits; nothing is left running.
Exit 0 on success, 1 on a failure (one line on stderr), 2 on bad usage.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config
from .devices import DEVICE_TYPES, open_kvm
from .devices.base import MOUSE_BUTTONS, Kvm, MultiPortKvm, Port
from .errors import KvmctlError

COMMANDS = ("status", "screenshot", "type", "key", "move", "click", "scroll", "bootmenu", "fingerprint")
MULTI_PORT_COMMANDS = ("ports", "switch")
ON_COMMANDS = ("screenshot", "type", "key", "move", "click", "scroll", "bootmenu")  # need --on on a multi-port type


def _top_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kvmctl",
        description="Look at and drive a computer through a network KVM.",
        epilog=f"commands: list, or <kvm-name> one of {', '.join(COMMANDS)}; on a multi-port KVM also "
        f"{', '.join(MULTI_PORT_COMMANDS)}, and --on <port> for {', '.join(ON_COMMANDS)}. "
        "`kvmctl <kvm-name> <command> --help` for each.",
    )
    p.add_argument("--config", type=Path, default=config.DEFAULT_PATH, help=f"config file (default {config.DEFAULT_PATH})")
    p.add_argument("target", help="`list`, or a configured KVM name")
    p.add_argument("args", nargs=argparse.REMAINDER, help="command and its arguments")
    return p


def _command_parser(name: str, multi_port: bool) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=f"kvmctl {name}")
    sub = p.add_subparsers(dest="command", required=True, metavar="command")
    parsers = {}

    s = sub.add_parser("status", help="reachable URL, software version, video signal, keyboard/mouse")
    s.add_argument("--json", action="store_true")

    s = parsers["screenshot"] = sub.add_parser("screenshot", help="save the current screen as JPEG")
    s.add_argument("file", type=Path)
    s.add_argument("--json", action="store_true")

    s = parsers["type"] = sub.add_parser("type", help="type text (characters missing from the keymap are skipped by the device)")
    s.add_argument("text")
    s.add_argument("--keymap", help="override the configured keymap (the target computer's keyboard layout)")

    s = parsers["key"] = sub.add_parser("key", help="press keys together, then release (web key names, e.g. ControlLeft AltLeft Delete)")
    s.add_argument("keys", nargs="+")

    s = parsers["move"] = sub.add_parser("move", help="move the pointer to screen pixel x y")
    s.add_argument("x", type=int)
    s.add_argument("y", type=int)

    s = parsers["click"] = sub.add_parser("click", help="move to screen pixel x y and click")
    s.add_argument("x", type=int)
    s.add_argument("y", type=int)
    s.add_argument("--button", choices=MOUSE_BUTTONS, default="left")
    s.add_argument("--double", action="store_true")

    s = parsers["scroll"] = sub.add_parser("scroll", help="wheel steps at the pointer: positive down, negative up")
    s.add_argument("dy", type=int)

    s = parsers["bootmenu"] = sub.add_parser(
        "bootmenu", help="press the machine's boot_menu_key every 0.25 s for SECONDS, even while the device "
                         "reports the keyboard offline; start it, then reboot or power on the machine")
    s.add_argument("--seconds", type=float, default=60.0, help="how long to keep pressing (1..600, default 60)")

    s = sub.add_parser("fingerprint", help="TLS certificate SHA-256 each URL presents (works without a pin)")
    s.add_argument("--json", action="store_true")

    if multi_port:
        s = sub.add_parser("ports", help="the ports: number, name, active, video link")
        s.add_argument("--json", action="store_true")
        s = sub.add_parser("switch", help="make a port active (changes the unit's local display; takes seconds)")
        s.add_argument("port", help="port name or number (1..)")
        for command in ON_COMMANDS:
            parsers[command].add_argument(
                "--on", required=True, metavar="PORT",
                help="the machine (port name or number) this is for; refused unless it is the active port")
    return p


def _list(kvms: dict[str, config.KvmConfig], argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="kvmctl list")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    if args.json:
        print(json.dumps([{"name": k.name, "type": k.type, "urls": list(k.urls)} for k in kvms.values()], indent=2))
    else:
        for k in kvms.values():
            print(f"{k.name}\t{k.type}\t{' '.join(k.urls)}")
    return 0


def _fingerprint(kvm: Kvm, cfg: config.KvmConfig, as_json: bool) -> int:
    results = kvm.fingerprints()
    rows = []
    for f in results:
        matches = None if f.sha256 is None or cfg.tls_sha256 is None else f.sha256 == cfg.tls_sha256
        rows.append({"url": f.url, "sha256": f.sha256, "matches_pin": matches, "error": f.error})
    if as_json:
        print(json.dumps(rows, indent=2))
    else:
        for r in rows:
            if r["error"] is not None:
                print(f"{r['url']}\tERROR {r['error']}")
            else:
                pin = {None: "no pin set", True: "matches pin", False: "DOES NOT match pin"}[r["matches_pin"]]
                print(f"{r['url']}\t{r['sha256']}\t{pin}")
        answered = {r["sha256"] for r in rows if r["sha256"] is not None}
        if len(answered) > 1:
            print("note: the URLs present different certificates")
    if not any(r["sha256"] for r in rows):
        raise KvmctlError(f"kvm '{cfg.name}': no URL presented a certificate")
    return 0


def _port_json(port: Port) -> dict[str, object]:
    return {"number": port.number, "name": port.name, "active": port.active,
            "video_link": port.video_link, "keymap": port.keymap}


def _on(machine: str | None) -> str:
    return "" if machine is None else f" on {machine}"


def _run(kvm: Kvm, cfg: config.KvmConfig, args: argparse.Namespace) -> int:
    on = getattr(args, "on", None)
    if args.command == "ports":
        assert isinstance(kvm, MultiPortKvm)
        ports = kvm.ports()
        if args.json:
            print(json.dumps([_port_json(p) for p in ports], indent=2))
        else:
            for p in ports:
                print(f"{p.number}  {p.name:<16} {'ACTIVE' if p.active else '      '}  "
                      f"video link {'yes' if p.video_link else 'no '}  keymap {p.keymap}")
        return 0
    if args.command == "switch":
        assert isinstance(kvm, MultiPortKvm)
        done = kvm.switch(args.port)
        if done.sent:
            print(f"switched to {done.port.label} in {done.seconds:.1f} s; it is now the active machine")
        else:
            print(f"{done.port.label} is already the active port; nothing sent")
        return 0
    if args.command == "fingerprint":
        return _fingerprint(kvm, cfg, args.json)
    if args.command == "status":
        s = kvm.status()
        if args.json:
            print(json.dumps({
                "kvm": cfg.name, "type": cfg.type, "url": s.url, "software": s.software,
                "video": {"signal": s.video.signal, "width": s.video.width, "height": s.video.height},
                "keyboard_online": s.keyboard_online, "mouse_online": s.mouse_online,
                "mouse_absolute": s.mouse_absolute,
                "active_port": None if s.active_port is None else _port_json(s.active_port),
            }, indent=2))
        else:
            video = f"signal {s.video.width}x{s.video.height}" if s.video.signal else "NO SIGNAL"
            print(f"kvm       {cfg.name} ({cfg.type}) via {s.url}")
            print(f"software  {s.software}")
            print(f"video     {video}")
            print(f"keyboard  {'online' if s.keyboard_online else 'OFFLINE'}")
            print(f"mouse     {'online' if s.mouse_online else 'OFFLINE'}, {'absolute' if s.mouse_absolute else 'relative'}")
            if s.active_port is not None:
                print(f"port      {s.active_port.number} ({s.active_port.name}) active")
        return 0
    if args.command == "screenshot":
        shot = kvm.screenshot(on)
        path = args.file.resolve()
        try:
            path.write_bytes(shot.jpeg)
        except OSError as e:
            raise KvmctlError(f"cannot write {path}: {e.strerror}") from None
        if args.json:
            print(json.dumps({"path": str(path), "width": shot.width, "height": shot.height, "machine": shot.machine}))
        else:
            print(f"{path} {shot.width}x{shot.height}{_on(shot.machine)}")
        return 0
    if args.command == "type":
        keymap, machine = kvm.type_text(on, args.text, args.keymap)
        print(f"typed {len(args.text)} characters with keymap {keymap}{_on(machine)}")
        return 0
    if args.command == "key":
        machine = kvm.press_keys(on, args.keys)
        print(f"pressed {'+'.join(args.keys)}{_on(machine)}")
        return 0
    if args.command == "move":
        machine = kvm.move(on, args.x, args.y)
        print(f"moved to {args.x},{args.y}{_on(machine)}")
        return 0
    if args.command == "click":
        machine = kvm.click(on, args.x, args.y, args.button, args.double)
        print(f"{'double-' if args.double else ''}clicked {args.button} at {args.x},{args.y}{_on(machine)}")
        return 0
    if args.command == "bootmenu":
        done = kvm.boot_menu(on, args.seconds)
        online = "never reported online" if done.keyboard_online_at is None else f"last came online at {done.keyboard_online_at:g} s"
        print(f"pressed {done.key} {done.sent} times over {done.seconds:g} s{_on(done.machine)}; keyboard {online}. "
              "Take a screenshot to see whether the boot menu is up")
        return 0
    if args.command == "scroll":
        machine = kvm.scroll(on, args.dy)
        print(f"scrolled {args.dy} {'down' if args.dy > 0 else 'up'}{_on(machine)}")
        return 0
    raise AssertionError(f"unhandled command {args.command}")


def main(argv: list[str]) -> int:
    top = _top_parser().parse_args(argv)
    try:
        kvms = config.load(top.config)
        if top.target == "list":
            return _list(kvms, top.args)
        if top.target not in kvms:
            raise KvmctlError(f"no kvm named {top.target!r} in {top.config} (configured: {', '.join(kvms)})")
        cfg = kvms[top.target]
        multi_port = issubclass(DEVICE_TYPES[cfg.type], MultiPortKvm)
        args = _command_parser(top.target, multi_port).parse_args(top.args)
        return _run(open_kvm(cfg), cfg, args)
    except KvmctlError as e:
        print(f"kvmctl: {e}", file=sys.stderr)
        return 1


def console() -> int:
    """Entry point for the installed `kvmctl` command and `python -m kvmctl`."""
    return main(sys.argv[1:])
