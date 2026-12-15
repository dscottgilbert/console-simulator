#!/usr/bin/env python3
"""Pull and replace a simulated device's console cable for real, on Linux.

Turns the USB port of a serial adapter off and on through sysfs, so every line
from the adapter drops (DSR, CTS and CD), as when the cable comes out of the
console server. Run it as root: the kernel's port switch needs it.

  usb_cable.py status PORT...            each adapter's USB port and whether it's on
  usb_cable.py out PORT                  pull the cable: switch the adapter's USB port off
  usb_cable.py in PORT                   put it back: switch the port on
  usb_cable.py move FROM TO [--gap 5]    FROM off, wait, TO on; FROM stays off
  usb_cable.py release [PORT...]         switch back on the ports this tool switched off
                                         (all of them, or the ones named) and forget them

PORT is a serial device such as /dev/serial/by-path/...-port0 (best: it follows the
USB socket) or /dev/ttyUSB0. A port that's switched off has no /dev entry, so the
tool remembers each switch it turns off, with the adapter's identity, in --state.

With --api, it also tells console_sim.py: out sends POST /unplug, in sends
POST /plug for PORT, and move unplugs first and plugs into TO after the gap. Give
the simulator the same PORT names (--port) and run it with --wait-for-port, so it
waits while an adapter is off. The token comes from --api-token-file or
CONSOLE_SIM_API_TOKEN.

Python 3.8+, standard library only. The host's hub must switch port power: most
root-hub ports do, many cheap external hubs don't (the port reads off, but the
adapter stays powered and the console server still sees it).
"""
import argparse
import json
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.request

SYS = os.environ.get("USB_CABLE_SYSFS", "/sys")
DEFAULT_STATE = "/run/console-sim-usb-cable.json"
# A hub port as sysfs names it: a root hub's (usb1-port2) or one below it (1-4-port3, 1-4.2-port1)
PORT_DIR = re.compile(r"^(usb[0-9]{1,3}|[0-9]{1,3}-[0-9]{1,3}(\.[0-9]{1,3}){0,6})-port[0-9]{1,3}$")
TTY_NAME = re.compile(r"^tty(USB|ACM)[0-9]{1,3}$")


class Refused(Exception):
    pass


