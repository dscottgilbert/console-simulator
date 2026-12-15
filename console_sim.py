#!/usr/bin/env python3
"""
cisco_console_sim.py - Simulate a Cisco IOS / IOS-XE serial console.

Intended as a test target for console servers and tools that connect to a device's serial console.

Features
  * Runs on a real serial port (pyserial) or a TCP port (for testing with telnet/nc)
  * Cisco-style console behaviour: "Press RETURN to get started", User Access
    Verification, Username/Password, enable secret, user/priv EXEC and config
    prompts, command abbreviation, '?' help, Tab completion, --More-- paging,
    "% Invalid input detected at '^' marker.", Ctrl-C / Ctrl-Z, output filters
    (| include / exclude / begin / section / count)
  * Built-in device profiles (Catalyst 2960-X, ISR 4331, Catalyst 9300) with
    realistic show version / show inventory / show running-config etc.
  * Profiles can be dumped to JSON, edited, and loaded back; custom command
    output can be added per profile
  * Logs every command received, flags commands it does not know, notices
    non-ASCII bytes (the console server probing at a different baud rate) and,
    on serial, changes in the modem control lines

Requires: Python 3.8+, pyserial (only for serial mode):  pip install pyserial

Examples
  python3 cisco_console_sim.py --port /dev/ttyUSB0 --baud 9600 --profile c9300
  python3 cisco_console_sim.py --port COM3 --baud 115200 --login none
  python3 cisco_console_sim.py --tcp 2323          # then: telnet localhost 2323
  python3 cisco_console_sim.py --dump-profile isr4331 > my_router.json
  python3 cisco_console_sim.py --port /dev/ttyUSB0 --profile-file my_router.json
"""

import argparse
import copy
import datetime
from datetime import timezone
import json
import logging
import os
import re
import select
import signal
import stat
import queue
import threading
import socket
import hmac
import ipaddress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
import time

CRLF = "\r\n"
SUPPRESS = object()  # handler return value: don't print a prompt afterwards

log = logging.getLogger("ciscosim")


# --------------------------------------------------------------------------
# Device profiles
# --------------------------------------------------------------------------

def _range_ifaces(prefix, start, end, up=()):
    out = []
    for i in range(start, end + 1):
        name = f"{prefix}{i}"
        st = "up" if i in up else "down"
        out.append([name, "", "", st, st])
    return out


PROFILES = {
    "c2960x": {
        "description": "Catalyst 2960-X switch, IOS 15.2",
        "hostname": "SW-2960X",
        "pid": "WS-C2960X-48FPD-L",
        "vid": "V05",
        "serial": "FOC1932X1AB",
        "mac": "a0b4.3c5d.6e00",
        "version": "15.2(7)E8",
        "image": "c2960x-universalk9-mz.152-7.E8.bin",
        "os_type": "IOS",
        "show_version_template": "c2960x",
        "uptime_seconds": 18 * 86400 + 4 * 3600 + 27 * 60,
        "interfaces": [["Vlan1", "10.0.0.11", "255.255.255.0", "up", "up"],
                       ["FastEthernet0", "", "", "down", "down"]]
        + _range_ifaces("GigabitEthernet1/0/", 1, 52, up=(1, 2, 49)),
        "inventory": [
            ["1", "WS-C2960X-48FPD-L", "WS-C2960X-48FPD-L", "V05", "{serial}"],
            ["GigabitEthernet1/0/49", "1000BaseSX SFP", "GLC-SX-MMD", "V01", "AGM19210ABC"],
        ],
        "commands": {},
    },
    "isr4331": {
        "description": "ISR 4331 router, IOS-XE 17.6",
        "hostname": "RTR-4331",
        "pid": "ISR4331/K9",
        "vid": "V04",
        "serial": "FDO21520XYZ",
        "mac": "00a3.d1f2.4b80",
        "version": "17.6.5",
        "image": "isr4300-universalk9.17.06.05.SPA.bin",
        "os_type": "IOS-XE",
        "show_version_template": "isr4k",
        "uptime_seconds": 42 * 86400 + 7 * 3600 + 3 * 60,
        "interfaces": [
            ["GigabitEthernet0/0/0", "192.0.2.1", "255.255.255.252", "up", "up"],
            ["GigabitEthernet0/0/1", "10.10.0.1", "255.255.255.0", "up", "up"],
            ["GigabitEthernet0/0/2", "", "", "administratively down", "down"],
            ["GigabitEthernet0", "", "", "administratively down", "down"],
        ],
        "inventory": [
            ["Chassis", "Cisco ISR4331 Chassis", "ISR4331/K9", "V04", "{serial}"],
            ["Power Supply Module 0", "250W AC Power Supply for Cisco ISR 4330",
             "PWR-4330-AC", "V02", "PST2150N1AB"],
            ["module 0", "Cisco ISR4331 Built-In NIM controller", "ISR4331/K9", "", ""],
            ["module R0", "Cisco ISR4331 Route Processor", "ISR4331/K9", "V04", "FOC21503ABC"],
            ["module F0", "Cisco ISR4331 Forwarding Processor", "ISR4331/K9", "", ""],
        ],
        "commands": {},
    },
    "c9300": {
        "description": "Catalyst 9300 switch, IOS-XE 17.9",
        "hostname": "SW-9300",
        "pid": "C9300-48P",
        "vid": "V02",
        "serial": "FOC2345X0AB",
        "mac": "f87b.2041.9a00",
        "version": "17.9.4a",
        "image": "packages.conf",
        "os_type": "IOS-XE",
        "show_version_template": "c9300",
        "uptime_seconds": 120 * 86400 + 11 * 3600 + 52 * 60,
        "interfaces": [["Vlan1", "10.0.0.21", "255.255.255.0", "up", "up"],
                       ["GigabitEthernet0/0", "", "", "down", "down"]]
        + _range_ifaces("GigabitEthernet1/0/", 1, 48, up=(1, 2, 3))
        + _range_ifaces("GigabitEthernet1/1/", 1, 4)
        + _range_ifaces("TenGigabitEthernet1/1/", 1, 8, up=(1,)),
        "inventory": [
            ["c93xx Stack", "c93xx Stack", "C9300-48P", "V02", "{serial}"],
            ["Switch 1", "C9300-48P", "C9300-48P", "V02", "{serial}"],
            ["Switch 1 - Power Supply A", "Switch 1 - Power Supply A",
             "PWR-C1-715WAC", "V02", "LIT23210AB1"],
            ["Switch 1 FRU Uplink Module 1", "8x10G Uplink Module",
             "C9300-NM-8X", "V02", "FOC23400XY1"],
        ],
        "commands": {},
    },
}


VERSION_TEMPLATES = {
    "c2960x": """\
Cisco IOS Software, C2960X Software (C2960X-UNIVERSALK9-M), Version {version}, RELEASE SOFTWARE (fc3)
Technical Support: http://www.cisco.com/techsupport
Copyright (c) 1986-2022 by Cisco Systems, Inc.
Compiled Thu 17-Mar-22 03:10 by prod_rel_team

ROM: Bootstrap program is C2960X boot loader
BOOTLDR: C2960X Boot Loader (C2960X-HBOOT-M) Version 15.2(7r)E2, RELEASE SOFTWARE (fc1)

{hostname} uptime is {uptime}
System returned to ROM by power-on
System restarted at {restarted}
System image file is "flash:{image}"
Last reload reason: power-on


cisco {pid} (APM86XXX) processor (revision B0) with 524288K bytes of memory.
Processor board ID {serial}
Last reset from power-on
1 Virtual Ethernet interface
1 FastEthernet interface
52 Gigabit Ethernet interfaces
The password-recovery mechanism is enabled.

512K bytes of flash-simulated non-volatile configuration memory.
Base ethernet MAC Address       : {mac_colon}
Motherboard assembly number     : 73-15800-08
Power supply part number        : 341-0528-03
Motherboard serial number       : FOC19310ABC
Power supply serial number      : LIT19310XYZ
Model revision number           : B0
Motherboard revision number     : B0
Model number                    : {pid}
Daughterboard assembly number   : 73-14200-02
Daughterboard serial number     : FOC19300DEF
System serial number            : {serial}
Top Assembly Part Number        : 68-100000-06
Top Assembly Revision Number    : A0
Version ID                      : {vid}
CLEI Code Number                : CMM1N00ARB
Hardware Board Revision Number  : 0x13


Switch Ports Model                     SW Version            SW Image
------ ----- -----                     ----------            ----------
*    1 52    {pid:<24}  {version:<21} C2960X-UNIVERSALK9-M


Configuration register is 0xF
""",
    "isr4k": """\
Cisco IOS XE Software, Version {version_xe}
Cisco IOS Software [Bengaluru], ISR Software (X86_64_LINUX_IOSD-UNIVERSALK9-M), Version {version}, RELEASE SOFTWARE (fc2)
Technical Support: http://www.cisco.com/techsupport
Copyright (c) 1986-2023 by Cisco Systems, Inc.
Compiled Tue 14-Feb-23 14:52 by mcpre


ROM: 16.12(2r)

{hostname} uptime is {uptime}
Uptime for this control processor is {uptime}
System returned to ROM by Reload Command
System restarted at {restarted}
System image file is "bootflash:{image}"
Last reload reason: Reload Command


Technology Package License Information:

-----------------------------------------------------------------
Technology    Type             Technology-package Technology-package
                               Current            Next Reboot
-----------------------------------------------------------------
Smart License Perpetual        appxk9             appxk9
Smart License Subscription     None               None

The current crypto throughput level is 250000 kbps


Smart Licensing Status: Smart Licensing Using Policy

cisco {pid} (1RU) processor with 1795979K/6147K bytes of memory.
Processor board ID {serial}
Router operating mode: Autonomous
3 Gigabit Ethernet interfaces
32768K bytes of non-volatile configuration memory.
4194304K bytes of physical memory.
3223551K bytes of flash memory at bootflash:.

Configuration register is 0x2102
""",
    "c9300": """\
Cisco IOS XE Software, Version {version_xe}
Cisco IOS Software [Cupertino], Catalyst L3 Switch Software (CAT9K_IOSXE), Version {version}, RELEASE SOFTWARE (fc3)
Technical Support: http://www.cisco.com/techsupport
Copyright (c) 1986-2023 by Cisco Systems, Inc.
Compiled Fri 20-Oct-23 10:44 by mcpre


ROM: IOS-XE ROMMON
BOOTLDR: System Bootstrap, Version 17.9.1r[FC2], RELEASE SOFTWARE (P)

{hostname} uptime is {uptime}
Uptime for this control processor is {uptime}
System returned to ROM by Reload Command
System restarted at {restarted}
System image file is "flash:{image}"
Last reload reason: Reload Command


Technology Package License Information:

------------------------------------------------------------------------------
Technology-package                                     Technology-package
Current                        Type                       Next reboot
------------------------------------------------------------------------------
network-advantage       Smart License                    network-advantage
dna-advantage           Subscription Smart License       dna-advantage


Smart Licensing Status: Smart Licensing Using Policy

cisco {pid} (X86) processor with 1336697K/6147K bytes of memory.
Processor board ID {serial}
1 Virtual Ethernet interface
52 Gigabit Ethernet interfaces
8 Ten Gigabit Ethernet interfaces
2048K bytes of non-volatile configuration memory.
8388608K bytes of physical memory.
1638400K bytes of Crash Files at crashinfo:.
11264000K bytes of Flash at flash:.

Base Ethernet MAC Address          : {mac_colon}
Motherboard Assembly Number        : 73-18271-03
Motherboard Serial Number          : FOC23450XYZ
Model Revision Number              : A0
Motherboard Revision Number        : A0
Model Number                       : {pid}
System Serial Number               : {serial}
CLEI Code Number                   : INM1A00ARA


Switch Ports Model              SW Version        SW Image              Mode
------ ----- -----              ----------        ----------            ----
*    1 64    {pid:<18} {version_xe:<17} CAT9K_IOSXE           INSTALL


Configuration register is 0x102
""",
}


