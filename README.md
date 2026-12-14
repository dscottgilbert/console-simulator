# console-simulator

Simulate network device serial consoles for testing console servers and
console automation, with no device hardware.

`console_sim.py` emulates a Cisco IOS / IOS-XE serial console, and can replay
recorded console output for other vendors (see Recorded profiles). It is intended
as a test target for console servers and tools that connect to a device's serial
console.

## Features

- Runs on a real serial port (via pyserial) or on a TCP port (for testing with `telnet` / `nc`)
- Cisco-style console behaviour:
  - "Press RETURN to get started" and User Access Verification
  - Username/Password, line password, or no login; enable secret
  - User EXEC, privileged EXEC and config prompts
  - Command abbreviation, `?` help, Tab completion
  - `--More--` paging, `% Invalid input detected at '^' marker.`
  - Ctrl-C / Ctrl-Z handling
  - Output filters (`| include`, `exclude`, `begin`, `section`, `count`)
- Built-in device profiles with realistic `show version`, `show inventory`,
  `show running-config`, etc.
- Profiles can be dumped to JSON, edited, and loaded back; custom command output
  can be added per profile
- Logs every command received and flags commands it does not know. It also notices
  non-ASCII bytes (the console server probing at a different baud rate) and, on
  serial, changes in the modem control lines
- Prints a summary of unsupported commands when it exits
- Recorded (verbatim) profiles replay captured console output for other vendors
- Boot replay and power cycles, with DTR and RTS dropped while the device is off
- Move mode: one simulated device moved between several console ports
- An HTTP control API, so scripts and demos can unplug, plug, move and
  power-cycle the device without anyone at the rack

New to the tool? The [User Guide](docs/user-guide.md) walks through setup,
cabling, profiles and scripted demos step by step.

## Requirements

- Python 3.8+
- [pyserial](https://pypi.org/project/pyserial/), only needed for serial mode:

  ```
  pip install pyserial
  ```

## Quick start

```bash
# Real serial port (e.g. a USB-serial adapter cabled to the console server)
python3 console_sim.py --port /dev/ttyUSB0 --baud 9600 --profile c9300

# Windows, 115200 baud, no login
python3 console_sim.py --port COM3 --baud 115200 --login none

# TCP mode, no hardware needed
python3 console_sim.py --tcp 2323
telnet localhost 2323

# One device across two console ports, driven by the control API
python3 console_sim.py --port /dev/ttyUSB0 --port /dev/ttyUSB1 --api 8765
curl -s -X POST localhost:8765/move -H 'Content-Type: application/json' -d '{"port": 1}'
```

Press Return once connected to start the session. The default credentials are
username `cisco`, password `cisco`, enable secret `cisco`.

## Built-in profiles

| Name      | Device                        | PID               | Version |
|-----------|-------------------------------|-------------------|---------|
| `c2960x`  | Catalyst 2960-X switch, IOS   | WS-C2960X-48FPD-L | 15.2(7)E8 |
| `isr4331` | ISR 4331 router, IOS-XE       | ISR4331/K9        | 17.6.5  |
| `c9300`   | Catalyst 9300 switch, IOS-XE  | C9300-48P         | 17.9.4a |

List them with `--list-profiles`. The default is `c9300`.

### Custom profiles

Dump a built-in profile to JSON, edit it, and load it back:

```bash
python3 console_sim.py --dump-profile isr4331 > my_router.json
python3 console_sim.py --port /dev/ttyUSB0 --profile-file my_router.json
```

The JSON file's `base` key selects the built-in profile to start from; any other
keys override that profile's values (hostname, serial, version, interfaces,
inventory, and so on).

To add output for extra commands, put them in the `commands` map:

```json
{
  "base": "c9300",
  "hostname": "LAB-SW1",
  "commands": {
    "show environment": "Switch 1 FAN is OK\nSwitch 1 TEMPERATURE is OK\n"
  }
}
```

`--hostname` and `--serial` override the profile from the command line.
Custom command output can use `{hostname}` and `{serial}` placeholders, so the
same profile can run as several devices, or keep one identity across ports.

### Console text

These optional profile keys replace the built-in Cisco console text:

