# kvmctl

A command-line tool for looking at and driving a computer through a network KVM, without a
browser. It is written for AI agents and for the owner. Each command makes its requests and
exits, so nothing is left running.

## Device types

Both supported devices run GL.iNet's fork of PiKVM `kvmd`, which reports version 4.82. They share
one implementation, `kvmctl/devices/kvmd.py`.

| `type` | Device | Machines |
|---|---|---|
| `glkvm-rm1` | GL.iNet GL-RM1 | one |
| `glkvm-rm4pe` | GL.iNet Comet X (GL-RM4PE), a four-port KVM | four, with one active at a time |

## Requirements

- Python 3.9 or later. kvmctl uses only the standard library and has no dependencies.
- Any OS that runs Python. kvmctl does nothing platform-specific. It has been developed and
  tested on macOS only. Linux and Windows should work but are untested.

## Install

Pick one of the following. kvmctl is on [PyPI](https://pypi.org/project/kvmctl/); releases are
also listed on the [releases page](https://github.com/itomkins/kvmctl/releases).

**As a tool, with uv or pipx** (Linux, Windows, or macOS outside the case described below):

```sh
uv tool install kvmctl
# or
pipx install kvmctl
```

This puts a `kvmctl` command on `PATH`. Run `uv tool upgrade kvmctl` or `pipx upgrade kvmctl`
to upgrade.

**From a clone** (no installer needed):

```sh
git clone https://github.com/itomkins/kvmctl
ln -s "$PWD/kvmctl/bin/kvmctl" ~/.local/bin/kvmctl   # macOS / Linux, with ~/.local/bin on PATH
```

`bin/kvmctl` is a thin launcher for the `kvmctl/` package. On Windows, run
`py -m kvmctl ...` from the clone's directory, or use the uv or pipx install.

### macOS: Local Network privacy

macOS Local Network privacy blocks a process that is not signed by Apple from reaching the LAN,
unless the app that started it has been granted Local Network access. When that happens, every
URL fails with `No route to host`. Homebrew, uv and pipx Pythons were blocked this way when
started from Claude Code. Apple-signed binaries such as `/usr/bin/python3` (Python 3.9.6) and
`/usr/bin/curl` are not blocked.

So the launcher's shebang is `#!/usr/bin/python3`, deliberately. If you hit `No route to host`
on a Mac, install from a clone with the symlink instead of with uv or pipx, or grant the app
that runs kvmctl Local Network access (System Settings → Privacy & Security → Local Network).
This is also why the code stays Python 3.9-compatible, and why the config is JSON: 3.9 has no
`tomllib`.

## Config

The config is `~/.config/kvmctl/config.json` in your home directory (on Windows,
`%USERPROFILE%\.config\kvmctl\config.json`), or whatever `--config PATH` points to. It
names a password file, so keep it readable only by you (`chmod 600` on macOS and Linux).
Loading is strict. An unknown key, a missing key, a duplicate key, a key that belongs to another
type, or a wrong type stops every command at startup.

```json
{
  "kvm": {
    "office": {
      "type": "glkvm-rm1",
      "urls": ["https://kvm-wifi.example.net", "https://kvm.example.net"],
      "user": "admin",
      "password_file": "/Users/you/.config/kvmctl/kvm.env",
      "password_key": "GLKVM1_PASSWORD",
      "tls_sha256": "1111111111111111111111111111111111111111111111111111111111111111",
      "keymap": "en-gb",
      "boot_menu_key": null
    },
    "quad": {
      "type": "glkvm-rm4pe",
      "urls": ["https://kvm-quad.example.net"],
      "user": "admin",
      "password_file": "/Users/you/.config/kvmctl/kvm.env",
      "password_key": "GLKVM2_PASSWORD",
      "tls_sha256": "2222222222222222222222222222222222222222222222222222222222222222",
      "ports": [
        {"name": "workstation", "keymap": "en-gb", "boot_menu_key": null},
        {"name": "node1", "keymap": "en-gb", "boot_menu_key": "F7"},
        {"name": "node2", "keymap": "en-gb", "boot_menu_key": "F7"},
        {"name": "node3", "keymap": "en-gb", "boot_menu_key": "F7"}
      ]
    }
  }
}
```

Keys every type has:

- **`type`**: one of the types in the table above.
- **`urls`**: tried in order. kvmctl moves to the next URL only when the connection itself fails
  (refused, timed out, host or network unreachable or down). Nothing has been sent at that point.
  A TLS error, a certificate mismatch or any HTTP error stops the run. Once a URL has answered,
  the rest of the run uses it. Stderr says which URL answered:
  `kvmctl: office: https://kvm-wifi.example.net answered (skipped ...)`. While a URL earlier in the
  list is down, each run can spend up to 4 s on its connect timeout.
- **`tls_sha256`**: these devices use self-signed certificates (CN=localhost, valid 1970–1979), so
  CA checks are off. In their place, the SHA-256 of the certificate the server presents must equal
  this pin. If it does not, kvmctl refuses before it sends any request or credentials. Colons and
  upper case are accepted. One pin covers all of an entry's URLs.
  - If a device ever re-signs its certificate, kvmctl refuses until the pin is updated: check
    with `kvmctl <name> fingerprint`.
  - For a new device, set the pin to `"unpinned"`. Only `fingerprint` runs while the entry is
    unpinned.
- **`password_file`** / **`password_key`**: the password file holds `KEY=VALUE` lines. A value is
  either bare or wrapped in single quotes (`KEY='value'`, which also lets a shell source the
  file); double quotes are refused. The password is read at run time. kvmctl never prints it, and
  never quotes lines from the file in its error messages.

Keys for `glkvm-rm1` only:

- **`keymap`**: the attached computer's keyboard layout. `type` uses it to turn characters into
  key presses. It is checked against the device's list (`GET /api/hid/keymaps`) each time `type`
  runs. The example's PC is `en-gb`.
- **`boot_menu_key`**: the key that opens the attached computer's firmware boot menu, for
  `bootmenu`, or `null` if it has none. It is a firmware property, not the KVM's: F7 on a
  mini PC with AMI firmware, commonly F11, F12, F8 or Escape elsewhere. Required, so a guess never
  stands in for it.

Keys for `glkvm-rm4pe` only. This type has no device-level `keymap`:

- **`ports`**: exactly four entries in port order. The first entry is port 1.
  - Each entry is `{"name": ..., "keymap": ..., "boot_menu_key": ...}`, with exactly those keys.
  - `name` is a lowercase identifier (`^[a-z][a-z0-9_-]*$`), unique within the device. It can't
    be all digits, so a name is never mistaken for a port number.
  - `keymap` is the keyboard layout of the machine on that port.
  - `boot_menu_key` is that machine's firmware boot-menu key, or `null` (see above).
  - In the example the ports are named `workstation`, `node1`, `node2`, `node3`. Name them after
    your own machines and set each one's layout. Names exist only in this file; kvmctl never
    pushes them to the device.

## Commands

Every command exits 0 on success. On failure it writes one line to stderr and exits 1; bad usage
exits 2. Screen coordinates are pixels of the current video resolution, which kvmctl reads from
the device each time.

```sh
kvmctl list [--json]                                  # configured KVMs (no network)
kvmctl office fingerprint [--json]                      # certificate SHA-256 per URL, vs the pin
kvmctl office status [--json]                           # URL, kvmd version, video signal, keyboard/mouse
kvmctl office screenshot /tmp/screen.jpg [--json]       # prints: /tmp/screen.jpg 1920x1080
kvmctl office move 960 540                              # pointer to screen pixel
kvmctl office click 960 540 [--button left|right|middle] [--double]
kvmctl office key ControlLeft AltLeft Delete            # chord: press in order, release in reverse
kvmctl office key Enter                                 # a single key, pressed and released
kvmctl office type 'hello world' [--keymap en-us]       # type text (configured keymap unless overridden)
kvmctl office scroll 3                                  # wheel: positive = down, negative = up (-- -3)
```

Commands for the four-port type:

```sh
kvmctl quad ports [--json]                            # number, name, ACTIVE, video link, keymap
kvmctl quad switch node1                              # or: switch 2. Make that port active
kvmctl quad status                                    # as above, plus "port  2 (node1) active"
kvmctl quad screenshot /tmp/s.jpg --on node1          # --on is required, see below
kvmctl quad key Enter --on node1                      # likewise type, move, click, scroll
kvmctl quad bootmenu --on node2 [--seconds 60]        # then reboot node2: see "bootmenu" below
```

- **`status`**: example output from a live single-port device:
  ```
  kvm       office (glkvm-rm1) via https://kvm-wifi.example.net
  software  kvmd 4.82
  video     signal 1920x1080
  keyboard  online
  mouse     online, absolute
  ```
  On a four-port device it adds a line such as `port      1 (workstation) active`. With `--json` this is
  `active_port`, which is `null` on a single-port device.
- **Video**: kvmd runs its video streamer only while a viewer is connected. When nobody is
  watching, it reports `streamer: null` and answers snapshots with 503. `status`, `screenshot`,
  `move` and `click` therefore open a viewer WebSocket (`/api/ws?stream=1`, the same thing the web
  UI does) until the streamer reports, which takes about 0.8 s and at most 8 s. Then they close
  it. kvmd stops the streamer by itself shortly afterwards. Input is always sent after the viewer
  has closed, because closing it makes kvmd clear its pending HID events.
- **`screenshot`**: fails, and saves nothing, if there is no video signal. It also fails if the
  JPEG's size differs from the source resolution, since that could be a placeholder image.
- **`key`**: takes web key names (`KeyA`, `Digit1`, `Enter`, `ArrowUp`, `ControlLeft`, `F5`, ...).
  An unknown name is rejected locally, and the error lists every valid name. The device has no
  endpoint that lists keys, so the list is copied from kvmd 4.82 source
  (`kvmd/keyboard/mappings.py`). Every key, even a single one, is sent with `send_shortcut`, which
  presses and then releases. kvmd's `send_key` without `state` presses a modifier and never
  releases it.
- **`type`**: the device converts characters to key presses using the configured keymap: the
  device's `keymap`, or on the four-port type the `--on` port's `keymap`. `--keymap` overrides it
  for one call. Either way, the keymap must be on the device's list. The device skips characters
  that are missing from the keymap and does not report them. kvmctl sends `limit=<length>`, so
  kvmd's default limit of 1024 characters cannot cut the text short without notice.
- **`scroll`**: the steps must be between 1 and 127 in either direction (kvmd would clamp larger
  values without saying so). It scrolls at the current pointer position, so `move` there first.

### Four-port: `ports`, `switch`, `--on`

- **`ports`**: lists all four ports with number (1–4), name, whether it is active, whether its
  HDMI input has a link, and its keymap. The device counts ports from 0; that numbering stays
  inside kvmctl.
- **`switch <name|number>`**: makes a port active. This changes the unit's local HDMI output, and
  it moves the keyboard and mouse to the other machine, so it interrupts whoever is using the
  unit.
  - kvmctl sends `POST /api/switch/set_active?port=N` with N counted from 0. The device answers
    only once the hardware switch is done (on the live device the whole command took about 4 s).
  - kvmctl then waits, for at most 20 s, until `GET /api/switch` reports that port active and
    synced and the video signal is present. It prints
    `switched to node1 (port 2) in 4.0 s; it is now the active machine`.
  - If the port is still not ready after 20 s, the command fails and says what is missing. That
    error message also says that the request was sent.
  - Switching to the port that is already active sends nothing:
    `workstation (port 1) is already the active port; nothing sent`.
  - Just after a switch, the new machine's mouse can report offline for a moment while its USB
    re-enumerates. Input commands refuse while that lasts.
- **`--on <name|number>`**: required for `screenshot`, `type`, `key`, `move`, `click` and
  `scroll` on this type. It is not accepted on a single-port type.
  - kvmctl checks that the named port is the active one immediately before every input request,
    before reading the screen, and again after taking a screenshot.
  - If it isn't, the command refuses and nothing is sent:
    `'quad': node1 (port 2) is not the active port (workstation (port 1) is); nothing sent. ...`.
  - It never switches by itself. Switching is a visible, slow, global action, so it is always an
    explicit `switch`.
  - Every result line names the machine acted on, e.g. `pressed Enter on node1 (port 2)`.

### `bootmenu`

Presses the machine's `boot_menu_key` every 0.25 s for `--seconds` (1..600, default 60). Start it,
then reboot or power on the machine by other means; kvmctl does neither. Afterwards, take a
screenshot to see whether the menu is up, and choose with `key ArrowDown`/`key Enter` (or `key
Escape` to boot the default).

Unlike `key`, it does not need the device to report the keyboard online. The device reports it
offline from the moment the machine resets until late in POST, yet the firmware hears keys sent
in that window. Measured on a mini PC with AMI firmware behind the GL-RM4PE (2026-11-30): `key F7` through
POST was refused as offline, while F7 sent regardless every 0.25 s brought up the boot menu three
times out of three, about 28 s after a `systemctl reboot`. It still checks before every press that
the port is the active one, and it refuses a machine whose `boot_menu_key` is `null`.

## What was tested on real hardware

**office (GL-RM1).** The attached PC runs a full-screen application, where key presses and clicks change
its settings. Live tests were therefore limited to read-only commands, pointer moves and
the single key `ShiftLeft`.

**quad (GL-RM4PE).** Unknown machines are attached. Live tests were limited to read-only
commands, the `--on` refusal, and, with the owner's agreement, one real switch to port 2 and back
to port 1.

| Command | office, live | quad, live | Local stub HTTPS server (tests/) |
|---|---|---|---|
| `list` | yes | yes | yes |
| `fingerprint` | yes (Wi-Fi URL; the wired URL was down) | yes | yes |
| `status` | yes | yes, active port shown | yes |
| `screenshot` | yes, 1920×1080 | yes, `--on` the active port, ports 1 and 2 | yes |
| `--on` a port that is not active | n/a | yes, refused, nothing sent | yes |
| `ports` | n/a | yes | yes |
| `switch` to the active port | n/a | yes, nothing sent | yes |
| `switch` to another port | n/a | yes: 1→2 in 4.0 s, 2→1 in 4.1 s | yes, including timeout and errors |
| `switch` to a port with no video | n/a | **untested on hardware**: all four ports had a link | yes |
| `move` | yes: 960,540 and 5,5, confirmed in screenshots | **untested on hardware** | yes |
| `key ShiftLeft` | yes, accepted; the screen did not change | **untested on hardware** | yes |
| `key` with any other key or a chord | **untested on hardware** | `key Enter` only, on `workstation` (2026-11-27); chords **untested on hardware** | yes |
| `type` | **untested on hardware** | yes, on `workstation` into a text editor with `en-gb` (2026-11-27): letters, digits and every symbol on the keyboard came out right | yes |
| `click` | **untested on hardware** | **untested on hardware** | yes |
| `scroll` | **untested on hardware** | **untested on hardware** | yes |
| `bootmenu` | **untested on hardware** (no `boot_menu_key`) | the method, 3/3 on `node2` (raw API, same requests); the command itself: refusal on `workstation` only | yes |

On the quad, `type` and `key Enter` were verified on `workstation` only; pointer move, click, scroll
and chords are untested on hardware, and nothing has been typed on the three `node` ports. For the untested commands, the single-port device was checked only for the route: a
`GET` to each returns 405, not 404, so the route exists. The request shapes follow kvmd 4.82
`kvmd/apps/kvmd/api/hid.py`. The switch API follows GL.iNet's source (github.com/gl-inet/glkvm,
`kvmd/apps/kvmd/api/switch.py` and `kvmd/apps/kvmd/switch/`).

The live tests ran the installed `kvmctl` on macOS, through the `~/.local/bin` symlink and under
`/usr/bin/python3`.

**Tests**: run `uv run --group dev pytest -q`. `.python-version` pins uv to 3.9. On macOS uv
picks `/usr/bin/python3`, so the tests run on the same interpreter as the tool; elsewhere uv
uses or downloads a 3.9. They also pass under
3.15, using `uv run --isolated --python 3.15 --group dev pytest -q`. Apple's Python has no pytest
of its own; uv puts pytest in a 3.9 virtualenv built from it. The tests run the real CLI and HTTPS
client against a real local TLS server (`tests/conftest.py`), which records every request. For
the four-port type, it simulates a switch whose port and video change over after a delay, a
switch that never completes, and a port that is not active.

## Adding a KVM

- **Another device of a supported type**:
  1. Add an entry under `"kvm"` with `"tls_sha256": "unpinned"` and the type's own keys
     (`keymap`, or `ports`).
  2. Run `kvmctl <name> fingerprint` and put the value it prints into the config.
  3. Run `kvmctl <name> status`.
- **A new type**:
  1. Write a subclass of `kvmctl.devices.base.Kvm` (or `MultiPortKvm` for a switch) in
     `kvmctl/devices/<type>.py`. It declares its own config keys (`SETTINGS_KEYS`,
     `parse_settings`). A kvmd-based device can extend `kvmd.KvmdKvm` and supply only its port
     handling.
  2. Register it in `DEVICE_TYPES` in `kvmctl/devices/__init__.py`. The commands in `cli.py` need
     no change.
  3. Don't add a type without checking the device's real API first.

## Removing it

```sh
uv tool uninstall kvmctl        # or: pipx uninstall kvmctl
# or, for a clone:
rm ~/.local/bin/kvmctl
rm -r /path/to/kvmctl

rm -r ~/.config/kvmctl          # the config
```

If you have installed an agent skill that wraps kvmctl, remove that as well. The password file
belongs to you and is not part of kvmctl.

## Licence

MIT: see [LICENSE](https://github.com/itomkins/kvmctl/blob/main/LICENSE).