def xe_version(v):
    """17.6.5 -> 17.06.05, 17.9.4a -> 17.09.04a"""
    parts = v.split(".")
    out = [parts[0]]
    for p in parts[1:]:
        m = re.match(r"(\d+)(.*)", p)
        out.append(f"{int(m.group(1)):02d}{m.group(2)}" if m else p)
    return ".".join(out)


def cisco_uptime(seconds):
    seconds = int(seconds)
    units = [("year", 365 * 86400), ("week", 7 * 86400), ("day", 86400),
             ("hour", 3600), ("minute", 60)]
    parts = []
    for name, size in units:
        n, seconds = divmod(seconds, size)
        if n or name == "minute":
            if n or not parts:
                parts.append(f"{n} {name}{'' if n == 1 else 's'}")
    return ", ".join(parts)


def mask_to_prefix(mask):
    return sum(bin(int(o)).count("1") for o in mask.split("."))


# --------------------------------------------------------------------------
# Command tree
# --------------------------------------------------------------------------

class Node:
    """A keyword in the command tree.

    args: "none" (no trailing args), "optional", "required"
    """

    def __init__(self, help="", fn=None, priv=1, args="none", children=None):
        self.help = help
        self.fn = fn
        self.priv = priv
        self.args = args
        self.children = children or {}


# --------------------------------------------------------------------------
# Transports
# --------------------------------------------------------------------------

def usb_identity(path):
    """vendor:product:serial@usb-port of the USB adapter behind a serial device,
    read from sysfs (Linux). None when the device isn't there or isn't on USB."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISCHR(st.st_mode):
        return None
    d = os.path.realpath(f"/sys/dev/char/{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}")
    while d.startswith("/sys/devices/"):
        if os.path.isfile(os.path.join(d, "idVendor")):
            vals = []
            for k in ("idVendor", "idProduct", "serial"):
                try:
                    with open(os.path.join(d, k), encoding="ascii", errors="replace") as f:
                        vals.append(f.read().strip())
                except OSError:
                    vals.append("")
            return f"{vals[0]}:{vals[1]}:{vals[2]}@{os.path.basename(d)}"
        d = os.path.dirname(d)
    return None


class SerialTransport:
    """A serial port. With wait=True a port that isn't there, or goes away (a USB
    adapter unplugged), is retried every RETRY_S seconds instead of stopping the
    simulator. With pin=True (Linux) the port only opens on the USB adapter it
    first opened on, so another adapter that takes the same name isn't used."""

    RETRY_S = 2.0

    def __init__(self, port, baud, bytesize, parity, stopbits, xonxoff, rtscts, dtr, rts,
                 wait=False, pin=False):
        try:
            import serial  # noqa
        except ImportError:
            sys.exit("pyserial is required for serial mode:  pip install pyserial")
        self.port = port
        self.settings = dict(baudrate=baud, bytesize=bytesize, parity=parity,
                             stopbits=stopbits, xonxoff=xonxoff, rtscts=rtscts, timeout=0)
        self.want = (dtr, rts)  # the lines the session wants, applied again on reopen
        self.wait = wait or pin
        self.pin = pin
        self.identity = None
        self.ser = None
        self._signals = None
        self._gone = False
        self._next_try = 0.0
        self._why = None
        if not self._open() and not self.wait:
            sys.exit(f"Cannot open serial port: {self._why}")

    @property
    def waiting(self):
        return self.ser is None

    def _note(self, why):
        if why != self._why:
            self._why = why
            if self.wait and self.ser is None and why:
                log.info("[%s] waiting: %s", self.port, why)

    def _open(self):
        import serial
        ident = None
        if self.pin:
            ident = usb_identity(self.port)
            if ident is None:
                self._note("not there, or not a USB adapter")
                return False
            if self.identity and ident != self.identity:
                self._note(f"a different adapter ({ident}) is on it; waiting for {self.identity}")
                return False
        ser = serial.Serial()
        ser.port = self.port
        ser.apply_settings(self.settings)
        ser.dtr, ser.rts = self.want  # applied as the port opens
        try:
            ser.open()
        except (serial.SerialException, OSError) as e:
            self._note(str(e))
            return False
        self.ser = ser
        if self.pin and self.identity is None:
            self.identity = ident
            log.info("[%s] pinned to adapter %s", self.port, ident)
        self._signals = None
        self._why = None
        b = self.settings
        log.info("Serial %s open at %d %d%s%s (dtr=%s rts=%s)", self.port, b["baudrate"],
                 b["bytesize"], b["parity"], b["stopbits"], self.want[0], self.want[1])
        return True

    def _lost(self, e):
        if not self.wait:
            raise e
        log.info("[%s] lost the port (%s); waiting for it to come back", self.port, e)
        try:
            self.ser.close()
        except Exception:
            pass
        self.ser = None
        self._gone = True  # the session ends, as when a TCP client goes
        self._next_try = time.time() + self.RETRY_S
        self._why = "lost"

    def read(self, timeout):
        import serial
        if self.ser is None:
            if time.time() >= self._next_try:
                self._next_try = time.time() + self.RETRY_S
                if self._open():
                    return b""
            time.sleep(timeout)
            return b""
        end = time.time() + timeout
        try:
            while True:
                n = self.ser.in_waiting
                if n:
                    data = self.ser.read(n)
                    if data:
                        return data
                if time.time() >= end:
                    return b""
                time.sleep(0.01)
        except (serial.SerialException, OSError) as e:
            self._lost(e)
            return b""

    def write(self, data):
        import serial
        if self.ser is None:
            return
        try:
            self.ser.write(data)
        except (serial.SerialException, OSError) as e:
            self._lost(e)

    def take_new_connection(self):
        return False

    def take_disconnect(self):
        g, self._gone = self._gone, False
        return g

    def set_lines(self, dtr, rts):
        """Drive DTR/RTS, e.g. low while the simulated device is powered off."""
        self.want = (dtr, rts)
        if self.ser is None:
            return
        try:
            self.ser.dtr = dtr
            self.ser.rts = rts
        except Exception as e:
            log.warning("Could not set DTR/RTS: %s", e)

    def signal_changes(self):
        if self.ser is None:
            return None
        try:
            cur = {"CTS": self.ser.cts, "DSR": self.ser.dsr, "CD": self.ser.cd, "RI": self.ser.ri}
        except Exception:
            return None
        if cur != self._signals:
            prev, self._signals = self._signals, cur
            return prev, cur
        return None


class TcpTransport:
    """Single-client TCP listener, handy for testing with telnet or nc."""

    def __init__(self, port, bind="127.0.0.1"):
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((bind, port))
        self.srv.listen(1)
        self.client = None
        self._new = False
        self._gone = False
        self._tstate = 0
        log.info("Listening on tcp %s:%d (telnet %s %d)", bind, port, bind, port)

    def read(self, timeout):
        if self.client is None:
            r, _, _ = select.select([self.srv], [], [], timeout)
            if r:
                self.client, addr = self.srv.accept()
                log.info("TCP client connected from %s:%d", *addr)
                # IAC WILL ECHO, IAC WILL SUPPRESS-GO-AHEAD -> char-at-a-time telnet
                self.client.sendall(bytes([255, 251, 1, 255, 251, 3]))
                self._new = True
            return b""
        r, _, _ = select.select([self.client], [], [], timeout)
        if not r:
            return b""
        try:
            data = self.client.recv(4096)
        except OSError:
            data = b""
        if not data:
            log.info("TCP client disconnected")
            self.client.close()
            self.client = None
            self._gone = True
            return b""
        return self._strip_telnet(data)

    def _strip_telnet(self, data):
        out = bytearray()
        for b in data:
            s = self._tstate
            if s == 0:
                if b == 255:
                    self._tstate = 1
                else:
                    out.append(b)
            elif s == 1:
                if b == 255:
                    out.append(255)
                    self._tstate = 0
                elif b in (251, 252, 253, 254):
                    self._tstate = 2
                elif b == 250:
                    self._tstate = 3
                else:
                    self._tstate = 0
            elif s == 2:
                self._tstate = 0
            elif s == 3:
                if b == 255:
                    self._tstate = 4
            elif s == 4:
                self._tstate = 0 if b == 240 else 3
        return bytes(out)

    def write(self, data):
        if self.client:
            try:
                self.client.sendall(data)
            except OSError:
                pass

    def take_new_connection(self):
        n, self._new = self._new, False
        return n

    def take_disconnect(self):
        g, self._gone = self._gone, False
        return g

    def set_lines(self, dtr, rts):
        pass  # TCP has no modem lines

    def signal_changes(self):
        return None


# --------------------------------------------------------------------------
# Console session
# --------------------------------------------------------------------------

IDLE, LOGIN_USER, LOGIN_PASS, LINE_PASS, ENABLE_PASS, CLI, MORE, CONFIRM = range(8)
STATE_NAMES = ["IDLE", "LOGIN_USER", "LOGIN_PASS", "LINE_PASS", "ENABLE_PASS", "CLI",
               "MORE", "CONFIRM"]
MORE_PROMPT = " --More-- "
DEFAULT_LOGIN_BANNER = CRLF + CRLF + "User Access Verification" + CRLF + CRLF
DEFAULT_SESSION_END_TEXT = (CRLF + "{hostname} con0 is now available" + CRLF * 6 +
                            "Press RETURN to get started." + CRLF * 2)

SUBMODES = {"interface": "config-if", "line": "config-line", "router": "config-router",
            "vlan": "config-vlan", "ip": None}