| Key                   | Used for                                               |
|-----------------------|--------------------------------------------------------|
| `connect_text`        | Printed when a session starts (MOTD, banner)           |
| `login_banner`        | Printed before the username or password prompt         |
| `username_prompt`     | Default `Username: `                                   |
| `password_prompt`     | Default `Password: `                                   |
| `login_failed_text`   | Printed after a failed login                           |
| `login_success_text`  | Printed after a successful login, before the prompt     |
| `session_end_text`    | Printed on logout or exec-timeout                      |

`line_privilege` sets the privilege level for `--login none` (1 or 15). The
`--line-privilege` option overrides it.

### Recorded (verbatim) profiles

A profile with `"engine": "verbatim"` replays recorded output for any vendor,
not only Cisco. It needs `hostname`, `prompt` and `commands`:

```json
{
  "engine": "verbatim",
  "hostname": "EDGE-1",
  "serial": "ABC1234567",
  "prompt": "admin@{hostname}> ",
  "enable_prompt": "{hostname}# ",
  "connect_text": "\r\n{hostname} (ttyu0)\r\n",
  "unknown_command_text": "unknown command.\r\n",
  "logout_commands": ["exit", "logout", "quit"],
  "commands": {
    "show version": "Hostname: {hostname}\nModel: example-1000\nSerial: {serial}\n"
  }
}
```

| Key                    | Used for                                                    | Default |
|------------------------|-------------------------------------------------------------|---------|
| `hostname`             | Device name, also `{hostname}` in text (required)           |         |
| `prompt`               | CLI prompt (required)                                       |         |
| `commands`             | Map of command to recorded output (required)                |         |
| `serial`               | Serial number, also `{serial}` in text                      |         |
| `enable_prompt`        | Prompt at privilege 15                                      | `prompt` |
| `unknown_command_text` | Reply to a command not in `commands`; `{command}` is the command typed | `% Unknown command: {command}` |
| `logout_commands`      | Commands that end the session                               | `exit`, `logout`, `quit` |

The console text keys above, and the boot keys under Power cycle and boot replay,
work here too.

Commands match exactly, then with any `| ...` suffix ignored, then by unique
abbreviation (`sh ver` matches `show version`). There is no config mode, paging,
`?` help or Tab completion in this engine, and no `enable` command: a session runs
at privilege 15 only through `--privilege 15` (with `--login local`) or
`--line-privilege 15` (with `--login none`). Login, the session-end text and
logging work as in the Cisco engine.

### Profile pack

`profiles/` holds ready-to-use profiles for other vendors' consoles:

| File | Device | Engine |
|---|---|---|
| `c9200l-24p-4g.json` | Cisco Catalyst 9200L-24P-4G, IOS-XE 17.9 | verbatim |
| `c3560cg-8tc.json` | Cisco Catalyst 3560CG-8TC, IOS 15.2 | Cisco (`base` c2960x) |
| `n9k-c93180yc-fx3.json` | Cisco Nexus 93180YC-FX3, NX-OS 10.4 | verbatim |
| `qfx10002-72q.json` | Juniper QFX10002-72Q, Junos 23.4 | verbatim |
| `dcs-7050sx3-48yc8.json` | Arista 7050SX3-48YC8, EOS 4.29 | verbatim |
| `aoscx-6300m-48g-4sfp56.json` | HPE Aruba 6300M, AOS-CX 10.13 | verbatim |
| `fortigate-60f.json` | Fortinet FortiGate 60F, FortiOS 7.4 | verbatim |
| `slc9016-16u-16e.json` | Lantronix SLC9016-16U-16E console server, 9.7.0.2R1 | verbatim |
| `slc8032.json` | Lantronix SLC8032 console server, 9.7.0.6R4 | verbatim |
| `emg7500.json` | Lantronix EMG7500 edge management gateway, 9.7.0.2R3 | verbatim |
| `sm24tbt4xpa.json` | Lantronix SM24TBT4XPA managed switch, 8.50 | verbatim |

```
python3 console_sim.py --tcp 2323 --profile-file profiles/qfx10002-72q.json
```

