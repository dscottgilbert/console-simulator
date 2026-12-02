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
| `line_privilege`      | Privilege level with `--login none` (1 or 15)          |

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

Commands match exactly, then with any `| ...` suffix ignored, then by unique
abbreviation (`sh ver` matches `show version`). `enable_prompt` is optional and
is used at privilege 15. There is no config mode or paging in this engine; login,
the session-end text and logging work as in the Cisco engine.

## Command-line options

**Where to listen** (one required)

| Option        | Description                                  | Default     |
|---------------|----------------------------------------------|-------------|
| `--port DEV`  | Serial device, e.g. `/dev/ttyUSB0` or `COM3` |             |
| `--tcp PORT`  | Listen on a TCP port instead                 |             |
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

**Device**

| Option                | Description                                  |
|-----------------------|----------------------------------------------|
| `--profile NAME`      | Built-in profile (default `c9300`)           |
| `--profile-file FILE` | JSON profile                                 |
| `--hostname NAME`     | Override profile hostname                    |
| `--serial SN`         | Override profile serial number               |
| `--list-profiles`     | List built-in profiles and exit              |
| `--dump-profile NAME` | Print a profile as JSON and exit             |

**Console login**

| Option            | Description                                                         | Default |
|-------------------|---------------------------------------------------------------------|---------|
| `--login MODE`    | `none` = straight to prompt, `line` = Password only, `local` = Username/Password | `local` |
| `--username`      | Login username                                                      | `cisco` |
| `--password`      | Login / line password                                               | `cisco` |
| `--privilege`     | Privilege level after login (1 or 15)                               | `1`     |
| `--line-privilege`| Privilege level with `--login none` (1 or 15)                       | profile, else `1` |
| `--enable-secret` | Enable secret (`''` = enable without a password)                    | `cisco` |
| `--exec-timeout`  | Minutes of inactivity before logout (0 = never)                     | `0`     |

**Power and boot**

| Option                    | Description                                              | Default |
|---------------------------|----------------------------------------------------------|---------|
| `--boot`                  | Replay the profile's `boot_text` at start                | off     |
| `--boot-duration SECONDS` | Spread `boot_text` over this many seconds                | profile |
| `--off-seconds SECONDS`   | How long a power cycle (`SIGUSR1`) keeps the device off  | `3`     |

**Misc**

| Option               | Description                                          |
|----------------------|------------------------------------------------------|
| `--no-log-messages`  | Don't print `%SYS-5-CONFIG_I` style messages to the console |
| `--log-file FILE`    | Also write the activity log to a file                |
| `--trace`            | Log every byte in and out                            |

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

## Testing with a console server

1. Cable the simulator's serial adapter to a console server port.
2. Start the simulator with the baud rate, login settings and profile you want, e.g.
   `python3 console_sim.py --port /dev/ttyUSB0 --baud 115200 --profile isr4331`.
3. Use the console server to connect to that port, or run its automation against it.
4. Watch the simulator's log for the commands and login attempts it receives.

## License

Apache License 2.0. See [LICENSE](LICENSE).
