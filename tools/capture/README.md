# Capture kit

Records what a real device's console shows (its login dialog, its prompt and the output of a fixed list of read-only `show` commands), scrubs it, and writes a recorded profile `console_sim.py` can replay. One run per device takes two to five minutes.

Run it on a laptop or lab PC that reaches the device's console.

## What you need

- Python 3.8 or later, plus `pip install pyserial` for a serial port and `pip install paramiko` for SSH.
- This folder: `capture.py`, `scrub.py` and `commands/`.
- The device's console, reachable one of three ways:
  - **A USB serial adapter** on the machine running the script (`/dev/ttyUSB0` on Linux, `COM3` on Windows).
  - **SSH to a console server port.** Many console servers give each serial port its own SSH port, such as 3000+N for port N.
  - **A raw TCP port** on a console server (or a running `console_sim.py --tcp`).
- The device's login, if its console asks for one, and its enable password if it has one.

## Run it

Pick the command file for the device:

| Device | `--vendor` |
|---|---|
| Juniper EX, QFX, SRX, MX | `junos` |
| Arista 7000 series | `eos` |
| HPE Aruba CX (AOS-CX) | `aoscx` |
| HPE Aruba 2530, 2930, 3810 (AOS-Switch) | `aos-switch` |
| Cisco Nexus | `nxos` |
| Cisco Catalyst 9000, ISR 4000 | `iosxe` |
| Cisco Catalyst 2960, 3560, 3750 | `ios` |
| Lantronix SLC 8000, SLC9000, EMG | `slc` |
| Lantronix SM24TBT4XPA | `sm24` |
| TP-Link SG3428X and other JetStream | `tplink` |

`--vendor` also takes a path to your own command file in the same format.

Through console server port 4 at 192.0.2.10, for a Juniper EX2300:

```
export CAPTURE_SSH_PASSWORD='console server password'
export CAPTURE_PASSWORD='device password'
python3 capture.py --vendor junos --ssh 192.0.2.10:3004 --ssh-user admin --user root \
    --model EX2300-24T --os-version 21.4R3-S5 --out junos-ex2300-24t
```

The first time you reach a console server port, add `--accept-new-host-key`: the script shows the host key fingerprint and saves it to `~/.ssh/known_hosts` once you confirm it. Each port (3001, 3002, ...) is saved separately. A key that later changes is refused.

Through a USB adapter, the same with `--serial /dev/ttyUSB0 --baud 9600` in place of `--ssh` and `--ssh-user`. Leave the password variables unset and the script asks for them instead (`CAPTURE_ENABLE_PASSWORD` for an enable password). They're never written to a file.

`--model` and `--os-version` label the profile. `--out` names a new folder per device: `<vendor>-<model>`. `--sim-hostname` sets the hostname the simulator shows by default (`LAB-DEVICE`).

To record the boot as well, add `--boot`, start the script, then power-cycle the device. It records until the console has been quiet for 45 seconds, then logs in and carries on.

## What it changes on the device

Nothing that's saved. It turns paging off for this session only (`terminal length 0`, `set cli screen-length 0`, `no page`), runs the `show` commands in the command file, sends one made-up command to record the error message, and logs out.

## Check the result

The `--out` folder holds four files:

| File | What to do with it |
|---|---|
| `profile.json` | The profile: `python3 console_sim.py --profile-file profile.json`. The script runs `--check-profile` on it when `console_sim.py` is two folders up. |
| `LOCAL-scrub-report.md` | Read it, then keep it in the lab. It lists the real hostname, serial numbers, MACs and addresses beside the fakes that replaced them, and where secrets were removed. |
| `LOCAL-raw-transcript.log` | Keep in the lab. Everything the console sent, unscrubbed. |
| `LOCAL-capture.json` | Keep in the lab. Used to rebuild the profile. |

The scrubber replaces, consistently across the capture: the hostname with `{hostname}`, the chassis serial with `{serial}` (other serials with `SIMSN0001`...), MAC addresses with locally administered ones in the same format, IPv4 addresses with 192.0.2.x, 198.51.100.x, 203.0.113.x and then 198.18.x.x, IPv6 with 2001:db8::x, user names, domain names with `example.net`, Lantronix device IDs (`00204A...`) with `00204ASIMDEVICE...`, LLDP and CDP neighbor names, and secrets (passwords, hashes, keys, SNMP communities, certificates, SNMP location and contact) with `<removed>`.

Read the report's **Check these by hand** table. If a word there is a real serial number, asset tag, site name or domain, rebuild the profile with it replaced (no need to reconnect):

```
python3 capture.py --rescrub junos-ex2300-24t --scrub JN1234AB5CDE=SIMSN0009 --scrub RAL-LAB-04=lab-switch
```

Then open `profile.json` and search it for your site names, your management subnet and any serial number you know. None should appear.

## If something goes wrong

| What you see | Do this |
|---|---|
| `The console didn't show a prompt` | Check the cable and the baud rate: most devices use 9600, some newer ones 115200. Set the console server port's baud rate to match the device. Console server to console server usually needs a rolled (reverse) pinout. If the console server says another session holds the port, wait for it to finish. |
| `isn't in ~/.ssh/known_hosts` | Confirm the fingerprint with the console server's admin, then rerun with `--accept-new-host-key`. |
| `The device refused the login` | Check the login name and password; `--ssh-user` is the console server's account and `--user` is the device's. |
| `The console is still asking for a login` | The device didn't accept the login in time. Some consoles ignore what's typed just after they show a prompt: rerun with `--login-delay 3`. |
| `(no echo in 5 s; sent again)` under a command | The console dropped the line; the kit sent it again, up to twice. Fine if the command's output is in the profile. If it happens on most commands, rerun with `--login-delay 2`. |
| `(no prompt after 60 s; kept what arrived)` for a command | Rerun with `--timeout 180`; a full configuration on a large switch can take a while at 9600 baud. |
| A command shows an error in the profile | Fine: some commands don't exist on every model. The error is kept as the device printed it. |
| The prompt in the report has no `{hostname}` | Rerun with `--rescrub <folder> --hostname <the device's hostname>`. |