Six are derived from Apache-2.0 test data in Oxidized, ntc-templates and Unicon; the
3560CG and the four Lantronix profiles were recorded from lab hardware with the capture
kit and scrubbed. The Lantronix console server profiles use the SLC login (`login:`)
and `[hostname]>` prompt. Each profile's `provenance` block
records its source and what was changed, and `profiles/THIRD_PARTY_NOTICES.md` has the
attributions. Every profile passes `--check-profile` and `--selftest`.

### Capture kit

`tools/capture/` records a real device's console into a recorded profile, over a
serial port, SSH to a console server port, or TCP. It has read-only command lists for
IOS, IOS-XE, NX-OS, Junos, EOS, AOS-CX, AOS-Switch, TP-Link JetStream, Lantronix SLC
and EMG, and the Lantronix SM24TBT4XPA, paces and
resends commands for slow consoles, stops on a refused login, and scrubs hostnames,
serials, MAC and IP addresses, users, neighbor names and secrets before anything
leaves the lab. See [tools/capture/README.md](tools/capture/README.md).

```
python3 tools/capture/capture.py --vendor junos --serial /dev/ttyUSB0 --out junos-ex2300
```

## Command-line options

**Where to listen** (one required)

| Option        | Description                                  | Default     |
|---------------|----------------------------------------------|-------------|
| `--port DEV`  | Serial device, e.g. `/dev/ttyUSB0` or `COM3`; repeat for move mode |             |
| `--tcp PORT`  | Listen on a TCP port instead; repeat for move mode |             |
| `--bind ADDR` | TCP bind address                             | `127.0.0.1` |

**Serial settings**

| Option                    | Description                   | Default |
|---------------------------|-------------------------------|---------|
| `--baud`                  | Baud rate                     | `9600`  |
| `--bytesize`              | 5, 6, 7 or 8                  | `8`     |
| `--parity`                | `N`, `E`, `O`, `M` or `S`     | `N`     |
| `--stopbits`              | 1, 1.5 or 2                   | `1`     |
| `--xonxoff`               | Software flow control         | off     |
| `--rtscts`                | Hardware flow control         | off     |
| `--no-dtr` / `--no-rts`   | Leave DTR / RTS deasserted    | asserted |
| `--wait-for-port`         | A serial port that isn't there, or goes away, is retried every 2 s instead of stopping the simulator | off |
| `--pin-adapter`           | Linux: open each port only on the USB adapter it first opened on (implies `--wait-for-port`) | off |

With `--wait-for-port` the simulator starts even if a USB adapter isn't plugged in,
and keeps running when one is pulled: the session on that port ends, and the port
opens again when the adapter is back. `GET /status` shows `"waiting": true` for a
port in that state. The device keeps its state meanwhile (the port it's cabled to,
config changes, uptime).