class Session:
    def __init__(self, transport, profile, opts):
        self.t = transport
        self.p = profile
        self.o = opts
        self.boot_time = time.time() - int(profile.get("uptime_seconds", 0))
        self.hostname = profile["hostname"]
        self.enable_secret = opts.enable_secret or ""
        self.line_password = opts.password
        self.users = {opts.username: [opts.password, opts.privilege]}
        lp = opts.line_privilege if opts.line_privilege is not None else self.p.get("line_privilege", 1)
        self.line_privilege = int(lp)
        self.extra_config = []
        self.last_config_change = None
        self.unknown_commands = {}
        self.exec_tree = self._build_exec_tree()
        self.powered = True
        self.plugged = True
        self.booting = False
        self.boot_queue = []
        self.boot_next = 0.0
        self.boot_interval = 0.0
        self.power_on_at = None
        self.primary = True  # this port logs power and boot events for the device
        self.reset()

    # ---- state -----------------------------------------------------------
    def reset(self):
        self.state = IDLE
        self.buf = ""
        self.priv = 1
        self.mode = "exec"
        self.submode = None
        self.term_len = 24
        self.term_width = 80
        self.history = []
        self.attempts = 0
        self.more_lines = []
        self.confirm_cb = None
        self.last_cr = False
        self.user = ""
        self.pending_user = ""
        self.idle_crs = 0
        self.last_activity = time.time()

    def prompt(self):
        if self.mode == "exec":
            return self.hostname + ("#" if self.priv >= 15 else ">")
        return f"{self.hostname}({self.submode or 'config'})#"

    def write(self, s):
        if not self.plugged:
            return  # cable pulled: nothing reaches the console server
        if self.o.trace:
            log.debug("TX %r", s)
        self.t.write(s.encode("latin-1", "replace"))

    def set_state(self, st):
        if st != self.state:
            log.debug("state %s -> %s", STATE_NAMES[self.state], STATE_NAMES[st])
        self.state = st

    # ---- input -----------------------------------------------------------
    def feed(self, data):
        if self.o.trace:
            log.debug("RX %r", data)
        if not self.plugged:
            return  # cable pulled: nothing reaches the device
        if not self.powered or self.booting:
            log.info("Ignored %d byte(s) while the device is %s", len(data),
                     "powered off" if not self.powered else "booting")
            return
        junk = 0
        for b in data:
            self.last_activity = time.time()
            if b == 0:
                continue
            if b == 0x0A and self.last_cr:
                self.last_cr = False
                continue
            self.last_cr = (b == 0x0D)
            if b in (0x0D, 0x0A):
                ch = "\r"
            elif b > 0x7F:
                junk += 1
                continue
            else:
                ch = chr(b)
            self.handle_char(ch)
        if junk:
            log.info("Ignored %d non-ASCII byte(s) - likely the console server probing at "
                     "a different baud rate", junk)

    def handle_char(self, ch):
        st = self.state
        if st == IDLE:
            if ch == "\r":
                self.idle_crs += 1
                log.info("RX <CR> while idle (#%d) - starting console session", self.idle_crs)
                self.start_session()
        elif st in (LOGIN_USER, LOGIN_PASS, LINE_PASS, ENABLE_PASS, CONFIRM):
            self.handle_text_entry(ch)
        elif st == MORE:
            self.handle_more(ch)
        elif st == CLI:
            self.handle_cli(ch)

    def handle_text_entry(self, ch):
        echo = self.state in (LOGIN_USER, CONFIRM)
        if ch == "\r":
            text, self.buf = self.buf, ""
            self.write(CRLF)
            {LOGIN_USER: self.on_username, LOGIN_PASS: self.on_login_password,
             LINE_PASS: self.on_line_password, ENABLE_PASS: self.on_enable_password,
             CONFIRM: self.on_confirm}[self.state](text)
        elif ch in ("\x08", "\x7f"):
            if self.buf:
                self.buf = self.buf[:-1]
                if echo:
                    self.write("\b \b")
        elif ch == "\x03" and self.state in (ENABLE_PASS, CONFIRM):
            self.buf = ""
            self.write(CRLF)
            self.set_state(CLI)
            self.write(self.prompt())
        elif " " <= ch <= "~":
            self.buf += ch
            if echo:
                self.write(ch)

    # ---- login -----------------------------------------------------------
    def start_session(self):
        self.attempts = 0
        mode = self.o.login
        if self.p.get("connect_text"):
            self.write(self.fill(self.p["connect_text"]))
        if mode == "none":
            self.priv = self.line_privilege
            self.user = ""
            self.set_state(CLI)
            self.write(CRLF + self.prompt())
        elif mode == "line":
            self.write(self.fill(self.p.get("login_banner", DEFAULT_LOGIN_BANNER))
                       + self.fill(self.p.get("password_prompt", "Password: ")))
            self.set_state(LINE_PASS)
        else:
            self.write(self.fill(self.p.get("login_banner", DEFAULT_LOGIN_BANNER))
                       + self.fill(self.p.get("username_prompt", "Username: ")))
            self.set_state(LOGIN_USER)

    def on_username(self, text):
        self.pending_user = text
        log.info("Login attempt: username=%r", text)
        self.write(self.fill(self.p.get("password_prompt", "Password: ")))
        self.set_state(LOGIN_PASS)

    def on_login_password(self, text):
        u = self.users.get(self.pending_user)
        if u and u[0] == text:
            self.user = self.pending_user
            self.priv = int(u[1])
            log.info("Login OK: user=%s privilege=%d", self.user, self.priv)
            self.set_state(CLI)
            self.write(self.fill(self.p.get("login_success_text", "")) + CRLF + self.prompt())
            return
        self.attempts += 1
        log.info("Login FAILED for %r (attempt %d)", self.pending_user, self.attempts)
        self.write(self.fill(self.p.get("login_failed_text", CRLF + "% Login invalid" + CRLF + CRLF)))
        if self.attempts >= 3:
            self.end_session(banner=True)
        else:
            self.write(self.fill(self.p.get("username_prompt", "Username: ")))
            self.set_state(LOGIN_USER)

    def on_line_password(self, text):
        if text == self.line_password:
            self.priv = 1
            log.info("Line password OK")
            self.set_state(CLI)
            self.write(self.fill(self.p.get("login_success_text", "")) + CRLF + self.prompt())
            return
        self.attempts += 1
        log.info("Line password FAILED (attempt %d)", self.attempts)
        if self.attempts >= 3:
            self.write("% Bad passwords" + CRLF)
            self.end_session(banner=True)
        else:
            self.write("Password: ")

    def on_enable_password(self, text):
        if text == self.enable_secret:
            self.priv = 15
            log.info("enable OK")
            self.set_state(CLI)
            self.write(self.prompt())
            return
        self.attempts += 1
        log.info("enable password FAILED (attempt %d)", self.attempts)
        if self.attempts >= 3:
            self.write("% Bad secrets" + CRLF + CRLF)
            self.set_state(CLI)
            self.write(self.prompt())
        else:
            self.write("Password: ")

    def on_confirm(self, text):
        cb, self.confirm_cb = self.confirm_cb, None
        self.set_state(CLI)
        out = cb(text) if cb else None
        if out:
            self.emit(out)
        else:
            self.write(self.prompt())

    def end_session(self, banner=True):
        log.info("Session ended")
        if banner:
            self.write(self.fill(self.p.get("session_end_text", DEFAULT_SESSION_END_TEXT)))
        cfg_keep = (self.hostname, self.enable_secret)
        self.reset()
        self.hostname, self.enable_secret = cfg_keep

    # Device state that belongs to the device, not to the console port it's cabled to
    DEVICE_STATE = ("hostname", "enable_secret", "users", "extra_config",
                    "last_config_change", "boot_time")

    def adopt_state(self, other):
        """Take the device state from the session on the port the device was last
        cabled to, so config changes and uptime follow the device when it moves."""
        for name in self.DEVICE_STATE:
            setattr(self, name, copy.deepcopy(getattr(other, name)))

    def _power_log(self, msg, *args):
        # Every port's session tracks power and boot; only the device's port logs it.
        log.log(logging.INFO if self.primary else logging.DEBUG, msg, *args)

    # ---- power cycle and boot replay --------------------------------------
    def power_cycle(self, off_seconds):
        """Simulate removing power: drop DTR/RTS, stay silent, then boot."""
        log.debug("Power cycle: off for %.1f s", off_seconds)
        self.booting = False
        self.boot_queue = []
        self.end_session(banner=False)
        self.powered = False
        self.t.set_lines(False, False)
        self.power_on_at = time.time() + off_seconds

    def start_boot(self):
        """Power on: raise DTR/RTS and replay the profile's boot_text."""
        self.powered = True
        self.power_on_at = None
        if self.plugged:
            self.t.set_lines(not self.o.no_dtr, not self.o.no_rts)
        self.end_session(banner=False)
        self.boot_time = time.time()
        text = self.fill(self.p.get("boot_text", ""))
        if not text:
            self._power_log("Power on (profile has no boot_text)")
            self._boot_done()
            return
        self.boot_queue = text.replace("\r\n", "\n").split("\n")
        duration = self.o.boot_duration
        if duration is None:
            duration = float(self.p.get("boot_duration", 0))
        self.boot_interval = duration / max(1, len(self.boot_queue))
        self.boot_next = time.time()
        self.booting = True
        self._power_log("Booting: %d lines over %.1f s", len(self.boot_queue), duration)

    def unplug(self):
        """Pull the console cable: DTR/RTS low, nothing in or out."""
        self.end_session(banner=False)
        self.t.set_lines(False, False)
        self.plugged = False

    def plug(self):
        """Reconnect the cable to a running device: DTR/RTS high, silent until
        the console server sends something (a powered-off device stays low)."""
        self.plugged = True
        self.end_session(banner=False)
        if self.powered:
            self.t.set_lines(not self.o.no_dtr, not self.o.no_rts)

    def _boot_done(self):
        self.booting = False
        self._power_log("Boot complete")
        # Only the cabled port shows the login prompt; other ports wait for Return
        # after the device is plugged into them, as a real console would.
        if self.p.get("boot_then_login") and self.plugged:
            self.start_session()

    def _boot_tick(self):
        now = time.time()
        if not self.powered and self.power_on_at and now >= self.power_on_at:
            self.start_boot()
        if not self.booting:
            return
        while self.boot_queue and now >= self.boot_next:
            line = self.boot_queue.pop(0)
            self.write(line + (CRLF if self.boot_queue else ""))
            self.boot_next += self.boot_interval
        if not self.boot_queue:
            self._boot_done()

    def tick(self):
        self._boot_tick()
        if self.o.exec_timeout and self.state != IDLE:
            if time.time() - self.last_activity > self.o.exec_timeout * 60:
                log.info("exec-timeout expired")
                self.write(CRLF)
                self.end_session(banner=True)

    # ---- CLI line editing ------------------------------------------------
    def handle_cli(self, ch):
        if ch == "\r":
            line, self.buf = self.buf, ""
            self.write(CRLF)
            self.execute(line)
        elif ch in ("\x08", "\x7f"):
            if self.buf:
                self.buf = self.buf[:-1]
                self.write("\b \b")
        elif ch == "\x15":  # Ctrl-U
            self.write("\b \b" * len(self.buf))
            self.buf = ""
        elif ch == "\x17":  # Ctrl-W
            new = re.sub(r"\S+\s*$", "", self.buf)
            self.write("\b \b" * (len(self.buf) - len(new)))
            self.buf = new
        elif ch == "\x03":  # Ctrl-C
            self.buf = ""
            if self.mode != "exec":
                self.exit_config()
            self.write(CRLF + self.prompt())
        elif ch == "\x1a":  # Ctrl-Z
            if self.mode != "exec":
                self.buf = ""
                self.write("^Z" + CRLF)
                self.exit_config()
                self.write(self.prompt())
        elif ch == "?":
            self.show_help()
        elif ch == "\t":
            self.complete()
        elif " " <= ch <= "~":
            self.buf += ch
            self.write(ch)

    def handle_more(self, ch):
        erase = "\b" * len(MORE_PROMPT) + " " * len(MORE_PROMPT) + "\b" * len(MORE_PROMPT)
        self.write(erase)
        if ch == " ":
            n = max(1, self.term_len - 1)
        elif ch == "\r":
            n = 1
        else:
            self.more_lines = []
            self.set_state(CLI)
            self.write(self.prompt())
            return
        chunk, self.more_lines = self.more_lines[:n], self.more_lines[n:]
        self.write(CRLF.join(chunk) + CRLF)
        if self.more_lines:
            self.write(MORE_PROMPT)
        else:
            self.set_state(CLI)
            self.write(self.prompt())

    def emit(self, text, filters=None):
        """Write command output with filters and --More-- paging, then the prompt."""
        lines = text.replace("\r\n", "\n").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        for kind, pat in (filters or []):
            lines = self.apply_filter(lines, kind, pat)
        if self.term_len == 0 or len(lines) < self.term_len:
            if lines:
                self.write(CRLF.join(lines) + CRLF)
            self.set_state(CLI)
            self.write(self.prompt())
            return
        page = self.term_len - 1
        self.write(CRLF.join(lines[:page]) + CRLF + MORE_PROMPT)
        self.more_lines = lines[page:]
        self.set_state(MORE)

    @staticmethod
    def apply_filter(lines, kind, pat):
        try:
            rx = re.compile(pat)
        except re.error:
            rx = re.compile(re.escape(pat))
        if kind == "include":
            return [l for l in lines if rx.search(l)]
        if kind == "exclude":
            return [l for l in lines if not rx.search(l)]
        if kind == "begin":
            for i, l in enumerate(lines):
                if rx.search(l):
                    return lines[i:]
            return []
        if kind == "count":
            return [f"Number of lines which match regexp = {sum(1 for l in lines if rx.search(l))}"]
        if kind == "section":
            out, keep = [], False
            for l in lines:
                if not l.startswith(" "):
                    keep = bool(rx.search(l))
                elif rx.search(l):
                    keep = keep or True
                if keep:
                    out.append(l)
            return out
        return lines

    # ---- command parsing -------------------------------------------------
    def visible(self, node):
        return {k: v for k, v in node.children.items() if v.priv <= self.priv}

    def resolve(self, tokens, root):
        node, i = root, 0
        while i < len(tokens):
            kids = self.visible(node)
            if kids:
                tok = tokens[i].lower()
                cands = {k: v for k, v in kids.items() if k.startswith(tok)}
                if tok in cands:
                    cands = {tok: cands[tok]}
                if len(cands) == 1:
                    node = next(iter(cands.values()))
                    i += 1
                    continue
                if len(cands) > 1:
                    return ("ambiguous", i)
            if node.fn and node.args != "none":
                return ("ok", node, tokens[i:])
            return ("invalid", i)
        if node.fn is None or node.args == "required":
            return ("incomplete", node)
        return ("ok", node, [])

    def split_pipe(self, line):
        # IOS: everything after the first '|' is one filter; '|' inside it is regex alternation
        parts = line.split("|", 1)
        cmd = parts[0]
        filters = []
        for f in parts[1:]:
            toks = f.strip().split(None, 1)
            if not toks:
                continue
            kinds = [k for k in ("include", "exclude", "begin", "section", "count")
                     if k.startswith(toks[0].lower())]
            if len(kinds) == 1:
                filters.append((kinds[0], toks[1] if len(toks) > 1 else ""))
        return cmd, filters

    def execute(self, line):
        if not line.strip():
            self.write(self.prompt())
            return
        self.history.append(line.strip())
        log.info("CMD [%s] %s", self.prompt(), line.strip())
        cmd, filters = self.split_pipe(line)
        if self.mode != "exec":
            self.run_config(cmd.strip())
            return
        self.run_exec(cmd, filters, prompt_len=len(self.prompt()))

    def run_exec(self, cmd, filters=None, prompt_len=0):
        tokens = cmd.split()
        res = self.resolve(tokens, self.exec_tree)
        if res[0] == "ok":
            _, node, args = res
            out = node.fn(args)
            if out is SUPPRESS:
                return
            if out:
                self.emit(out, filters)
            else:
                self.write(self.prompt())
            return
        self.note_unknown(cmd.strip(), res[0])
        if res[0] == "invalid" and res[1] == 0:
            self.write("% Unknown command or computer name, or unable to find computer address"
                       + CRLF + self.prompt())
        elif res[0] == "invalid":
            pos = [m.start() for m in re.finditer(r"\S+", cmd)][res[1]]
            self.write(" " * (prompt_len + pos) + "^" + CRLF +
                       "% Invalid input detected at '^' marker." + CRLF + CRLF + self.prompt())
        elif res[0] == "ambiguous":
            self.write(f'% Ambiguous command:  "{cmd.strip()}"' + CRLF + self.prompt())
        elif len(tokens) == 1 and res[1] is self.exec_tree.children.get("show"):
            self.write('% Type "show ?" for a list of subcommands' + CRLF + self.prompt())
        else:
            self.write("% Incomplete command." + CRLF + CRLF + self.prompt())

    def note_unknown(self, cmd, why):
        self.unknown_commands[cmd] = self.unknown_commands.get(cmd, 0) + 1
        log.warning("UNSUPPORTED (%s) command: %r  -> add it to the profile's \"commands\" "
                    "to return custom output", why, cmd)

    # ---- '?' help and Tab ----------------------------------------------
    def _help_tree(self):
        if self.mode == "exec":
            return self.exec_tree
        return Node(children={k: Node(h, fn=lambda a: None, args="optional") for k, h in (
            ("do", "To run exec commands in config mode"),
            ("enable", "Modify enable password parameters"),
            ("end", "Exit from configure mode"),
            ("exit", "Exit from configure mode"),
            ("hostname", "Set system's network name"),
            ("interface", "Select an interface to configure"),
            ("line", "Configure a terminal line"),
            ("no", "Negate a command or set its defaults"),
            ("username", "Establish User Name Authentication"))})

    def show_help(self):
        self.write("?" + CRLF)
        tree = self._help_tree()
        toks = self.buf.split()
        partial = "" if (not self.buf or self.buf.endswith(" ")) else toks.pop()
        node = tree
        for i, t in enumerate(toks):
            res = self.resolve(toks[:i + 1], tree)
            kids = self.visible(node)
            m = [k for k in kids if k.startswith(t.lower())]
            if t.lower() in m:
                m = [t.lower()]
            if len(m) != 1:
                node = None
                break
            node = kids[m[0]]
        if node is None:
            self.write("% Unrecognized command" + CRLF)
        else:
            kids = {k: v for k, v in self.visible(node).items() if k.startswith(partial.lower())}
            if partial:
                self.write("  ".join(sorted(kids)) + CRLF + CRLF)
            else:
                for k in sorted(kids):
                    self.write(f"  {k:<16} {kids[k].help}" + CRLF)
                if node.fn and node is not tree:
                    if node.args != "none":
                        self.write(f"  {'WORD':<16} Argument" + CRLF)
                    if node.args != "required":
                        self.write("  <cr>" + CRLF)
                self.write(CRLF)
        self.write(self.prompt() + self.buf)

    def complete(self):
        if self.mode != "exec" or not self.buf or self.buf.endswith(" "):
            return
        toks = self.buf.split()
        node = self.exec_tree
        for t in toks[:-1]:
            kids = self.visible(node)
            m = [k for k in kids if k.startswith(t.lower())]
            if t.lower() in m:
                m = [t.lower()]
            if len(m) != 1:
                return
            node = kids[m[0]]
        last = toks[-1].lower()
        m = [k for k in self.visible(node) if k.startswith(last)]
        if len(m) == 1:
            add = m[0][len(last):] + " "
            self.buf += add
            self.write(add)

    # ---- config mode -----------------------------------------------------
    def exit_config(self):
        self.mode = "exec"
        self.submode = None
        self.last_config_change = datetime.datetime.now(timezone.utc)
        if not self.o.no_log_messages:
            ts = datetime.datetime.now(timezone.utc).strftime("%b %d %H:%M:%S.%f")[:-3]
            who = self.user or "console"
            self.write(f"*{ts}: %SYS-5-CONFIG_I: Configured from console by {who} on console"
                       + CRLF)

    def run_config(self, cmd):
        toks = cmd.split()
        kw = toks[0].lower()
        if kw == "do":
            self.run_exec(" ".join(toks[1:]))
            return
        if "end".startswith(kw) and len(kw) >= 2:
            self.exit_config()
            self.write(self.prompt())
            return
        if "exit".startswith(kw) and len(kw) >= 2:
            if self.submode:
                self.submode = None
            else:
                self.exit_config()
            self.write(self.prompt())
            return
        if kw == "hostname" and len(toks) == 2:
            self.hostname = toks[1]
        elif kw == "enable" and len(toks) >= 3 and toks[1] in ("secret", "password"):
            self.enable_secret = toks[-1]
        elif kw == "username" and len(toks) >= 4:
            priv = 1
            if "privilege" in toks:
                priv = int(toks[toks.index("privilege") + 1])
            self.users[toks[1]] = [toks[-1], priv]
        else:
            first = kw
            sub = next((v for k, v in SUBMODES.items() if k.startswith(first) and len(first) >= 3
                        and v), None)
            indent = " " if self.submode else ""
            if sub and not self.submode:
                self.extra_config.append("!")
                indent = ""
                self.submode = sub
            self.extra_config.append(indent + cmd)
        self.write(self.prompt())

    # ---- exec command handlers ------------------------------------------
    def _ctx(self):
        up = time.time() - self.boot_time
        restarted = datetime.datetime.fromtimestamp(self.boot_time, timezone.utc)
        mac = self.p["mac"].replace(".", "")
        ctx = dict(self.p)
        ctx.update(
            hostname=self.hostname,
            uptime=cisco_uptime(up),
            restarted=restarted.strftime("%H:%M:%S UTC %a %b %d %Y"),
            version_xe=xe_version(self.p["version"]),
            mac_colon=":".join(mac[i:i + 2] for i in range(0, 12, 2)),
        )
        return ctx

    def cmd_show_version(self, args):
        return VERSION_TEMPLATES[self.p["show_version_template"]].format(**self._ctx())

    def cmd_show_inventory(self, args):
        out = []
        for name, descr, pid, vid, sn in self.p["inventory"]:
            sn = sn.replace("{serial}", self.p["serial"])
            out.append(f'NAME: "{name}", DESCR: "{descr}"')
            out.append(f"PID: {pid:<18}, VID: {vid:<4}, SN: {sn}")
            out.append("")
        return "\n".join(out) + "\n"

    def _config_text(self, startup=False):
        major = ".".join(self.p["version"].split(".")[:2]).split("(")[0]
        lines = ["!"]
        if self.last_config_change and not startup:
            lines += ["! Last configuration change at " +
                      self.last_config_change.strftime("%H:%M:%S UTC %a %b %d %Y") +
                      f" by {self.user or 'console'}", "!"]
        lines += [f"version {major}", "service timestamps debug datetime msec",
                  "service timestamps log datetime msec", "no service password-encryption",
                  "!", f"hostname {self.hostname}", "!", "boot-start-marker",
                  "boot-end-marker", "!"]
        if self.enable_secret:
            lines += ["enable secret 9 $9$sImUlAtEdHaSh$Zk3vJ0Qw1yPpLx7Qe2Rt5sUvWxYzAbCdEfGh",
                      "!"]
        lines += ["no aaa new-model", "!", "no ip domain lookup", "!"]
        for u, (pw, pv) in self.users.items():
            lines.append(f"username {u} privilege {pv} secret 9 $9$sImUlAtEd$Qa1Ws2Ed3Rf4Tg5Yh6")
        lines.append("!")
        for name, ip, mask, status, proto in self.p["interfaces"]:
            lines.append(f"interface {name}")
            if ip:
                lines.append(f" ip address {ip} {mask}")
            else:
                lines.append(" no ip address")
            if status == "administratively down":
                lines.append(" shutdown")
            lines.append("!")
        if not startup:
            lines += self.extra_config
        lines += ["!", "line con 0"]
        if self.o.login == "local":
            lines.append(" login local")
        elif self.o.login == "line":
            lines += [f" password {self.line_password}", " login"]
        lines += [" stopbits 1", "line vty 0 4", " login local", " transport input ssh", "!",
                  "end"]
        return "\n".join(lines)

    def cmd_show_run(self, args):
        body = self._config_text()
        return (f"Building configuration...\n\nCurrent configuration : {len(body)} bytes\n"
                + body + "\n")

    def cmd_show_start(self, args):
        body = self._config_text(startup=True)
        return f"Using {len(body)} out of 524288 bytes\n" + body + "\n"

    def cmd_show_ip_int_brief(self, args):
        out = ["Interface              IP-Address      OK? Method Status                Protocol"]
        for name, ip, mask, status, proto in self.p["interfaces"]:
            method = "NVRAM" if ip else "unset"
            out.append(f"{name:<23}{ip or 'unassigned':<16}YES {method:<6} {status:<21} {proto}")
        return "\n".join(out) + "\n"

    def cmd_show_interfaces(self, args):
        out = []
        base = int(self.p["mac"].replace(".", ""), 16)
        for idx, (name, ip, mask, status, proto) in enumerate(self.p["interfaces"]):
            if args and not name.lower().startswith(args[0].lower()):
                continue
            m = f"{base + idx:012x}"
            mac = f"{m[0:4]}.{m[4:8]}.{m[8:12]}"
            out.append(f"{name} is {status}, line protocol is {proto}")
            hw = "EtherSVI" if name.startswith("Vlan") else "Gigabit Ethernet"
            out.append(f"  Hardware is {hw}, address is {mac} (bia {mac})")
            if ip:
                out.append(f"  Internet address is {ip}/{mask_to_prefix(mask)}")
            out.append("  MTU 1500 bytes, BW 1000000 Kbit/sec, DLY 10 usec,")
        return "\n".join(out) + "\n"

    def cmd_show_clock(self, args):
        now = datetime.datetime.now(timezone.utc)
        return "*" + now.strftime("%H:%M:%S.") + f"{now.microsecond // 1000:03d}" + \
            now.strftime(" UTC %a %b %d %Y") + "\n"

    def cmd_show_users(self, args):
        idle = "00:00:00"
        return ("    Line       User       Host(s)              Idle       Location\n"
                f"*  0 con 0     {self.user or '':<10} idle                 {idle}\n\n"
                "  Interface    User               Mode         Idle     Peer Address\n\n")

    def cmd_show_priv(self, args):
        return f"Current privilege level is {self.priv}\n"

    def cmd_show_history(self, args):
        return "\n".join("  " + h for h in self.history[-20:]) + "\n"

    def cmd_show_terminal(self, args):
        return (f"Line 0, Location: \"\", Type: \"\"\nLength: {self.term_len} lines, "
                f"Width: {self.term_width} columns\nBaud rate (TX/RX) is {self.o.baud}/"
                f"{self.o.baud}, no parity, 1 stopbits, 8 databits\n")

    def cmd_show_license_udi(self, args):
        return ("SlotID   PID                    SN              UDI\n"
                + "-" * 80 + "\n"
                f"*        {self.p['pid']:<22} {self.p['serial']:<15} "
                f"{self.p['pid']}:{self.p['serial']}\n")

    def cmd_dir(self, args):
        fs = "bootflash:" if self.p["os_type"] == "IOS-XE" and "isr" in \
            self.p["show_version_template"] else "flash:"
        return (f"Directory of {fs}/\n\n"
                f"    2  -rw-   {self.p.get('image_size', 25820160):>10}  Mar 17 2022 03:10:00 "
                f"+00:00  {self.p['image']}\n"
                "    3  -rw-         3842  Nov 20 2026 14:01:12 +00:00  vlan.dat\n\n"
                "122185728 bytes total (96364544 bytes free)\n")

    def cmd_terminal_length(self, args):
        if not args or not args[0].isdigit() or int(args[0]) > 512:
            return "% Invalid input detected at '^' marker.\n"
        self.term_len = int(args[0])
        return None

    def cmd_terminal_width(self, args):
        if not args or not args[0].isdigit():
            return "% Invalid input detected at '^' marker.\n"
        self.term_width = int(args[0])
        return None

    def cmd_enable(self, args):
        if self.priv >= 15:
            return None
        if self.enable_secret:
            self.attempts = 0
            self.set_state(ENABLE_PASS)
            self.write("Password: ")
            return SUPPRESS
        self.priv = 15
        return None

    def cmd_disable(self, args):
        self.priv = 1
        return None

    def cmd_exit(self, args):
        self.end_session(banner=True)
        return SUPPRESS

    def cmd_configure(self, args):
        self.mode = "config"
        self.write("Enter configuration commands, one per line.  End with CNTL/Z." + CRLF)
        return None

    def cmd_write_mem(self, args):
        return "Building configuration...\n[OK]\n"

    def cmd_copy_run_start(self, args):
        self.confirm_cb = lambda text: "Building configuration...\n[OK]\n"
        self.set_state(CONFIRM)
        self.write("Destination filename [startup-config]? ")
        return SUPPRESS

    def cmd_ping(self, args):
        tgt = args[0]
        return ("Type escape sequence to abort.\n"
                f"Sending 5, 100-byte ICMP Echos to {tgt}, timeout is 2 seconds:\n!!!!!\n"
                "Success rate is 100 percent (5/5), round-trip min/avg/max = 1/1/2 ms\n")

    def fill(self, text):
        """Substitute {hostname} and {serial} in profile-supplied text."""
        return text.replace("{hostname}", self.hostname).replace("{serial}", str(self.p.get("serial", "")))

    def _custom(self, text):
        return lambda args: self.fill(text)

    def _build_exec_tree(self):
        show = Node("Show running system information", children={
            "version": Node("System hardware and software status", self.cmd_show_version),
            "inventory": Node("Show the physical inventory", self.cmd_show_inventory),
            "running-config": Node("Current operating configuration", self.cmd_show_run, 15),
            "startup-config": Node("Contents of startup configuration", self.cmd_show_start, 15),
            "ip": Node("IP information", children={
                "interface": Node("IP interface status and configuration", children={
                    "brief": Node("Brief summary of IP status and configuration",
                                  self.cmd_show_ip_int_brief)})}),
            "interfaces": Node("Interface status and configuration", self.cmd_show_interfaces,
                               args="optional"),
            "clock": Node("Display the system clock", self.cmd_show_clock),
            "users": Node("Display information about terminal lines", self.cmd_show_users),
            "privilege": Node("Show current privilege level", self.cmd_show_priv),
            "history": Node("Display the session command history", self.cmd_show_history),
            "terminal": Node("Display terminal configuration parameters",
                             self.cmd_show_terminal),
            "license": Node("Show license information", children={
                "udi": Node("Show license UDI information", self.cmd_show_license_udi)}),
        })
        root = Node(children={
            "show": show,
            "enable": Node("Turn on privileged commands", self.cmd_enable, args="optional"),
            "disable": Node("Turn off privileged commands", self.cmd_disable, 15),
            "exit": Node("Exit from the EXEC", self.cmd_exit),
            "logout": Node("Exit from the EXEC", self.cmd_exit),
            "quit": Node("Exit from the EXEC", self.cmd_exit),
            "terminal": Node("Set terminal line parameters", children={
                "length": Node("Set number of lines on a screen", self.cmd_terminal_length,
                               args="required"),
                "width": Node("Set width of the display terminal", self.cmd_terminal_width,
                              args="required"),
                "monitor": Node("Copy debug output to the current terminal line",
                                lambda a: None),
                "no": Node("Negate a command or set its defaults", children={
                    "monitor": Node("Copy debug output to the current terminal line",
                                    lambda a: None)}),
            }),
            "configure": Node("Enter configuration mode", self.cmd_configure, 15, children={
                "terminal": Node("Configure from the terminal", self.cmd_configure, 15)}),
            "write": Node("Write running configuration to memory, network, or terminal",
                          self.cmd_write_mem, 15, children={
                              "memory": Node("Write to NV memory", self.cmd_write_mem, 15)}),
            "copy": Node("Copy from one file to another", priv=15, children={
                "running-config": Node("Copy from current system configuration", priv=15,
                                       children={"startup-config": Node(
                                           "Copy to startup configuration",
                                           self.cmd_copy_run_start, 15)})}),
            "dir": Node("List files on a filesystem", self.cmd_dir, 15, args="optional"),
            "ping": Node("Send echo messages", self.cmd_ping, args="required"),
        })
        # Profile-defined custom commands: {"show environment": "text...", ...}
        for cmd, text in self.p.get("commands", {}).items():
            node = root
            toks = cmd.lower().split()
            for t in toks[:-1]:
                node = node.children.setdefault(t, Node(""))
            leaf = node.children.get(toks[-1])
            if leaf:
                leaf.fn = self._custom(text)
            else:
                node.children[toks[-1]] = Node("(custom)", self._custom(text))
        return root