def tty_rdev(path):
    """major:minor of a serial device, or None when it isn't there."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}" if stat.S_ISCHR(st.st_mode) else None


def usb_device_dir(rdev):
    """The sysfs folder of the USB adapter behind a tty, or None."""
    top = os.path.realpath(SYS)
    d = os.path.realpath(os.path.join(top, "dev", "char", rdev))
    while d.startswith(top + os.sep) and not os.path.isfile(os.path.join(d, "idVendor")):
        d = os.path.dirname(d)
    return d if os.path.isfile(os.path.join(d, "idVendor")) else None


def identity(dev_dir):
    vals = []
    for k in ("idVendor", "idProduct", "serial"):
        try:
            with open(os.path.join(dev_dir, k), encoding="ascii", errors="replace") as f:
                vals.append(f.read().strip())
        except OSError:
            vals.append("")
    return ":".join(vals)


def ttys_of(dev_dir):
    """The ttys an adapter carries (a dual-port adapter has two)."""
    found = set()
    for base, dirs, _ in os.walk(dev_dir):
        if base.count(os.sep) - dev_dir.count(os.sep) > 3:
            dirs[:] = []
            continue
        found |= {d for d in dirs if TTY_NAME.match(d)}
    return found


def switch_of(dev_dir):
    """The disable file of the hub port the adapter is plugged into."""
    top = os.path.realpath(SYS)
    port = os.path.realpath(os.path.join(dev_dir, "port"))
    if not port.startswith(os.path.join(top, "devices") + os.sep) or not PORT_DIR.match(os.path.basename(port)):
        raise Refused("this kernel doesn't show which USB port the adapter is on")
    f = os.path.join(port, "disable")
    if not os.path.isfile(f):
        raise Refused("this kernel has no switch for the adapter's USB port")
    return f


def device_on(switch):
    """The sysfs folder of whatever USB device is on a hub port now, or None."""
    port_dir = os.path.dirname(os.path.realpath(switch))
    devs = os.path.join(os.path.realpath(SYS), "bus", "usb", "devices")
    try:
        names = os.listdir(devs)
    except OSError:
        return None
    for n in names:
        link = os.path.join(devs, n, "port")
        if os.path.islink(link) and os.path.realpath(link) == port_dir:
            return os.path.realpath(os.path.join(devs, n))
    return None


def valid_switch(path):
    top = os.path.realpath(SYS)
    real = os.path.realpath(path)
    return (real.startswith(os.path.join(top, "devices") + os.sep) and os.path.basename(real) == "disable"
            and PORT_DIR.match(os.path.basename(os.path.dirname(real))) is not None and os.path.isfile(real))


class Cable:
    def __init__(self, state_path):
        self.state_path = state_path
        try:
            with open(state_path, encoding="utf-8") as f:
                data = json.load(f)
            self.known = {k: v for k, v in data.items() if isinstance(v, dict)
                          and isinstance(v.get("switch"), str) and isinstance(v.get("identity"), str)}
        except (OSError, ValueError, AttributeError):
            self.known = {}

    def save(self):
        tmp = f"{self.state_path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.known, f, indent=1, sort_keys=True)
        os.replace(tmp, self.state_path)

    def find(self, port, shared_ok=False):
        """(switch, identity, present) for a serial port: from its tty while the adapter is
        on, else from what this tool remembered when it switched it off."""
        rdev = tty_rdev(port)
        if rdev:
            dev = usb_device_dir(rdev)
            if dev is None:
                raise Refused(f"{port} isn't on a USB adapter, so there's no cable to switch")
            ttys = ttys_of(dev)
            if len(ttys) > 1 and not shared_ok:
                raise Refused(f"{port}'s adapter carries {len(ttys)} lines; switching it off would cut "
                              "the others too (use --force if nothing else uses them)")
            return switch_of(dev), identity(dev), True
        k = self.known.get(port)
        if k and valid_switch(k["switch"]):
            other = device_on(k["switch"])
            if other is not None and identity(other) != k["identity"]:
                raise Refused(f"another USB device is on {port}'s USB port now; not switching it")
            return k["switch"], k["identity"], other is not None
        raise Refused(f"{port} isn't there and this tool didn't switch it off (see --state)")

    def set(self, port, on, force=False):
        switch, ident, _ = self.find(port, shared_ok=force or on)
        with open(switch, "w", encoding="ascii") as f:
            f.write("0" if on else "1")
        if on:
            self.known.pop(port, None)
        else:
            self.known[port] = {"switch": switch, "identity": ident}
        self.save()
        print(f"{port}: USB port {'on' if on else 'off'} ({os.path.basename(os.path.dirname(switch))})")


def read_switch(switch):
    try:
        with open(switch, encoding="ascii") as f:
            return "off" if f.read().strip() == "1" else "on"
    except OSError:
        return "unknown"


def api_call(url, token, action, body=None):
    req = urllib.request.Request(url.rstrip("/") + "/" + action, data=json.dumps(body or {}).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read()
    except urllib.error.HTTPError as e:
        raise Refused(f"the simulator refused {action}: {e.read().decode(errors='replace').strip()}") from None
    except (urllib.error.URLError, OSError) as e:
        raise Refused(f"the simulator's API didn't answer {action}: {e}") from None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("command", choices=["status", "out", "in", "move", "release"])
    ap.add_argument("ports", nargs="*", metavar="PORT")
    ap.add_argument("--gap", type=float, default=5.0, help="move: seconds the cable is out (default 5)")
    ap.add_argument("--state", default=DEFAULT_STATE, help=f"where switched-off ports are remembered "
                                                           f"(default {DEFAULT_STATE})")
    ap.add_argument("--force", action="store_true", help="switch an adapter that carries more than one line")
    ap.add_argument("--api", metavar="URL", help="console_sim.py control API to tell, e.g. http://127.0.0.1:8765")
    ap.add_argument("--api-token-file", metavar="FILE", help="its bearer token (or CONSOLE_SIM_API_TOKEN)")
    a = ap.parse_args(argv)
    need = {"status": (1, 99), "out": (1, 1), "in": (1, 1), "move": (2, 2), "release": (0, 99)}[a.command]
    if not need[0] <= len(a.ports) <= need[1]:
        ap.error(f"{a.command} takes {need[0]}{'' if need[0] == need[1] else ' or more'} port(s)")
    if not 0 <= a.gap <= 600:
        ap.error("--gap must be 0 to 600 seconds")
    token = os.environ.get("CONSOLE_SIM_API_TOKEN")
    if a.api_token_file:
        with open(a.api_token_file, encoding="utf-8") as f:
            token = f.readline().strip()
    cable = Cable(a.state)

    def tell(action, body=None):
        if a.api:
            api_call(a.api, token, action, body)

    try:
        if a.command == "status":
            for p in a.ports:
                try:
                    switch, ident, present = cable.find(p, shared_ok=True)
                    print(f"{p}: {read_switch(switch)}  adapter {ident}  "
                          f"({os.path.basename(os.path.dirname(switch))})")
                except Refused as e:
                    print(f"{p}: {e}")
        elif a.command == "out":
            tell("unplug")
            cable.set(a.ports[0], on=False, force=a.force)
        elif a.command == "in":
            cable.set(a.ports[0], on=True, force=a.force)
            tell("plug", {"port": a.ports[0]})
        elif a.command == "move":
            src, dst = a.ports
            if src == dst:
                raise Refused("FROM and TO are the same port")
            cable.find(dst, shared_ok=True)  # check TO before pulling FROM
            tell("unplug")
            cable.set(src, on=False, force=a.force)
            time.sleep(a.gap)
            cable.set(dst, on=True, force=a.force)
            tell("plug", {"port": dst})
        elif a.command == "release":
            for p in (a.ports or sorted(cable.known)):
                if p not in cable.known:
                    print(f"{p}: not switched off by this tool")
                    continue
                try:
                    cable.set(p, on=True, force=True)
                except Refused as e:
                    print(f"{p}: {e}; forgetting it")
                    cable.known.pop(p, None)
                    cable.save()
    except Refused as e:
        sys.exit(f"usb_cable: {e}")
    except PermissionError:
        sys.exit("usb_cable: switching a USB port needs root (sudo)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
