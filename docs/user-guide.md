# console-simulator User Guide

This guide takes you from a first run on your laptop to a scripted demo on a
console server. The [README](../README.md) is the reference for every option and
endpoint; this guide shows how they fit together.

- [1. What the simulator does](#1-what-the-simulator-does)
- [2. Install](#2-install)
- [3. First run, no hardware](#3-first-run-no-hardware)
- [4. Connect it to a console server](#4-connect-it-to-a-console-server)
- [5. Login modes](#5-login-modes)
- [6. Device profiles](#6-device-profiles)
- [7. Recorded profiles for other vendors](#7-recorded-profiles-for-other-vendors)
- [8. Boot replay and power cycles](#8-boot-replay-and-power-cycles)
- [9. Moving a device between ports](#9-moving-a-device-between-ports)
- [10. Scripting with the control API](#10-scripting-with-the-control-api)
- [11. Reading the log](#11-reading-the-log)
- [12. Troubleshooting](#12-troubleshooting)
- [13. Limits](#13-limits)

## 1. What the simulator does

`console_sim.py` pretends to be a network device's serial console. It listens on a
serial port (a USB-serial adapter cabled to a console server) or on a TCP port, and
answers the way a switch or router console would: login prompts, a CLI, paged
output, and boot text after a power cycle.

Use it to:

- Test a console server, or console automation, without racks of real devices.
- Demo device events on demand: a cable pulled, a device moved to another port, a
  power cycle. The control API triggers them from a script, so nobody needs to be
  at the rack.
- Find out what a tool sends to a device. The simulator logs every command and
  login attempt, and lists the commands it didn't recognize when it exits.

There are two engines:

| Engine | What it gives you | Use it for |
|---|---|---|
| Cisco (default) | A working IOS / IOS-XE CLI: modes, abbreviation, `?` help, Tab, `--More--` paging, filters, config mode | Cisco devices, and tests that need real CLI behavior |
| Verbatim | Replays recorded output from a profile; no command tree | Any other vendor, or any device you have captures from |

## 2. Install

You need Python 3.8 or later. Serial mode also needs pyserial:

```bash
git clone https://github.com/dscottgilbert/console-simulator.git
cd console-simulator
pip install pyserial        # only for --port
python3 console_sim.py --list-profiles
```

There is nothing else to install. The simulator is one file.

## 3. First run, no hardware

TCP mode needs no adapter, so start there.

```bash
python3 console_sim.py --tcp 2323
```

In a second terminal:

```bash
telnet localhost 2323
```

Press Return. You'll see the User Access Verification banner. Log in as `cisco` /
`cisco`, then try a few commands:

```
SW-9300>sh ver
SW-9300>enable
Password:            (cisco)
SW-9300#show running-config | include hostname
SW-9300#configure terminal
SW-9300(config)#hostname LAB-SW1
LAB-SW1(config)#end
LAB-SW1#exit
```

Use `telnet` rather than `nc`. The simulator asks the client for character-at-a-time
mode, which `telnet` understands and `nc` shows as stray bytes.

Stop the simulator with Ctrl-C. It prints any commands it didn't support.

## 4. Connect it to a console server

### What you need

- A computer that can stay at the rack: a laptop, a mini PC or a Raspberry Pi.
- One USB-serial adapter per console server port you want to simulate. FTDI-based
  adapters are a safe choice. For move mode you need one adapter per port.
- Cables that suit the console server's ports (see Cabling below).

### Find the adapter's device name

| OS | Where to look | Example |
|---|---|---|
| Linux | `ls -l /dev/serial/by-id/` | `/dev/serial/by-id/usb-FTDI_..._A10K1234-if00-port0` |
| macOS | `ls /dev/cu.*` | `/dev/cu.usbserial-A10K1234` |
| Windows | Device Manager, Ports (COM & LPT) | `COM3` |

On Linux, prefer the `/dev/serial/by-id/` path. A plain `/dev/ttyUSB0` can change
to `ttyUSB1` when adapters are unplugged or the host reboots. Your user also needs
access to serial ports: on Debian and Ubuntu, `sudo usermod -aG dialout $USER`,
then log out and back in.

For a lab rig that stays up, add `--wait-for-port`: the simulator starts without
its adapter and picks the port up again when an adapter is unplugged and plugged
back in. On Linux, `--pin-adapter` also refuses to open a port on any adapter but
the one it first opened on, which matters when two adapters swap `ttyUSB` numbers.
Adapters without a serial number of their own share one by-id name, so use the
`/dev/serial/by-path/` name for those.

### Cabling

A USB-serial adapter is wired like a laptop's serial port. So is a console server
port: both expect to talk to a device's console. Connecting the two directly puts
two "laptop" ends together, so one crossover is needed somewhere: transmit to
receive, and DTR to DSR.

Two common ways to do it:

- **The console server port can change its pinout.** Many console servers can swap
  a port's pinout in software. Set the port to the pinout a laptop would see on a
  device console, then plug in an ordinary USB-to-RJ45 console cable.
- **Add a rollover or null-modem adapter** between the adapter and the console
  server port. Check the console server's documentation for its port pinout.

If you see the login banner from the console server side, the data lines are right.

### DTR matters for device events

The simulator signals "cable pulled" and "power off" by dropping DTR (and RTS). The
console server sees that only if DTR reaches its port's DSR or DCD pin. Many cheap
USB-to-RJ45 console cables wire only transmit, receive and ground. With one of
those, the console server can't tell an unplugged device from a quiet one.

Check before a demo (step 3 below).

### Run it

1. Set the console server port to match the simulator: 9600 8N1 and no flow control
   are the defaults on both sides of most setups.
2. Start the simulator on the adapter, with the API so you can test the lines:

   ```bash
   python3 console_sim.py --port /dev/serial/by-id/usb-FTDI_...-port0 \
       --baud 9600 --profile c9300 --api 8765
   ```

3. Check DTR. Drop it, watch the console server's port status, then raise it again:

   ```bash
   H='Content-Type: application/json'
   curl -s -X POST localhost:8765/lines -H "$H" -d '{"dtr": false}'
   curl -s -X POST localhost:8765/lines -H "$H" -d '{"dtr": true}'
   ```

   The simulator's own log shows the modem lines it sees from the console server
   side (CTS, DSR, CD, RI), which helps when the wiring is in doubt.

4. Connect to the port from the console server and press Return.

### Testing without a console server

To try serial mode with no console server, join two adapters with a null-modem
cable, run the simulator on one and a terminal program (`picocom`, `screen`, PuTTY)
on the other. On Linux, `socat -d -d pty,raw,echo=0 pty,raw,echo=0` creates a pair
of virtual serial ports instead. Virtual ports have no modem lines, so the
simulator logs a warning about DTR and RTS and carries on.

## 5. Login modes

| `--login` | The console server sees | Privilege after login |
|---|---|---|
| `local` (default) | Username and Password prompts | `--privilege` (default 1) |
| `line` | Password prompt only | 1 |
| `none` | The CLI prompt straight away | `--line-privilege`, else the profile's `line_privilege`, else 1 |

- Defaults are user `cisco`, password `cisco`, enable secret `cisco`. Change them with
  `--username`, `--password` and `--enable-secret`. `--enable-secret ''` makes
  `enable` work without a password.
- To keep passwords out of `ps` and the process list, put each on the first line of
  a file and use `--password-file` and `--enable-secret-file`, or set
  `CONSOLE_SIM_PASSWORD` and `CONSOLE_SIM_ENABLE_SECRET`. An empty enable secret
  file works like `--enable-secret ''`.
- Three failed logins end the session, as on a real device.
- `--exec-timeout 5` logs an idle session out after 5 minutes.
- A session starts when the simulator receives Return, as a real console does. A
  device can also show its login prompt by itself after a boot (see section 8).

## 6. Device profiles

A profile is the device's identity: hostname, model, serial number, software
version, interfaces, inventory, and any extra command output.

### Built-in profiles

`c2960x`, `isr4331` and `c9300` (the default). `--list-profiles` shows them.

### Make your own

Start from a built-in profile, change what you need, and load it:

```bash
python3 console_sim.py --dump-profile c9300 > lab-sw1.json
# edit lab-sw1.json
python3 console_sim.py --tcp 2323 --profile-file lab-sw1.json
```

You only need to keep the keys you change. `base` picks the built-in profile that
fills in everything else:

```json
{
  "base": "c9300",
  "hostname": "LAB-SW1",
  "serial": "FOC2001X0AB",
  "commands": {
    "show environment": "Switch 1 FAN is OK\nSwitch 1 TEMPERATURE is OK\n",
    "show cdp neighbors": "Device ID   Local Intrfce   Holdtme  Platform  Port ID\n"
  }
}
```

Entries in `commands` add new commands or replace built-in output. Write newlines
as `\n` in JSON; the simulator sends them as CR LF.

### One profile, several devices

`{hostname}` and `{serial}` in command output and console text are filled in at run
time, and `--hostname` and `--serial` override the profile. So one profile file can
run as several devices:

```bash
python3 console_sim.py --port /dev/ttyUSB0 --profile-file lab-sw.json --hostname SW-A --serial FOC0001
python3 console_sim.py --port /dev/ttyUSB1 --profile-file lab-sw.json --hostname SW-B --serial FOC0002
```

Each process is one device. Give each its own serial port and, if you use it, its
own `--api` port.

### Console text

The banner, prompts and messages around login come from the profile when it sets
them: `connect_text`, `login_banner`, `username_prompt`, `password_prompt`,
`login_failed_text`, `login_success_text` and `session_end_text`. Use them to copy
a real device's MOTD or login banner.

### Configuration changes

In config mode, `hostname`, `enable secret`, `enable password` and `username` take
effect at once. Other lines are stored and show up in `show running-config`.
Changes last until the simulator exits, through logouts, power cycles and moves.

## 7. Recorded profiles for other vendors

For devices other than Cisco, record their console output and replay it with the
verbatim engine. `profiles/` has seven ready-made ones.

The fastest way to record a device you have is the capture kit in `tools/capture/`:
it logs in over a serial port, SSH to a console server port or TCP, runs a list of
read-only `show` commands for the vendor, scrubs hostnames, serials, MACs,
addresses, users and secrets, and writes `profile.json`. Its README has the steps.
The rest of this section builds a profile by hand.

### 1. Capture the output

Connect to the real device's console with session logging on (`screen -L`, PuTTY's
session logging, or `script`). Turn paging off first (for example
`terminal length 0`, `set cli screen-length 0` or `no page`), then run every command
your test or tool will send.

Before the captures go into a profile, replace anything that identifies a real
system: hostnames, serial numbers, IP and MAC addresses, user names, keys and
secrets in configs. Put `{hostname}` and `{serial}` where the real values were.
Only use output you have the right to share.

### 2. Build the profile

```json
{
  "engine": "verbatim",
  "hostname": "EDGE-1",
  "serial": "ABC1234567",
  "prompt": "admin@{hostname}> ",
  "connect_text": "\r\n{hostname} (ttyu0)\r\n",
  "unknown_command_text": "\r\nunknown command: {command}\r\n",
  "logout_commands": ["exit", "logout", "quit"],
  "commands": {
    "show version": "Hostname: {hostname}\nModel: example-1000\nSerial: {serial}\n",
    "show interfaces terse": "Interface  Admin Link\nge-0/0/0   up    up\n"
  }
}
```

To turn a capture file into a JSON string, with the escaping done for you:

```bash
python3 -c 'import json,sys; print(json.dumps(open(sys.argv[1]).read()))' show-version.txt
```

### 3. Test it

```bash
python3 console_sim.py --tcp 2323 --profile-file edge-1.json --login none
```

```
admin@EDGE-1> sh ver
Hostname: EDGE-1
Serial: ABC1234567
admin@EDGE-1> foo bar

unknown command: foo bar
admin@EDGE-1>
```

Commands match exactly first, then without any `| ...` suffix, then by unique
abbreviation. Anything else gets `unknown_command_text` and is listed when the
simulator exits, so the exit summary is your to-do list of captures.

`--check-profile edge-1.json` checks the file itself: structure, field types, key
typos, duplicate commands, and IP addresses that look like they came from a real
network. Run it before you share a profile.

For a quick pass or fail, `--selftest` starts a copy on a free port, logs in, runs a
recorded command and checks its output and prompt:

```bash
python3 console_sim.py --profile-file edge-1.json --login none --selftest
```

The verbatim engine has no `?` help, Tab completion, paging, config mode or `enable`
command. To run at privilege 15 (and show `enable_prompt`), start with
`--login local --privilege 15` or `--login none --line-privilege 15`.

## 8. Boot replay and power cycles

Add boot output to a profile so a power cycle looks real:

```json
{
  "base": "c9300",
  "boot_text": "Initializing Hardware...\nBooting...\n...\n\nPress RETURN to get started!",
  "boot_duration": 20,
  "boot_then_login": false
}
```

- `boot_text` is what the device prints from power-on to the login prompt. Capture
  it from a real device the same way as in section 7.
- `boot_duration` spreads the text over that many seconds. `--boot-duration` overrides
  it, for example to play a 70-second boot in 5.
- `boot_then_login: true` shows the login prompt by itself when the boot finishes.
  With `false`, the device waits for Return.

The built-in profiles have no `boot_text`. Without it, a power cycle drops DTR and
RTS and the device comes back silent.

Ways to power-cycle:

| How | Command |
|---|---|
| At start-up | `--boot` (in TCP mode it waits for the first client so no output is lost) |
| Signal (Linux, macOS) | `kill -USR1 <pid>`; the PID is in the start-up log |
| API (any OS) | `POST /power-cycle` with `{"off_seconds": 5}` |

While the device is off, DTR and RTS are low and nothing is sent. Input that arrives
while it's off or booting is logged and ignored. `--off-seconds` (default 3) sets
how long it stays off when the API call or signal doesn't say.

## 9. Moving a device between ports

Give `--port` (or `--tcp`) more than once to run one device across several console
server ports. The device is cabled to one port at a time; the other ports act like
unplugged cables.

```bash
python3 console_sim.py \
    --port /dev/serial/by-id/usb-FTDI_..._A-port0 \
    --port /dev/serial/by-id/usb-FTDI_..._B-port0 \
    --profile-file lab-sw1.json --api 8765
```

Ports are numbered in the order given, serial ports first, then TCP. The API accepts
the index (`0`, `1`) or the name (`/dev/ttyUSB1`, `tcp:2401`).

| To do this | Call |
|---|---|
| Move to port 1, 3 seconds unplugged | `POST /move` with `{"port": 1, "gap": 3}` |
| Pull the cable | `POST /unplug` |
| Plug into port 0 | `POST /plug` with `{"port": 0}` |
| Plug back into the port it was last on | `POST /plug` with no body |
| Start with no cable | `--start-unplugged` (a plug with no port then uses `--active`) |
| Start on port 1 | `--active 1` |

On a serial port, unplugged means DTR and RTS low and nothing in or out. On a TCP
port the client stays connected (TCP has no modem lines), and the device just goes
silent until it's plugged back in.

The device keeps its identity as it moves: hostname, serial number, uptime and any
config-mode changes. That's the point of the test: the console server should see the
same device turn up on a different port. After a move the new port waits for Return,
as a real console does when a cable is plugged in.

### A real cable pull

On a serial port, unplug lowers DTR and RTS. If your console cable holds CD high by
itself, the console server may still think a device is there. On Linux,
`tools/usb_cable.py` switches the adapter's USB port off and on, which drops every
line, as pulling the cable does. Run the simulator with `--wait-for-port` so it
waits while an adapter is off, then:

```bash
sudo tools/usb_cable.py out /dev/serial/by-path/B      # keep the spare adapter off
sudo tools/usb_cable.py move /dev/serial/by-path/A /dev/serial/by-path/B \
    --gap 5 --api http://127.0.0.1:8765
sudo tools/usb_cable.py release                        # when you're done
```

It needs root, and a USB socket whose power can be switched (the computer's own
sockets usually can; many external hubs can't). The README lists the details.

## 10. Scripting with the control API

`--api PORT` starts the control API. Every call returns the device status as JSON.

### Status

```bash
curl -s localhost:8765/status
```

```json
{
  "hostname": "EDGE-1",
  "serial": "ABC1234567",
  "pid": null,
  "engine": "verbatim",
  "cabled_to": "tcp:27402",
  "moving_to": null,
  "powered": true,
  "booting": false,
  "ports": [
    {"index": 0, "name": "tcp:27401", "plugged": false, "session": "IDLE"},
    {"index": 1, "name": "tcp:27402", "plugged": true, "session": "CLI"}
  ]
}
```

| Field | Meaning |
|---|---|
| `cabled_to` | Port the device is plugged into, or `null` |
| `moving_to` | Target port during a move's unplugged gap |
| `powered`, `booting` | Power state; `booting` is true while `boot_text` plays |
| `ports[].session` | `IDLE` (waiting for Return), a login state, `CLI`, or `MORE` (paging) |

Actions don't all finish at once. A move waits out its gap, and a power cycle waits
`off_seconds` and then plays the boot. Poll `/status` until `cabled_to`, `powered`
and `booting` show the state you want.

### A demo script

```bash
#!/usr/bin/env bash
# Move a device between two ports and power-cycle it, with pauses to show each step.
API=http://127.0.0.1:8765
post() { curl -s -X POST "$API/$1" -H 'Content-Type: application/json' -d "$2"; echo; }

post plug        '{"port": 0}'
sleep 30
post move        '{"port": 1, "gap": 5}'
sleep 60
post power-cycle '{"off_seconds": 10}'
sleep 90
post move        '{"port": 0, "gap": 5}'
```

### Calling it from another machine

The API binds to 127.0.0.1 and answers only loopback names, so a web page in a
browser can't drive it. To reach it from elsewhere, an SSH tunnel keeps that
protection:

```bash
ssh -L 8765:127.0.0.1:8765 user@rack-host
```

To bind it to the network instead, a bearer token is required:

```bash
export CONSOLE_SIM_API_TOKEN=$(openssl rand -hex 16)
python3 console_sim.py --port /dev/ttyUSB0 --api 8765 --api-bind 0.0.0.0
# clients:
curl -s -H "Authorization: Bearer $CONSOLE_SIM_API_TOKEN" http://rack-host:8765/status
```

The API is plain HTTP, so use network binding only on a lab network you trust.

### Errors

| Code | Cause |
|---|---|
| 400 | Body isn't a JSON object, or the port doesn't exist |
| 401 | Token missing or wrong |
| 403 | Request has a browser `Origin` header, or a non-loopback `Host` on a loopback API |
| 404 | Unknown path; the reply lists the valid actions |
| 415 | POST without `Content-Type: application/json` |
| 504 | The action wasn't applied within 5 seconds |

## 11. Reading the log

The log goes to stderr, and also to `--log-file` if you give one. A move and a power
cycle look like this:

```
INFO    Ports: [0] tcp:27401, [1] tcp:27402; device cabled to tcp:27401
INFO    Control API on http://127.0.0.1:28401 (no token)
INFO    RX <CR> while idle (#1) - starting console session
INFO    CMD [admin@EDGE-1> ] sh ver
WARNING UNSUPPORTED (not in profile) command: 'foo bar'
INFO    Move tcp:27401 -> tcp:27402 (1.0 s unplugged)
INFO    Plug into tcp:27402
INFO    Power cycle: off for 1.0 s
INFO    Booting: 4 lines over 1.0 s
INFO    Boot complete
```

Lines worth watching:

- `Login attempt` and `Login FAILED` show what credentials a tool tries.
- `Ignored N non-ASCII byte(s)` usually means a baud rate mismatch, or a console
  server probing at other speeds.
- `[/dev/ttyUSB0] Modem signals CTS=1 DSR=1 CD=0 RI=0  (changed)` shows the lines from the console
  server side, on serial ports only.
- `--trace` adds every byte in and out. It's noisy, so use it to debug one exchange.

Logs and traces contain whatever the console server and your tools sent, credentials
included. Review them before sharing.

## 12. Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `pyserial is required for serial mode` | `pip install pyserial` |
| `Cannot open serial port: ... Permission denied` | Add your user to `dialout` (Debian, Ubuntu), then log out and back in |
| The simulator stops when a USB adapter is unplugged | Add `--wait-for-port` |
| `waiting: a different adapter ... is on it` with `--pin-adapter` | Another adapter took the port's name. Plug the original adapter back into the same USB socket, or restart without `--pin-adapter` to accept the new one |
| `Cannot open serial port: ... Input/output error` on `/dev/ttyS0` | There's no physical port there. Use the adapter's `/dev/ttyUSB*`, `/dev/ttyACM*` or `/dev/serial/by-id/` path |
| `Could not set DTR/RTS` warning | The adapter or virtual port has no modem control. Sessions work; unplug and power events won't show on the lines |
| Garbled text, `Ignored N non-ASCII byte(s)` | Baud rate or framing mismatch. Match `--baud`, `--parity` and `--stopbits` to the console server port |
| Connected but nothing appears | The session starts on Return. Press Return, or have the console server send one |
| Console server doesn't notice unplug or power-off | The cable doesn't carry DTR. See section 4 |
| No output after `--boot` or a power cycle | The profile has no `boot_text` (built-in profiles don't) |
| `Address already in use` | Another simulator holds that `--tcp` or `--api` port |
| API returns 415 | Add `-H 'Content-Type: application/json'` |
| API returns 403 from a browser or a hostname | Use curl or a script, and `localhost` or `127.0.0.1` |
| `Unknown profile` or `Verbatim profile is missing: ...` | Check the profile's `base`, or add `hostname`, `prompt` and `commands` |

## 13. Limits

- One device per process. Run one process per simulated device.
- One client per TCP port at a time.
- The Cisco engine covers the commands listed in the README. Add others through a
  profile's `commands` map.
- The verbatim engine replays text only: no paging, config mode or help.
- `SIGUSR1` power cycles aren't available on Windows; use the API.
- The simulator doesn't simulate a USB console port. It needs a serial port on the
  host, or TCP.