class VerbatimSession(Session):
    """Replays recorded console output for any vendor.

    Used when a profile sets "engine": "verbatim". There is no command tree,
    config mode or pager: the profile supplies the prompt and a table of
    command -> output, usually recorded from a real device. Login, the
    session-end banner, modem-signal logging and non-ASCII byte logging work the
    same as the Cisco engine.
    """

    def __init__(self, transport, profile, opts):
        self.cmd_table = {}
        for cmd, text in profile.get("commands", {}).items():
            self.cmd_table[self.norm(cmd)] = text
        self.logout_cmds = {self.norm(c) for c in profile.get("logout_commands",
                                                               ["exit", "logout", "quit"])}
        super().__init__(transport, profile, opts)

    def reset(self):
        super().reset()
        self.term_len = 0  # recorded output is replayed without paging

    @staticmethod
    def norm(cmd):
        return " ".join(cmd.strip().split()).lower()

    def prompt(self):
        key = "enable_prompt" if self.priv >= 15 and "enable_prompt" in self.p else "prompt"
        return self.fill(self.p[key])

    def lookup(self, line):
        cmd = self.norm(line)
        if cmd in self.cmd_table:
            return self.cmd_table[cmd]
        # "show version | no-more" -> "show version", and the reverse
        base = self.norm(cmd.split("|", 1)[0])
        for key, text in self.cmd_table.items():
            if self.norm(key.split("|", 1)[0]) == base:
                return text
        # unique abbreviation, token by token ("sh ver" -> "show version")
        toks = base.split()
        hits = [text for key, text in self.cmd_table.items()
                if len(key.split("|", 1)[0].split()) == len(toks)
                and all(k.startswith(t) for k, t in zip(key.split("|", 1)[0].split(), toks))]
        return hits[0] if len(hits) == 1 else None

    def execute(self, line):
        if not line.strip():
            self.write(self.prompt())
            return
        self.history.append(line.strip())
        log.info("CMD [%s] %s", self.prompt(), line.strip())
        if self.norm(line) in self.logout_cmds:
            self.write(CRLF)
            self.end_session(banner=True)
            return
        text = self.lookup(line)
        if text is None:
            self.note_unknown(line.strip(), "not in profile")
            msg = self.p.get("unknown_command_text", "% Unknown command: {command}" + CRLF)
            self.write(self.fill(msg).replace("{command}", line.strip()) + self.prompt())
            return
        self.emit(self.fill(text))

    def show_help(self):
        # No command tree to describe; keep '?' as an ordinary character.
        self.buf += "?"
        self.write("?")

    def complete(self):
        pass