`/dev/ttyUSB0` style names can move to another adapter when adapters come and go.
`--pin-adapter` remembers the first adapter each port opened on (vendor and product
ID, serial number, and the USB socket it's in, from sysfs) and won't open the port
on any other. `/dev/serial/by-id/...` and `/dev/serial/by-path/...` names work too.
Adapters with no serial number of their own (many clones) all get the same by-id
name, so for those use the by-path name, which follows the USB socket.

**Device**

| Option                | Description                                  |
|-----------------------|----------------------------------------------|
| `--profile NAME`      | Built-in profile (default `c9300`)           |
| `--profile-file FILE` | JSON profile                                 |
| `--hostname NAME`     | Override profile hostname                    |
| `--serial SN`         | Override profile serial number               |
| `--list-profiles`     | List built-in profiles and exit              |
| `--dump-profile NAME` | Print a profile as JSON and exit             |
| `--check-profile FILE`| Check a JSON profile and replay its commands, then exit 0 (ok) or 1 (refused) |

**Console login**

| Option            | Description                                                         | Default |
|-------------------|---------------------------------------------------------------------|---------|
| `--login MODE`    | `none` = straight to prompt, `line` = Password only, `local` = Username/Password | `local` |
| `--username`      | Login username                                                      | `cisco` |
| `--password`      | Login / line password                                               | `cisco` |
| `--password-file FILE` | Read the password from the first line of a file (or set `CONSOLE_SIM_PASSWORD`) | |
| `--privilege`     | Privilege level after login (1 or 15)                               | `1`     |
| `--line-privilege`| Privilege level with `--login none` (1 or 15)                       | profile, else `1` |
| `--enable-secret` | Enable secret (`''` = enable without a password)                    | `cisco` |
| `--enable-secret-file FILE` | Read the enable secret from a file (or set `CONSOLE_SIM_ENABLE_SECRET`); an empty file = enable without a password | |
| `--exec-timeout`  | Minutes of inactivity before logout (0 = never)                     | `0`     |

A password given with `--password` shows in `ps` and the process list. The file and
environment forms keep it off the command line. The order is: the option, the file,
the environment variable, then the default.

**Power and boot**

| Option                    | Description                                              | Default |
|---------------------------|----------------------------------------------------------|---------|
| `--boot`                  | Replay the profile's `boot_text` at start                | off     |
| `--boot-duration SECONDS` | Spread `boot_text` over this many seconds                | profile |
| `--off-seconds SECONDS`   | How long a power cycle (`SIGUSR1`) keeps the device off  | `3`     |

**Move mode and control API**

| Option                  | Description                                                  | Default     |
|-------------------------|--------------------------------------------------------------|-------------|
| `--active INDEX`        | Port the device starts cabled to                             | `0`         |
| `--start-unplugged`     | Start cabled to no port; a plug with no port then uses `--active` | off    |
| `--move-gap SECONDS`    | Default time a move leaves the device unplugged              | `2`         |
| `--api PORT`            | Serve the HTTP control API on this port                      | off         |
| `--api-bind ADDRESS`    | API bind address (non-loopback needs a token)                | `127.0.0.1` |
| `--api-token TOKEN`     | Bearer token for the API (or `CONSOLE_SIM_API_TOKEN`)        | none        |

**Misc**

| Option               | Description                                          |
|----------------------|------------------------------------------------------|
| `--no-log-messages`  | Don't print `%SYS-5-CONFIG_I` style messages to the console |
| `--log-file FILE`    | Also write the activity log to a file                |
| `--trace`            | Log every byte in and out                            |
| `--selftest`         | Log in, check the device answers as itself, exit 0 or 1 (see Self-test) |

## Supported commands

EXEC: `show version`, `show inventory`, `show running-config`, `show startup-config`,
`show ip interface brief`, `show interfaces`, `show clock`, `show users`,
`show privilege`, `show history`, `show terminal`, `show license udi`, `dir`,
`terminal length`, `terminal width`, `enable`, `disable`, `exit`, `ping`,
`configure terminal`, `write memory`, `copy running-config startup-config`.

Config mode accepts `hostname`, `enable secret|password` and `username`
(which take effect immediately); other config lines are stored and appear in
`show running-config`.

Anything the simulator doesn't recognise is logged, and the list of unsupported
commands is printed when the simulator exits. Use that list to decide what to add
to a profile's `commands` map.

## Logging

Activity is logged to stderr (and optionally `--log-file`): connections, login
attempts, state changes, every command received, ignored non-ASCII bytes, and
modem signal changes (CTS/DSR/CD/RI) in serial mode. With `--trace`, every byte
sent and received is logged too.

## Power cycle and boot replay

A profile can carry the console output a device prints while it boots:

| Key               | Used for                                                          |
|-------------------|-------------------------------------------------------------------|
| `boot_text`       | Output from power-on to the login prompt (`{hostname}` and `{serial}` are filled in) |
| `boot_duration`   | Seconds to spread `boot_text` over (default 0: as fast as the line allows) |
| `boot_then_login` | `true` if the device shows its login prompt by itself after booting |

- `--boot` replays `boot_text` when the simulator starts. In TCP mode it waits for the
  first client to connect.
- Sending `SIGUSR1` power-cycles the simulated device: DTR and RTS drop, the device is
  silent for `--off-seconds` (default 3), then DTR and RTS rise and `boot_text` replays.
  Use `kill -USR1 <pid>`; the PID is logged at startup. Not available on Windows.
- `--boot-duration` overrides the profile's `boot_duration`, for example to run a
  70-second boot in 5 seconds.
- Input received while the device is off or booting is logged and ignored. After a
  boot, `show version` uptime on the Cisco engine starts again from zero.
- The built-in profiles have no `boot_text`. Add one to a profile file (see Custom
  profiles); without it, a power cycle drops DTR and RTS for `--off-seconds` and the
  device comes back silent, waiting for Return.
- On Windows, power-cycle through the control API (`POST /power-cycle`) instead.

## Move mode and control API

Give `--port` (or `--tcp`) more than once to run one device across several console
ports. The device is cabled to one port at a time; the others behave like an
unplugged cable (DTR and RTS low, nothing in or out). Ports are numbered in the
order given, serial ports first, then TCP.

```
# One switch that can be moved between two console server ports
python3 console_sim.py --port /dev/ttyUSB0 --port /dev/ttyUSB1 \
    --profile-file my_switch.json --api 8765
```

- `--active N` picks the starting port (default 0); `--start-unplugged` starts on none
  and keeps `--active` as the port a plug with no port goes to.
- The device's config changes and uptime move with it. Only the port it's cabled to
  shows the login prompt after a boot.
- On a TCP port an unplug can't drop a line, so the client stays connected: the
  device just goes silent and ignores input until it's plugged back in. Each TCP port
  takes one client at a time.
- `--api PORT` serves an HTTP control API, on 127.0.0.1 by default. Binding it to any
  other address (`--api-bind`) requires `--api-token` or `CONSOLE_SIM_API_TOKEN`;
  clients then send `Authorization: Bearer <token>`.

| Request | Body (JSON, all optional) | Effect |
|---|---|---|
| `GET /status` | | Device identity, the port it's cabled to (`cabled_to`) and was last cabled to (`last_cabled_to`), power and boot state, per-port state |
| `POST /unplug` | | Pull the cable from the current port |
| `POST /plug` | `{"port": 1}` | Cable the device to a port (index or name, such as `/dev/ttyUSB1` or `tcp:2401`). With no port, back to the port it was last cabled to |
| `POST /move` | `{"port": 1, "gap": 2}` | Unplug, wait `gap` seconds (default `--move-gap`, 2), plug into the port |
| `POST /power-cycle` | `{"off_seconds": 3}` | Power off, then boot (see Power cycle and boot replay) |
| `POST /lines` | `{"port": 0, "dtr": false, "rts": false}` | Set DTR and RTS on a port without changing anything else |

Each request returns the status after the action. A power cycle or move takes effect
over the next few seconds, so poll `GET /status` to see it finish. A `/lines` change
lasts until the next unplug, plug or power cycle sets the lines again.

Errors come back as JSON with an `error` field: 400 (bad body or unknown port),
401 (missing or wrong token), 403 (browser or non-loopback request), 404 (unknown
path), 415 (not `application/json`) and 504 (not applied within 5 seconds).

POST requests must send
`Content-Type: application/json`. Requests carrying a browser `Origin` header are
refused, and a loopback-bound API only answers to a loopback `Host` name, so a web
page can't drive the API.

```
curl -s -X POST localhost:8765/move -H 'Content-Type: application/json' -d '{"port": 1}'
```

## Real cable pull (Linux)

An unplug drops DTR and RTS, but many USB console cables hold CD high on their own,
so some console servers still see a cable. `tools/usb_cable.py` pulls the cable for
real: it switches the adapter's USB port off through sysfs, so DSR, CTS and CD all
fall, and switches it back on to put the cable back. It writes to
`/sys/bus/usb/devices/.../usbN-portM/disable`, so it runs as root, separate from the
simulator.

```
# The simulator, waiting for adapters that are switched off
python3 console_sim.py --port /dev/serial/by-path/A --port /dev/serial/by-path/B \
    --wait-for-port --api 8765

sudo tools/usb_cable.py out /dev/serial/by-path/B     # only A is powered: one device, one port
sudo tools/usb_cable.py move /dev/serial/by-path/A /dev/serial/by-path/B --gap 5 \
    --api http://127.0.0.1:8765
sudo tools/usb_cable.py release                       # everything it switched off goes back on
```

| Command | Effect |
|---|---|
| `status PORT...` | Each adapter's USB port and whether it's on |
| `out PORT` / `in PORT` | Pull the cable or put it back, with no time limit |
| `move FROM TO [--gap 5]` | FROM off, wait, TO on. FROM stays off, so the device's hostname and serial never show on two console server ports at once |
| `release [PORT...]` | Switch back on the ports it switched off, and forget them |

- With `--api` it also tells the simulator: `out` unplugs, `in` plugs into PORT, and
  `move` unplugs and then plugs into TO after the gap. Use the same port names for
  both tools. A token comes from `--api-token-file` or `CONSOLE_SIM_API_TOKEN`.
- An adapter that's switched off has no `/dev` entry, so the tool remembers each
  switch it turned off, with the adapter's identity, in
  `/run/console-sim-usb-cable.json` (`--state`). It won't switch a port that now has
  a different USB device on it.
- It refuses to switch off an adapter that carries more than one line (a dual-port
  adapter) unless you add `--force`.
- The hub has to cut port power. Most root-hub ports (the computer's own USB
  sockets) do. Many cheap external hubs don't: the port reads off, but the adapter
  stays powered and the console server still sees it. Try `out` and watch the
  adapter's LED or the console server's port status.

## Checking a profile

`--check-profile FILE` checks a profile before you run or share it, and exits 1 with
the reason when the simulator shouldn't run it:

- valid JSON, an object, at most 256 KB
- `engine` is `verbatim` or left out, and a Cisco profile's `base` and
  `show_version_template` exist
- no keys the simulator doesn't use (catches typos such as `promt`), and no keys
  named like a secret (`password`, `community`, `token`...)
- text fields are text, `commands` maps commands to text, `logout_commands` is a list,
  `boot_duration` a number, `line_privilege` 1 or 15
- a recorded profile has `hostname`, `prompt` and at least one command, and no two
  commands that are the same after case and spacing
- every recorded command (for a Cisco profile, the show commands and any custom
  ones) runs in the simulator and resolves to its own output

It also notes, without refusing, a prompt that doesn't show the hostname, a command
that's also a logout command, and IP addresses outside the documentation ranges
(192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24, 198.18.0.0/15, 2001:db8::/32), which
are worth replacing if the profile came from a real network.

```
$ python3 console_sim.py --check-profile edge-1.json
edge-1.json: ok: EDGE-1 (verbatim, Junos 23.4R2), 6 commands replayed
```

## Self-test

`--selftest` logs in the way a console server would, runs one command and exits 0
when the device answers as itself, else 1 with the reason:

- Built-in and Cisco-based profiles: `show version` must name the hostname and serial.
- Recorded profiles: a command with recorded output (a `version` or `status` one
  first) must print it and return to the prompt.

```
# Test a profile: starts a copy on a free loopback port, checks it, stops it
python3 console_sim.py --profile-file edge-1.json --selftest

# Check a simulator that's running on TCP port 2401 (a container health check, say)
python3 console_sim.py --tcp 2401 --profile-file edge-1.json --password-file pw --selftest
```

Give it the profile and login options the device runs with. Against a running
simulator it uses the `--active` port if that's TCP, else the first `--tcp` port. A
TCP port takes one client at a time, so the check fails with "no answer" while a
client is connected, and also while the device is unplugged from that port.

## Testing with a console server

1. Cable the simulator's serial adapter to a console server port.
2. Start the simulator with the baud rate, login settings and profile you want, e.g.
   `python3 console_sim.py --port /dev/ttyUSB0 --baud 115200 --profile isr4331`.
3. Use the console server to connect to that port, or run its automation against it.
4. Watch the simulator's log for the commands and login attempts it receives.

Unplug, move and power-cycle events are only visible to the console server if the
adapter and cable carry DTR to the console server port's DSR (or DCD) pin. Many
USB-to-RJ45 console cables wire only TX, RX and ground. To check, start with
`--api`, send `POST /lines` with `{"dtr": false}`, and see whether the console server
notices. Without DTR, the console server only sees the device go quiet.

The [User Guide](docs/user-guide.md) covers cabling, pinouts and scripted demos in
more detail.

## License

Apache License 2.0. See [LICENSE](LICENSE).