# --------------------------------------------------------------------------
# One device identity across one or more console ports, and its control API
# --------------------------------------------------------------------------
class Device:
    """Holds a session per console port. One port is "plugged" (cabled to the
    device) at a time, so the same device can be moved between ports."""

    def __init__(self, sessions, names, args):
        self.sessions = sessions
        self.names = names
        self.args = args
        self.pending_plug = None  # (time, index) during a move
        self.lock = threading.Lock()
        home = args.active
        if not 0 <= home < len(sessions):
            sys.exit(f"--active must be between 0 and {len(sessions) - 1}")
        # --start-unplugged: cabled to no port, but --active is still the port a
        # plug with no port goes to.
        active = None if getattr(args, "start_unplugged", False) else home
        for i, sess in enumerate(sessions):
            if i != active:
                sess.unplug()
        self.active = active
        self.last_active = home
        self._set_primary()
        log.info("Ports: %s; device cabled to %s", ", ".join(
            f"[{i}] {n}" for i, n in enumerate(names)),
            names[active] if active is not None else "no port")

    def index(self, port):
        if port is None:
            return self.active
        if isinstance(port, int) or (isinstance(port, str) and port.isdigit()):
            i = int(port)
            if 0 <= i < len(self.sessions):
                return i
        if port in self.names:
            return self.names.index(port)
        raise ValueError(f"unknown port {port!r}; use an index 0-{len(self.sessions) - 1} "
                         f"or one of {self.names}")

    def unplug(self):
        if self.active is not None:
            log.info("Unplug from %s", self.names[self.active])
            self.sessions[self.active].unplug()
        self.active = None
        self.pending_plug = None

    def plug(self, port):
        """Cable the device to a port. With no port, it goes back to the port it
        was last cabled to (or --active, if it hasn't been cabled yet)."""
        i = self.index(port)
        if i is None:
            i = self.last_active
        if self.active is not None and self.active != i:
            self.unplug()
        log.info("Plug into %s", self.names[i])
        if i != self.last_active:
            # Same device on a new port: bring its config and uptime along.
            self.sessions[i].adopt_state(self.sessions[self.last_active])
            self.last_active = i
            self._set_primary()
        self.sessions[i].plug()
        self.active = i
        self.pending_plug = None

    def _set_primary(self):
        for i, sess in enumerate(self.sessions):
            sess.primary = (i == self.last_active)

    def move(self, port, gap):
        i = self.index(port)
        if i is None:
            raise ValueError("move needs a target port")
        src = self.names[self.active] if self.active is not None else "no port"
        log.info("Move %s -> %s (%.1f s unplugged)", src, self.names[i], gap)
        self.unplug()
        self.pending_plug = (time.time() + gap, i)

    def set_lines(self, port, dtr, rts):
        i = self.index(port)
        if i is None:
            raise ValueError("no port given and the device isn't cabled to one")
        log.info("Set lines on %s: DTR=%d RTS=%d", self.names[i], dtr, rts)
        self.sessions[i].t.set_lines(dtr, rts)

    def power_cycle(self, off_seconds):
        log.info("Power cycle: off for %.1f s", off_seconds)
        for sess in self.sessions:
            sess.power_cycle(off_seconds)
        for i, sess in enumerate(self.sessions):
            if i != self.active:
                sess.plugged = False

    def tick(self):
        if self.pending_plug and time.time() >= self.pending_plug[0]:
            self.plug(self.pending_plug[1])

    def status(self):
        live = self.sessions[self.active] if self.active is not None else self.sessions[0]
        return {
            "hostname": live.hostname,
            "serial": live.p.get("serial"),
            "pid": live.p.get("pid"),
            "engine": live.p.get("engine", "cisco"),
            "cabled_to": self.names[self.active] if self.active is not None else None,
            "last_cabled_to": self.names[self.last_active],
            "moving_to": self.names[self.pending_plug[1]] if self.pending_plug else None,
            "powered": live.powered,
            "booting": live.booting,
            "ports": [{"index": i, "name": n, "plugged": s.plugged,
                       "session": STATE_NAMES[s.state],
                       "waiting": getattr(s.t, "waiting", False)}
                      for i, (n, s) in enumerate(zip(self.names, self.sessions))],
        }

    def apply(self, action, params):
        if action == "unplug":
            self.unplug()
        elif action == "plug":
            self.plug(params.get("port"))
        elif action == "move":
            self.move(params.get("port"), float(params.get("gap", self.args.move_gap)))
        elif action == "power-cycle":
            self.power_cycle(float(params.get("off_seconds", self.args.off_seconds)))
        elif action == "lines":
            self.set_lines(params.get("port"), bool(params.get("dtr", True)),
                           bool(params.get("rts", True)))
        else:
            raise ValueError(f"unknown action {action!r}")


class ControlAPI:
    """Small HTTP API. Handlers queue actions; the main loop applies them, so all
    device state changes happen on one thread."""

    ACTIONS = ("unplug", "plug", "move", "power-cycle", "lines")

    def __init__(self, device, bind, port, token):
        self.device = device
        self.token = token
        self.loopback_only = is_loopback(bind)
        self.actions = queue.Queue()
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *a):
                log.debug("API %s", fmt % a)

            def _send(self, code, body):
                data = json.dumps(body, indent=2).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _authorized(self):
                # Browsers send Origin on cross-site requests; API clients (curl,
                # scripts, the portal agent) don't. Refusing it blocks CSRF.
                if self.headers.get("Origin"):
                    self._send(403, {"error": "browser requests are not accepted"})
                    return False
                # Against DNS rebinding: a loopback-bound API only answers to a
                # loopback Host name.
                if api.loopback_only:
                    host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
                    if not is_loopback(host):
                        self._send(403, {"error": f"Host {host!r} is not a loopback name"})
                        return False
                if not api.token:
                    return True
                if hmac.compare_digest(self.headers.get("Authorization", ""),
                                       f"Bearer {api.token}"):
                    return True
                self._send(401, {"error": "missing or wrong bearer token"})
                return False

            def do_GET(self):
                if not self._authorized():
                    return
                if self.path.rstrip("/") in ("", "/status"):
                    with api.device.lock:
                        self._send(200, api.device.status())
                else:
                    self._send(404, {"error": "use GET /status or POST /<action>",
                                     "actions": list(ControlAPI.ACTIONS)})

            def do_POST(self):
                if not self._authorized():
                    return
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
                if ctype != "application/json":
                    self._send(415, {"error": "send Content-Type: application/json"})
                    return
                action = self.path.strip("/")
                if action not in ControlAPI.ACTIONS:
                    self._send(404, {"error": f"unknown action {action!r}",
                                     "actions": list(ControlAPI.ACTIONS)})
                    return
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    params = json.loads(self.rfile.read(n) or b"{}") if n else {}
                    if not isinstance(params, dict):
                        raise ValueError("body must be a JSON object")
                except (ValueError, json.JSONDecodeError) as e:
                    self._send(400, {"error": f"bad JSON body: {e}"})
                    return
                done = threading.Event()
                result = {}
                api.actions.put((action, params, done, result))
                if not done.wait(5):
                    self._send(504, {"error": "action not applied within 5 s"})
                elif "error" in result:
                    self._send(400, result)
                else:
                    self._send(200, result["status"])

        self.server = ThreadingHTTPServer((bind, port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        log.info("Control API on http://%s:%d (%s)", bind, port,
                 "bearer token required" if token else "no token")

    def drain(self):
        while True:
            try:
                action, params, done, result = self.actions.get_nowait()
            except queue.Empty:
                return
            with self.device.lock:
                try:
                    self.device.apply(action, params)
                    result["status"] = self.device.status()
                except (ValueError, TypeError) as e:
                    result["error"] = str(e)
            done.set()


def is_loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


# --------------------------------------------------------------------------
# Profile checker (--check-profile)
# --------------------------------------------------------------------------
PROFILE_MAX_BYTES = 256 * 1024
TEXT_KEYS = {"connect_text", "login_banner", "username_prompt", "password_prompt",
             "login_success_text", "login_failed_text", "session_end_text",
             "unknown_command_text", "boot_text"}
INFO_KEYS = {"description", "provenance", "vendor", "model"}
VERBATIM_KEYS = TEXT_KEYS | INFO_KEYS | {
    "engine", "hostname", "prompt", "enable_prompt", "commands", "logout_commands",
    "boot_duration", "boot_then_login", "line_privilege", "pid", "os_type", "version", "serial"}
SECRET_KEY = re.compile(r"(?i)(pass(word|wd|phrase)?|secret|community|token|credential|private|psk|(^|_)key$)")
DOC_V4 = ("192.0.2.", "198.51.100.", "203.0.113.")
RX_V4 = re.compile(r"(?<![\w.])((?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3})(?![\w.]*\d)")
RX_V6 = re.compile(r"(?i)(?<![\w:.])([0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7})(?:/\d{1,3})?(?![\w:])")
RX_VERSIONISH = re.compile(r"(?i)\b(version|ver|release|firmware|software|boot|rev|build|v)\W{0,3}$")


def real_addresses(text):
    """IP addresses in text that could be real: anything but documentation ranges
    (192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24, 198.18.0.0/15, 2001:db8::/32),
    loopback, multicast, masks, link-local fe80::200:ff:fe00:x and version numbers."""
    found = []
    for m in RX_V4.finditer(text):
        old = m.group(1)
        if RX_VERSIONISH.search(text[max(0, m.start() - 12):m.start()]):
            continue
        ip = ipaddress.IPv4Address(old)
        inv = (~int(ip)) & 0xFFFFFFFF
        mask = int(ip) != 0 and (inv & (inv + 1)) == 0
        if (ip.packed[0] == 0 or old == "255.255.255.255" or mask or old.startswith("255.")
                or ip.is_loopback or ip.is_multicast or old.startswith(DOC_V4)
                or ip in ipaddress.ip_network("198.18.0.0/15")):
            continue
        found.append(old)
    for m in RX_V6.finditer(text):
        try:
            ip = ipaddress.IPv6Address(m.group(1))
        except ValueError:
            continue
        if not (ip.is_unspecified or ip.is_loopback or ip.is_multicast
                or ip in ipaddress.ip_network("2001:db8::/32")
                or ip in ipaddress.ip_network("fe80::200:ff:fe00:0/112")):
            found.append(m.group(1))
    return found


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield k
            yield from _strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


class _NullTransport:
    def __init__(self):
        self.out = []

    def write(self, data):
        self.out.append(data)

    def set_lines(self, dtr, rts):
        pass


def check_profile(raw):
    """Check a profile file's bytes. Returns (profile, notes); raises ValueError with
    the reason when the simulator shouldn't run it."""
    if len(raw) > PROFILE_MAX_BYTES:
        raise ValueError(f"it's over {PROFILE_MAX_BYTES // 1024} KB, the most a profile can be")
    try:
        p = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise ValueError(f"it isn't valid JSON ({e})") from None
    if not isinstance(p, dict):
        raise ValueError("it must be a JSON object")
    notes = []
    engine = p.get("engine", "cisco")
    if engine not in ("cisco", "verbatim"):
        raise ValueError('engine must be "verbatim", or left out for a built-in profile with changes')
    for k in p:
        if SECRET_KEY.search(k) and not k.endswith("_prompt"):
            raise ValueError(f"it has a key named like a secret ({k}); logins are set on the "
                             "command line, not in a profile")
    if engine == "verbatim":
        missing = [k for k in ("hostname", "prompt", "commands") if k not in p]
        if missing:
            raise ValueError(f"a verbatim profile needs {', '.join(missing)}")
        allowed = VERBATIM_KEYS
    else:
        base = p.get("base", "c9300")
        if base not in PROFILES:
            raise ValueError(f"base must be one of {', '.join(PROFILES)}")
        allowed = set(PROFILES[base]) | TEXT_KEYS | INFO_KEYS | {
            "base", "boot_duration", "boot_then_login", "line_privilege"}
        tmpl = p.get("show_version_template", PROFILES[base]["show_version_template"])
        if tmpl not in VERSION_TEMPLATES:
            raise ValueError(f"show_version_template must be one of {', '.join(VERSION_TEMPLATES)}")
    unknown = sorted(set(p) - allowed)
    if unknown:
        raise ValueError(f"the simulator doesn't use these keys (a typo?): {', '.join(unknown)}")
    for k in (TEXT_KEYS | {"hostname", "prompt", "enable_prompt", "serial", "pid", "os_type",
                           "version"}) & set(p):
        if not isinstance(p[k], str):
            raise ValueError(f"{k} must be text")
    if "boot_duration" in p and (isinstance(p["boot_duration"], bool)
                                 or not isinstance(p["boot_duration"], (int, float))
                                 or p["boot_duration"] < 0):
        raise ValueError("boot_duration must be a number of seconds")
    if "boot_then_login" in p and not isinstance(p["boot_then_login"], bool):
        raise ValueError("boot_then_login must be true or false")
    if "line_privilege" in p and p["line_privilege"] not in (1, 15):
        raise ValueError("line_privilege must be 1 or 15")
    cmds = p.get("commands", {})
    if not isinstance(cmds, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                             for k, v in cmds.items()):
        raise ValueError("commands must map each command to the text it prints")
    if engine == "verbatim":
        if not cmds:
            raise ValueError("commands is empty")
        lc = p.get("logout_commands", ["exit"])
        if not isinstance(lc, list) or not all(isinstance(x, str) for x in lc):
            raise ValueError("logout_commands must be a list of commands")
        for key in ("prompt", "enable_prompt"):
            if key in p and not p[key].strip():
                raise ValueError(f"{key} is empty")
        if "{hostname}" not in p["prompt"] and p["hostname"] not in p["prompt"]:
            notes.append("the prompt doesn't show the hostname, so --hostname won't change it")
        seen = {}
        for c in cmds:
            n = VerbatimSession.norm(c)
            if n in seen:
                raise ValueError(f"commands '{seen[n]}' and '{c}' are the same command")
            seen[n] = c
            if n in {VerbatimSession.norm(x) for x in lc}:
                notes.append(f"'{c}' is also a logout command, so its output never shows")
    found = sorted({a for text in _strings(p) for a in real_addresses(text)})
    if found:
        notes.append(f"{len(found)} address(es) outside the documentation ranges, such as "
                     f"{', '.join(found[:3])}: if they came from a real network, replace them "
                     "with 192.0.2.x, 198.51.100.x, 203.0.113.x or 2001:db8::x before sharing")
    # Replay: every recorded command (or, for a Cisco profile, the show commands)
    # must run in the simulator and print something.
    opts = parse_args(["--tcp", "0", "--login", "none", "--no-log-messages"])
    try:
        profile = load_profile(argparse.Namespace(profile="c9300", profile_file=None,
                                                  hostname=None, serial=None), p)
    except SystemExit as e:
        raise ValueError(str(e)) from None
    t = _NullTransport()
    cls = VerbatimSession if engine == "verbatim" else Session
    sess = cls(t, profile, opts)
    sess.priv, sess.state = 15, CLI
    sess.last_activity = time.time()
    lc = {VerbatimSession.norm(x) for x in profile.get("logout_commands", ["exit"])}
    to_run = [c for c in cmds if VerbatimSession.norm(c) not in lc] if engine == "verbatim" else \
        ["terminal length 0", "show version", "show inventory", "show running-config", *cmds]
    for c in to_run:
        t.out.clear()
        try:
            sess.execute(c)
        except Exception as e:  # noqa: BLE001  a crash here would be a crash on a console
            raise ValueError(f"'{c}' fails in the simulator: {type(e).__name__}: {e}") from None
        if engine == "verbatim" and sess.unknown_commands:
            raise ValueError(f"'{c}' doesn't resolve to its own recorded output")
    return profile, notes, to_run


def check_profile_main(path):
    try:
        with open(path, "rb") as f:
            raw = f.read(PROFILE_MAX_BYTES + 1)
        profile, notes, ran = check_profile(raw)
    except OSError as e:
        print(f"{path}: can't read it: {e.strerror}")
        sys.exit(1)
    except ValueError as e:
        print(f"{path}: refused: {e}")
        sys.exit(1)
    what = " ".join(x for x in (profile.get("pid"), profile.get("os_type"), profile.get("version"))
                    if x)
    print(f"{path}: ok: {profile['hostname']} ({profile.get('engine', 'cisco')}"
          f"{', ' + what if what else ''}), {len(ran)} command{'' if len(ran) == 1 else 's'} replayed")
    for n in notes:
        print(f"  note: {n}")
    sys.exit(0)


# --------------------------------------------------------------------------
# Self-test: log in on a TCP console and check the device answers as itself
# --------------------------------------------------------------------------
RX_TELNET = re.compile(rb"\xff[\xfb-\xfe].|\xff[^\xfb-\xfe\xff]")


def fill_text(text, profile):
    return text.replace("{hostname}", profile["hostname"]).replace(
        "{serial}", str(profile.get("serial", "")))


def selftest_check(host, port, profile, args, timeout=10.0):
    """Log in on host:port the way a console server would, run one command and
    check the answer. Returns (ok, message)."""
    verbatim = profile.get("engine") == "verbatim"
    if verbatim:
        prompts = [fill_text(profile[k], profile).strip()
                   for k in ("prompt", "enable_prompt") if profile.get(k)]
    else:
        prompts = [profile["hostname"] + ">", profile["hostname"] + "#"]
    user_p = fill_text(profile.get("username_prompt", "Username: "), profile).strip()
    pass_p = fill_text(profile.get("password_prompt", "Password: "), profile).strip()
    deadline = time.time() + timeout
    try:
        conn = socket.create_connection((host, port), timeout=3)
    except OSError as e:
        return False, f"can't connect to {host}:{port}: {e.strerror or e}"
    with conn:
        buf = b""

        def read_until(*marks):
            nonlocal buf
            while True:
                text = RX_TELNET.sub(b"", buf).decode("latin-1")
                if any(m and m in text for m in marks) or time.time() >= deadline:
                    return text
                conn.settimeout(max(0.05, min(0.5, deadline - time.time())))
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    return text
                if not chunk:
                    return text
                buf += chunk

        def say(line):
            nonlocal buf
            buf = b""
            conn.sendall(line.encode() + b"\r")

        try:
            say("")
            text = read_until(user_p, pass_p, *prompts)
            if not text.strip():
                return False, (f"no answer on port {port} (unplugged from it, or another "
                               "client is connected)")
            if user_p and user_p in text and not any(p in text for p in prompts):
                say(args.username)
                text = read_until(pass_p, *prompts)
            if pass_p and pass_p in text and not any(p in text for p in prompts):
                say(args.password)
                text = read_until(user_p, *prompts)
            if not any(p in text for p in prompts):
                return False, f"no CLI prompt on port {port}: the login was refused or timed out"
            if verbatim:
                cmds = [(c, t) for c, t in profile["commands"].items() if t.strip()]
                cmd, recorded = next(
                    (ct for ct in cmds if re.search(r"(?i)version|status", ct[0])),
                    cmds[0] if cmds else next(iter(profile["commands"].items())))
                say(cmd)
                out = read_until(*prompts)
                want = next((ln.strip() for ln in fill_text(recorded, profile).splitlines()
                             if ln.strip()), "")
                if want and want not in out:
                    return False, f"'{cmd}' on port {port} didn't print its recorded output"
                if not any(p in out for p in prompts):
                    return False, f"'{cmd}' on port {port} didn't return to the prompt"
                return True, f"{profile['hostname']} answered '{cmd}' on port {port}"
            say("terminal length 0")
            read_until(*prompts)
            say("show version")
            out = read_until(*prompts)
            missing = [what for what, val in (("hostname", profile["hostname"]),
                                              ("serial", profile.get("serial")))
                       if val and str(val) not in out]
            if missing:
                return False, (f"show version on port {port} didn't name the device's "
                               f"{' and '.join(missing)}")
            return True, f"{profile['hostname']} answered show version on port {port}"
        finally:
            logout = (profile.get("logout_commands") or ["exit"])[0] if verbatim else "exit"
            try:
                conn.sendall(logout.encode() + b"\r")
            except OSError:
                pass


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def selftest(args, argv, profile):
    """--selftest. With --tcp, check the simulator listening there; with no port,
    start one with the same options on a free loopback port, check it, stop it."""
    import subprocess
    import tempfile
    timeout = 10.0
    if args.boot:
        timeout += args.boot_duration if args.boot_duration is not None else \
            float(profile.get("boot_duration", 0))
    if args.tcp:
        names = [None] * len(args.port) + list(args.tcp)
        port = names[args.active] if 0 <= args.active < len(names) and names[args.active] \
            else args.tcp[0]
        host = "127.0.0.1" if args.bind in ("0.0.0.0", "::", "") else args.bind
        ok, msg = selftest_check(host, port, profile, args, timeout)
    elif args.port:
        sys.exit("--selftest checks a TCP port: give --tcp, or no port to test a copy")
    else:
        port = free_port()
        child_argv = [a for a in argv if a != "--selftest"]
        cmd = [sys.executable, os.path.abspath(__file__), *child_argv,
               "--tcp", str(port), "--bind", "127.0.0.1"]
        with tempfile.TemporaryFile() as out:
            child = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT)
            try:
                up = time.time() + 5
                while time.time() < up and child.poll() is None:
                    try:
                        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                        break
                    except OSError:
                        time.sleep(0.1)
                time.sleep(0.2)  # let it accept the probe connection and see it go
                ok, msg = selftest_check("127.0.0.1", port, profile, args, timeout)
            finally:
                child.terminate()
                try:
                    child.wait(5)
                except subprocess.TimeoutExpired:
                    child.kill()
            if not ok:
                out.seek(0)
                tail = out.read().decode(errors="replace").splitlines()[-10:]
                msg += "\n  simulator log:\n    " + "\n    ".join(tail)
    print(f"selftest: {'ok' if ok else 'FAILED'}: {msg}")
    sys.exit(0 if ok else 1)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def load_profile(args, data=None):
    base = args.profile
    data = {} if data is None else data
    if args.profile_file:
        with open(args.profile_file) as f:
            data = json.load(f)
    if data:
        base = data.get("base", base)
    if data.get("engine") == "verbatim":
        missing = [k for k in ("hostname", "prompt", "commands") if k not in data]
        if missing:
            sys.exit(f"Verbatim profile is missing: {', '.join(missing)}")
        p = dict(data)
        if args.hostname:
            p["hostname"] = args.hostname
        if args.serial:
            p["serial"] = args.serial
        return p
    if base not in PROFILES:
        sys.exit(f"Unknown profile {base!r}; choose from {', '.join(PROFILES)}")
    p = copy.deepcopy(PROFILES[base])
    p.update({k: v for k, v in data.items() if k != "base"})
    if args.hostname:
        p["hostname"] = args.hostname
    if args.serial:
        p["serial"] = args.serial
    if p["show_version_template"] not in VERSION_TEMPLATES:
        sys.exit(f"Unknown show_version_template {p['show_version_template']!r}")
    return p


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Simulate a Cisco IOS/IOS-XE serial console.",
                                 formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    where = ap.add_argument_group("where to listen (one required)")
    where.add_argument("--port", action="append", default=[],
                       help="serial device, e.g. /dev/ttyUSB0 or COM3; repeat for move mode")
    where.add_argument("--tcp", type=int, metavar="PORT", action="append", default=[],
                       help="listen on a TCP port instead (for testing with telnet)")
    where.add_argument("--bind", default="127.0.0.1", help="TCP bind address")

    ser = ap.add_argument_group("serial settings")
    ser.add_argument("--baud", type=int, default=9600)
    ser.add_argument("--bytesize", type=int, default=8, choices=[5, 6, 7, 8])
    ser.add_argument("--parity", default="N", choices=list("NEOMS"))
    ser.add_argument("--stopbits", type=float, default=1, choices=[1, 1.5, 2])
    ser.add_argument("--xonxoff", action="store_true", help="software flow control")
    ser.add_argument("--rtscts", action="store_true", help="hardware flow control")
    ser.add_argument("--no-dtr", action="store_true", help="leave DTR deasserted")
    ser.add_argument("--no-rts", action="store_true", help="leave RTS deasserted")
    ser.add_argument("--wait-for-port", action="store_true",
                     help="a serial port that isn't there, or goes away, is retried every "
                          "2 s instead of stopping the simulator")
    ser.add_argument("--pin-adapter", action="store_true",
                     help="(Linux) open each serial port only on the USB adapter it first "
                          "opened on (vendor, product, serial number, USB port); implies "
                          "--wait-for-port")

    dev = ap.add_argument_group("device")
    dev.add_argument("--profile", default="c9300", help=f"built-in: {', '.join(PROFILES)}")
    dev.add_argument("--profile-file", help="JSON profile (see --dump-profile)")
    dev.add_argument("--hostname", help="override profile hostname")
    dev.add_argument("--serial", help="override profile serial number")
    dev.add_argument("--list-profiles", action="store_true")
    dev.add_argument("--dump-profile", metavar="NAME", help="print a profile as JSON and exit")
    dev.add_argument("--check-profile", metavar="FILE",
                     help="check a JSON profile (structure, types, prompts, size, addresses "
                          "that look real) and replay its commands, then exit 0 or 1")

    auth = ap.add_argument_group("console login")
    auth.add_argument("--login", default="local", choices=["none", "line", "local"],
                      help="none = straight to prompt; line = Password: only; "
                           "local = Username:/Password:")
    auth.add_argument("--username", default="cisco")
    auth.add_argument("--password", default=None,
                      help="login / line password (default cisco)")
    auth.add_argument("--password-file", metavar="FILE",
                      help="read the password from a file (or set CONSOLE_SIM_PASSWORD), "
                           "so it doesn't show in the process list")
    auth.add_argument("--privilege", type=int, default=1, choices=[1, 15],
                      help="privilege level of --username after login")
    auth.add_argument("--line-privilege", type=int, choices=[1, 15], default=None,
                      help="privilege level with --login none (default: the profile's "
                           "line_privilege, else 1)")
    auth.add_argument("--enable-secret", default=None,
                      help="enable secret ('' = enable without a password)")
    auth.add_argument("--enable-secret-file", metavar="FILE",
                      help="read the enable secret from a file (or set CONSOLE_SIM_ENABLE_SECRET); "
                           "an empty file means enable without a password")
    auth.add_argument("--exec-timeout", type=float, default=0,
                      help="minutes of inactivity before logout (0 = never)")

    power = ap.add_argument_group("power and boot")
    power.add_argument("--boot", action="store_true",
                       help="replay the profile's boot_text when the simulator starts")
    power.add_argument("--boot-duration", type=float, default=None, metavar="SECONDS",
                       help="spread boot_text over this many seconds (default: the "
                            "profile's boot_duration, else as fast as the line allows)")
    power.add_argument("--off-seconds", type=float, default=3.0,
                       help="how long a power cycle (SIGUSR1) keeps the device off")

    move = ap.add_argument_group("move mode and control API")
    move.add_argument("--active", type=int, default=0, metavar="INDEX",
                      help="port the device starts cabled to (ports are numbered in the "
                           "order given, serial first, then TCP)")
    move.add_argument("--start-unplugged", action="store_true",
                      help="start with the device cabled to no port; a plug with no port "
                           "then cables it to --active")
    move.add_argument("--move-gap", type=float, default=2.0, metavar="SECONDS",
                      help="default time a move leaves the device unplugged")
    move.add_argument("--api", type=int, metavar="PORT",
                      help="serve the HTTP control API on this port")
    move.add_argument("--api-bind", default="127.0.0.1",
                      help="control API bind address; anything but loopback needs a token")
    move.add_argument("--api-token", default=os.environ.get("CONSOLE_SIM_API_TOKEN"),
                      help="bearer token for the control API (or CONSOLE_SIM_API_TOKEN)")

    misc = ap.add_argument_group("misc")
    misc.add_argument("--no-log-messages", action="store_true",
                      help="don't print %%SYS-5-CONFIG_I style messages to the console")
    misc.add_argument("--log-file", help="also write the activity log to this file")
    misc.add_argument("--trace", action="store_true", help="log every byte in and out")
    misc.add_argument("--selftest", action="store_true",
                      help="log in, run show version (or a recorded profile's first "
                           "command), check the device answers as itself and exit 0 or 1. "
                           "With --tcp it checks the simulator on that port; with no port "
                           "it starts a copy on a free loopback port")
    args = ap.parse_args(argv)
    try:
        args.password = secret_value(args.password, args.password_file,
                                     "CONSOLE_SIM_PASSWORD", "--password")
        args.enable_secret = secret_value(args.enable_secret, args.enable_secret_file,
                                          "CONSOLE_SIM_ENABLE_SECRET", "--enable-secret")
    except ValueError as e:
        ap.error(str(e))
    return args


def secret_value(value, path, env, flag):
    """A password from the command line, a file or the environment, in that order,
    else the default "cisco". A file holds the value on its first line."""
    if value is not None and path:
        raise ValueError(f"give {flag} or {flag}-file, not both")
    if value is not None:
        return value
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                return f.readline().rstrip("\r\n")
        except OSError as e:
            raise ValueError(f"can't read {flag}-file {path}: {e.strerror}") from None
    if env in os.environ:
        return os.environ[env]
    return "cisco"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    args = parse_args(argv)

    if args.list_profiles:
        for k, v in PROFILES.items():
            print(f"{k:<10} {v['description']}  ({v['pid']}, {v['version']})")
        return
    if args.dump_profile:
        p = copy.deepcopy(PROFILES[args.dump_profile])
        p = {"base": args.dump_profile, **p}
        print(json.dumps(p, indent=2))
        return
    if args.check_profile:
        check_profile_main(args.check_profile)
    if args.selftest:
        selftest(args, argv, load_profile(args))
    if not args.port and not args.tcp:
        sys.exit("Specify --port <serial device> or --tcp <port>")

    handlers = [logging.StreamHandler(sys.stderr)]
    if args.log_file:
        handlers.append(logging.FileHandler(args.log_file))
    logging.basicConfig(level=logging.DEBUG if args.trace else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", handlers=handlers)

    profile = load_profile(args)
    log.info("Profile: %s %s, hostname %s, serial %s, version %s, engine %s",
             profile.get("pid", "?"), profile.get("os_type", "?"), profile["hostname"],
             profile.get("serial", "?"), profile.get("version", "?"),
             profile.get("engine", "cisco"))
    log.info("Login mode: %s (user %s / priv %d), enable secret %s", args.login,
             args.username, args.privilege, "set" if args.enable_secret else "none")

    if args.pin_adapter and not sys.platform.startswith("linux"):
        sys.exit("--pin-adapter reads USB details from sysfs, so it needs Linux")
    if args.api and not args.api_token and not is_loopback(args.api_bind):
        sys.exit("--api-bind other than loopback needs --api-token (or CONSOLE_SIM_API_TOKEN)")

    transports, names = [], []
    for dev in args.port:
        transports.append(SerialTransport(dev, args.baud, args.bytesize, args.parity,
                                          args.stopbits, args.xonxoff, args.rtscts,
                                          not args.no_dtr, not args.no_rts,
                                          wait=args.wait_for_port, pin=args.pin_adapter))
        names.append(dev)
    for tcp_port in args.tcp:
        transports.append(TcpTransport(tcp_port, args.bind))
        names.append(f"tcp:{tcp_port}")

    cls = VerbatimSession if profile.get("engine") == "verbatim" else Session
    sessions = [cls(t, profile, args) for t in transports]
    device = Device(sessions, names, args)
    api = ControlAPI(device, args.api_bind, args.api, args.api_token) if args.api else None

    power_cycle_requested = []
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, lambda *_: power_cycle_requested.append(True))
        log.info("Send SIGUSR1 to power-cycle the device (kill -USR1 %d)", os.getpid())
    # A serial device boots at once; on TCP, boot waits for the first client on
    # the cabled port so its output isn't lost.
    boot_pending = bool(args.boot)
    if boot_pending and (device.active is None or not names[device.active].startswith("tcp:")):
        device.power_cycle(0)
        boot_pending = False
    slice_s = 0.1 / len(transports)
    try:
        while True:
            for i, (transport, session) in enumerate(zip(transports, sessions)):
                data = transport.read(slice_s)
                new_conn = transport.take_new_connection()
                if new_conn or transport.take_disconnect():
                    session.end_session(banner=False)
                if new_conn and boot_pending and i == device.active:
                    boot_pending = False
                    device.power_cycle(0)
                if data:
                    session.feed(data)
                sig = transport.signal_changes()
                if sig:
                    prev, cur = sig
                    log.info("[%s] Modem signals %s%s", names[i],
                             " ".join(f"{k}={int(v)}" for k, v in cur.items()),
                             "" if prev is None else "  (changed)")
            if power_cycle_requested:
                power_cycle_requested.clear()
                with device.lock:
                    device.power_cycle(args.off_seconds)
            if api:
                api.drain()
            with device.lock:
                device.tick()
                for session in sessions:
                    session.tick()
    except KeyboardInterrupt:
        pass
    finally:
        unknown = {}
        for session in sessions:
            for c, n in session.unknown_commands.items():
                unknown[c] = unknown.get(c, 0) + n
        if unknown:
            log.info("Unsupported commands seen this run:")
            for c, n in sorted(unknown.items(), key=lambda x: -x[1]):
                log.info("  %3d x %s", n, c)


if __name__ == "__main__":
    main()
