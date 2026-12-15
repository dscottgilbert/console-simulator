#!/usr/bin/env python3
"""Record a network device's console and turn it into a console-simulator profile.

  capture.py --vendor junos --serial /dev/ttyUSB0 --out junos-ex2300
  capture.py --vendor eos --ssh 192.0.2.10:3004 --ssh-user sysadmin --out arista-7050
  capture.py --rescrub junos-ex2300 --scrub LAB-CORE-7=lab-switch

Reaches the console one of three ways: a local serial port, SSH to a console-server
port (many console servers give each serial port its own SSH port, such as 3000+N),
or a raw TCP port.
Writes four files in --out:

  profile.json              the scrubbed profile: send this one
  LOCAL-scrub-report.md     every real value it replaced: keep in the lab
  LOCAL-raw-transcript.log  everything the console sent: keep in the lab
  LOCAL-capture.json        the unscrubbed capture, for --rescrub: keep in the lab

Passwords come from CAPTURE_PASSWORD (device login), CAPTURE_SSH_PASSWORD (console
server) and CAPTURE_ENABLE_PASSWORD, or are asked for. They are never written down.
Instructions: README.md beside this script.
"""
import argparse
import datetime
import getpass
import json
import os
import re
import socket
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from scrub import Scrubber  # noqa: E402

TOOL = "console-simulator capture kit 1"
UNKNOWN_CMD = "capture-kit-unknown-command"
ECHO_WAIT = 5  # seconds a command may bring back nothing at all before it is sent again
RESENDS = 2
RX_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[@-Z\\-_]|\][^\x07]*\x07)")
RX_USER_PROMPT = re.compile(r"(?i)(user ?name|login|user)\s*:\s*$")
RX_PASS_PROMPT = re.compile(r"(?i)pass(word|code)?\s*:\s*$")
RX_REFUSED = re.compile(r"(?i)incorrect|invalid|denied|fail")
RX_FIRST = re.compile(r"(?i)(user ?name|login|user|pass(word|code)?)\s*:\s*$|[>#$%\]]\s*$")
# What can end the wait after a password: a refusal, another login prompt, or a shell prompt.
RX_AFTER_LOGIN = re.compile(r"(?i)(incorrect|invalid|denied|fail)[^\n]*\n?|(user ?name|login|user)\s*:\s*$|[>#$%\]]\s*$")
RX_PAGER = re.compile(r"(?i)(-+\s*\(?more[^\n]*?-*>?|<-+\s*more\s*-+>|press any key to continue[^\n]*|"
                      r"\(q\)uit[^\n]*|more: <space>[^\n]*)\s*$")
RX_ANY_KEY = re.compile(r"(?i)(press any key|press return|press enter|hit enter)[^\n]*$")


def clean(text, keep_ansi=False):
    text = text.replace("\r\r\n", "\r\n")
    if not keep_ansi:
        text = RX_ANSI.sub("", text)
        text = re.sub(r".\x08", "", text)
    return text


def lines_lf(text):
    """Command output with plain newlines, no stray carriage returns."""
    text = text.replace("\r\n", "\n")
    text = re.sub(r"\r+(?=\n)", "", text)
    return re.sub(r"^[^\n]*\r(?!\n)", lambda m: m.group(0).rsplit("\r", 1)[1], text, flags=re.M)


# ---- transports -------------------------------------------------------------
class Serial:
    def __init__(self, port, baud):
        try:
            import serial
        except ImportError:
            sys.exit("pyserial is missing: pip install pyserial")
        self.s = serial.Serial(port, baud, timeout=0.1)
        self.via = "serial at %d baud" % baud  # not the port name: a by-id name holds the adapter's serial

    def read(self):
        return self.s.read(4096)

    def write(self, data):
        self.s.write(data)

    def close(self):
        self.s.close()


class SSH:
    """SSH to a console-server port. The host key must already be in ~/.ssh/known_hosts, or, with
    --accept-new-host-key, the tester confirms its fingerprint and it is saved there. A key that
    differs from the saved one is always refused."""

    def __init__(self, host, port, user, password, accept_new=False):
        try:
            import paramiko
        except ImportError:
            sys.exit("paramiko is missing: pip install paramiko")
        known = os.path.expanduser("~/.ssh/known_hosts")
        self.c = paramiko.SSHClient()
        if os.path.exists(known):
            self.c.load_host_keys(known)

        class Confirm(paramiko.MissingHostKeyPolicy):
            def missing_host_key(self, client, hostname, key):
                fp = key.fingerprint if hasattr(key, "fingerprint") else key.get_fingerprint().hex()
                if not accept_new:
                    raise SystemExit("%s isn't in %s (%s key %s). Check the fingerprint with the console "
                                     "server's admin, then rerun with --accept-new-host-key."
                                     % (hostname, known, key.get_name(), fp))
                answer = input("New host key for %s: %s %s\nAccept and save it? [y/N] "
                               % (hostname, key.get_name(), fp))
                if answer.strip().lower() not in ("y", "yes"):
                    raise SystemExit("Host key not accepted.")
                client.get_host_keys().add(hostname, key.get_name(), key)
                os.makedirs(os.path.dirname(known), mode=0o700, exist_ok=True)
                client.save_host_keys(known)

        self.c.set_missing_host_key_policy(Confirm())
        try:
            self.c.connect(host, port=port, username=user, password=password, look_for_keys=False,
                           allow_agent=False, timeout=15)
        except paramiko.BadHostKeyException:
            raise SystemExit("The host key for %s:%d differs from the one in %s. Don't continue until the "
                             "console server's admin confirms the key changed." % (host, port, known))
        self.ch = self.c.invoke_shell(term="vt100", width=200, height=1000)
        self.ch.settimeout(0.1)
        self.via = "ssh to a console-server port"

    def read(self):
        try:
            return self.ch.recv(4096)
        except (socket.timeout, OSError):
            return b""

    def write(self, data):
        if not self.ch.closed:
            self.ch.sendall(data)

    def close(self):
        self.c.close()


class TCP:
    """Raw TCP, answering telnet option requests with a refusal (echo and SGA accepted)."""

    def __init__(self, host, port):
        self.s = socket.create_connection((host, port), timeout=15)
        self.s.settimeout(0.1)
        self.via = "tcp"
        self.state, self.cmd = 0, 0

    def read(self):
        try:
            data = self.s.recv(4096)
        except (socket.timeout, OSError):
            return b""
        out, reply = bytearray(), bytearray()
        for b in data:
            if self.state == 0:
                if b == 255:
                    self.state = 1
                else:
                    out.append(b)
            elif self.state == 1:
                if b in (251, 252, 253, 254):
                    self.cmd, self.state = b, 2
                elif b == 250:
                    self.state = 3
                else:
                    self.state = 0
            elif self.state == 2:
                if self.cmd == 251:
                    reply += bytes([255, 253 if b in (1, 3) else 254, b])
                elif self.cmd == 253:
                    reply += bytes([255, 251 if b == 3 else 252, b])
                self.state = 0
            elif self.state == 3 and b == 240:
                self.state = 0
        if reply:
            self.s.sendall(bytes(reply))
        return bytes(out)

    def write(self, data):
        try:
            self.s.sendall(data.replace(b"\xff", b"\xff\xff"))
        except OSError:
            pass  # the far end closed after logout

    def close(self):
        self.s.close()


# ---- the console conversation ---------------------------------------------
class Console:
    def __init__(self, t, raw_log, keep_ansi, pace=0.0):
        self.pace = pace  # seconds to wait before pressing Return when looking for the prompt
        self.t = t
        self.raw = raw_log
        self.keep_ansi = keep_ansi
        self.first_byte = self.last_byte = None

    def send(self, text, shown=None):
        self.raw.write(("\n<<< sent: %s >>>\n" % (shown if shown is not None else text)).encode())
        self.t.write(text.encode() + b"\r")

    def key(self, ch):
        self.raw.write(("\n<<< sent key %r >>>\n" % ch).encode())
        self.t.write(ch.encode())

    def read(self, until=None, idle=1.5, timeout=20, pager=False):
        """Read until a pattern matches the end of the output, the line goes quiet, or time runs out."""
        buf, start, last = "", time.time(), time.time()
        while time.time() - start < timeout:
            data = self.t.read()
            if data:
                now = time.time()
                self.first_byte = self.first_byte or now
                self.last_byte = last = now
                self.raw.write(data)
                buf += data.decode("utf-8", "replace")
                tail = clean(buf[-400:])
                if pager and RX_PAGER.search(tail):
                    buf = buf[:len(buf) - len(buf[-400:])] + RX_PAGER.sub("", clean(buf[-400:]))
                    self.key(" ")
                    continue
                if until is not None and until.search(tail):
                    time.sleep(0.2)
                    rest = self.t.read()
                    if not rest:
                        break
                    self.raw.write(rest)
                    buf += rest.decode("utf-8", "replace")
                continue
            if until is None and buf and time.time() - last >= idle:
                break
        return buf

    def prompt(self):
        """Press Return until the same last line comes back twice: that's the prompt. A Return the console
        dropped (nothing came back) doesn't count either way."""
        seen = None
        for _ in range(8):
            time.sleep(self.pace)
            self.send("")
            out = clean(self.read(idle=1.5, timeout=8))
            if not out.strip():
                continue
            last = lines_lf(out).rsplit("\n", 1)[-1]
            if last.strip() and last == seen:
                return last
            seen = last
        if seen and seen.strip():
            return seen
        raise SystemExit("The console didn't show a prompt. Check the cable, the baud rate and --vendor.")


def strip_echo(out, sent):
    s = lines_lf(clean(out))
    first, _, rest = s.partition("\n")
    if sent and first.strip().endswith(sent.strip()):
        return rest
    return s


def prompt_rx(prompt):
    return re.compile(re.escape(prompt.rstrip()) + r"\s*$")


def guess_hostname(prompt):
    p = re.sub(r"[\s#>$%\]:)]+$", "", prompt.strip())
    p = re.sub(r"\(.*$", "", p).lstrip("[<")
    p = p.split("@")[-1].split(":")[0]
    return p or None


# ---- vendor command files -------------------------------------------------
def load_vendor(name):
    path = name if os.path.sep in name or name.endswith(".txt") else os.path.join(HERE, "commands", name + ".txt")
    if not os.path.exists(path):
        sys.exit("No command file %s. Choose one of: %s" % (path, ", ".join(vendors())))
    v = {"key": os.path.splitext(os.path.basename(path))[0], "name": "", "os": "", "paging": [],
         "enable": "", "shell-escape": "", "command": [], "logout": "exit"}
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, val = line.partition(":")
        key, val = key.strip().lower(), val.strip()
        if not sep or key not in v:
            sys.exit("%s line %d: expected 'name:', 'os:', 'paging:', 'enable:', 'shell-escape:', "
                     "'command:' or 'logout:'" % (path, n))
        if isinstance(v[key], list):
            v[key].append(val)
        else:
            v[key] = val
    return v


def vendors():
    return sorted(f[:-4] for f in os.listdir(os.path.join(HERE, "commands")) if f.endswith(".txt"))


def password(env, what):
    return os.environ.get(env) or getpass.getpass("%s: " % what)


# ---- one capture ------------------------------------------------------------
def capture(c, v, a):
    cap = {"tool": TOOL, "vendor": v["key"], "vendor_name": v["name"], "os": v["os"], "via": c.t.via,
           "captured_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "commands": {}}
    if a.boot:
        print("Recording. Power-cycle or reload the device now (up to %d s; stops after %d s of quiet)."
              % (a.boot_wait, a.boot_idle))
        text = c.read(idle=a.boot_idle, timeout=a.boot_wait)
        if text:
            cap["boot_text"] = clean(text, keep_ansi=True)
            cap["boot_duration"] = max(1, round(c.last_byte - c.first_byte))
            print("Recorded %d lines of boot output over %d s." % (text.count("\n"), cap["boot_duration"]))
        else:
            print("Nothing arrived while booting; carrying on without boot text.")

    print("Listening %d s before pressing Return." % a.listen)
    cap["connect_text"] = clean(c.read(idle=a.listen, timeout=a.listen), keep_ansi=True)

    # Press Return until the console answers with a login, a password or a shell prompt: a slow console (or one
    # still finishing an earlier session's logout) can take seconds to answer the first one.
    out = ""
    for _ in range(3):
        c.send("")
        out += c.read(until=RX_FIRST, timeout=8)
        if RX_ANY_KEY.search(clean(out)):
            continue
        if RX_FIRST.search(clean(out)):
            break
    if RX_PASS_PROMPT.search(clean(out)) and a.user:
        # A password prompt when the device takes a login name: a login someone left half typed. An empty answer
        # ends it, and the console asks for the name again.
        print("The console was waiting for a password from an earlier login; ending that one first.")
        time.sleep(a.login_delay)
        c.send("")
        out = c.read(until=RX_USER_PROMPT, timeout=20)
        if RX_ANY_KEY.search(clean(out)) or not RX_USER_PROMPT.search(clean(out)):
            c.send("")
            out = c.read(until=RX_USER_PROMPT, timeout=10)
    shown = clean(out, keep_ansi=True)
    if RX_USER_PROMPT.search(clean(out)):
        head, _, uprompt = shown.rpartition("\n")
        cap["login_banner"], cap["username_prompt"] = head + "\n" if head else "", uprompt
        user = a.user or input("Device login name: ")
        cap["user"] = user
        time.sleep(a.login_delay)  # some consoles discard what arrives right after their prompt
        c.send(user)
        out = c.read(until=RX_PASS_PROMPT, timeout=15)
        cap["password_prompt"] = clean(out, keep_ansi=True).rsplit("\n", 1)[-1].lstrip("\r")
        if not RX_PASS_PROMPT.search(clean(out)):
            sys.exit("Sent the login name but no password prompt came back.")
        time.sleep(a.login_delay)
        c.send(password("CAPTURE_PASSWORD", "Device password"), shown="(password)")
        # Wait for an answer, not for quiet: some devices take several seconds to check a password.
        out = c.read(until=RX_AFTER_LOGIN, timeout=30)
        out += c.read(idle=1.5, timeout=5)
        if RX_USER_PROMPT.search(clean(out)) or RX_REFUSED.search(clean(out)):
            sys.exit("The device refused the login. Check the name and password.")
        body = clean(out, keep_ansi=True)
        head = body.rsplit("\n", 1)[0] if "\n" in body else ""
        cap["login_success_text"] = head[:-1] if head.endswith("\r") else head
    elif RX_PASS_PROMPT.search(clean(out)):
        cap["login_banner"], _, cap["password_prompt"] = shown.rpartition("\n")
        time.sleep(a.login_delay)
        c.send(password("CAPTURE_PASSWORD", "Line password"), shown="(password)")
        out = c.read(until=RX_AFTER_LOGIN, timeout=20)
        if RX_PASS_PROMPT.search(clean(out)) or RX_REFUSED.search(clean(out)):
            sys.exit("The device refused the line password.")

    prompt = c.prompt()
    if RX_USER_PROMPT.search(prompt) or RX_PASS_PROMPT.search(prompt):
        sys.exit("The console is still asking for a login (%r), so no command was sent. Check the name and "
                 "password, or rerun with --login-delay 3." % prompt.strip())
    if v["shell-escape"] and prompt.rstrip().endswith(("%", "$")):
        c.send(v["shell-escape"])
        c.read(idle=2, timeout=15)
        prompt = c.prompt()
    cap["prompt"] = prompt
    if v["enable"] and prompt.rstrip().endswith(">"):
        c.send(v["enable"])
        out = c.read(idle=2, timeout=10)
        if RX_PASS_PROMPT.search(clean(out)):
            c.send(password("CAPTURE_ENABLE_PASSWORD", "Enable password"), shown="(password)")
            c.read(idle=2, timeout=10)
        p2 = c.prompt()
        if p2 != prompt:
            cap["enable_prompt"] = p2
            cap["commands"][v["enable"]] = ""
            prompt = p2
    print("Prompt: %r" % prompt)

    rx = prompt_rx(prompt)
    for cmd in v["paging"] + v["command"]:
        print("  " + cmd)
        # Some consoles discard what arrives just after they print their prompt, and now and then drop a whole
        # line (no echo at all). Wait a moment before typing; every command here is read-only, so one that
        # brings back nothing within a few seconds is sent again, up to RESENDS times.
        time.sleep(a.login_delay)
        c.send(cmd)
        out = c.read(until=rx, timeout=ECHO_WAIT, pager=True)
        tries = 0
        while not out and tries < RESENDS:
            tries += 1
            print("    (no echo in %d s; sent again)" % ECHO_WAIT)
            cap.setdefault("resent", []).append(cmd)
            c.send(cmd)
            out = c.read(until=rx, timeout=ECHO_WAIT, pager=True)
        if not out or not rx.search(clean(out).rsplit("\n", 1)[-1]):
            out += c.read(until=rx, timeout=a.timeout, pager=True)
        text = strip_echo(out, cmd)
        if rx.search(text.rsplit("\n", 1)[-1]):
            text = text.rsplit("\n", 1)[0] + "\n" if "\n" in text else ""
        else:
            print("    (no prompt after %d s; kept what arrived)" % a.timeout)
        cap["commands"][cmd] = text

    c.send(UNKNOWN_CMD)
    text = strip_echo(c.read(until=rx, timeout=10), UNKNOWN_CMD)
    text = text.rsplit("\n", 1)[0] + "\n" if "\n" in text else text
    cap["unknown_command_text"] = text.replace(UNKNOWN_CMD, "{command}").replace("\n", "\r\n")

    c.send(v["logout"])
    out = clean(c.read(idle=3, timeout=10), keep_ansi=True)
    first, _, rest = out.partition("\n")
    cap["session_end_text"] = rest if v["logout"] in first else out
    cap["logout_command"] = v["logout"]
    if "username_prompt" not in cap and "password_prompt" not in cap:
        # The console was already signed in: press Return once more to record its login dialog.
        c.send("")
        out = c.read(idle=3, timeout=15)
        shown = clean(out, keep_ansi=True)
        if RX_USER_PROMPT.search(clean(out)):
            head, _, cap["username_prompt"] = shown.rpartition("\n")
            cap["login_banner"] = head + "\n" if head else ""
            cap["password_prompt"] = "Password: "
        elif RX_PASS_PROMPT.search(clean(out)):
            head, _, cap["password_prompt"] = shown.rpartition("\n")
            cap["login_banner"] = head + "\n" if head else ""
    return cap


# ---- profile ----------------------------------------------------------------
def build_profile(cap, a):
    host = a.hostname or guess_hostname(cap.get("enable_prompt") or cap["prompt"])
    s = Scrubber(host, user=cap.get("user"), serial=a.serial_number,
                 extra=[tuple(x.split("=", 1)) for x in a.scrub])
    outputs = list(cap["commands"].values())
    s.learn(outputs + [cap.get("login_success_text", ""), cap.get("boot_text", "")])
    p = {"engine": "verbatim",
         "description": a.description or "%s%s. Recorded on the console." % (
             cap["vendor_name"] or cap["vendor"], " " + a.model if a.model else ""),
         "hostname": a.sim_hostname, "serial": "SIMSN0000"}
    if a.model:
        p["pid"] = a.model
    if cap["os"]:
        p["os_type"] = cap["os"]
    if a.os_version:
        p["version"] = a.os_version
    p["prompt"] = s.text(cap["prompt"], "prompt")
    if "enable_prompt" in cap:
        p["enable_prompt"] = s.text(cap["enable_prompt"], "prompt")
    for key in ("login_banner", "username_prompt", "password_prompt", "login_success_text",
                "unknown_command_text", "session_end_text", "boot_text"):
        if cap.get(key):
            p[key] = s.text(cap[key], key)
    if cap.get("boot_text"):
        p["boot_duration"] = cap["boot_duration"]
        p["boot_then_login"] = "username_prompt" in cap or "password_prompt" in cap
    p["logout_commands"] = sorted({cap.get("logout_command", "exit"), "exit", "logout", "quit"})
    p["commands"] = {cmd: s.text(out, cmd) for cmd, out in cap["commands"].items()}
    p["provenance"] = {"source": "console capture from lab hardware", "captured_utc": cap["captured_utc"],
                       "via": cap["via"], "tool": cap["tool"], "command_file": cap["vendor"],
                       "scrubbed": "hostname, serial numbers, MAC and IP addresses, user names, "
                                   "domain names, secrets, SNMP location and contact"}
    texts = [json.dumps({k: v for k, v in p.items() if k != "provenance"})]
    review = s.review([t.replace("\\r\\n", " ").replace("\\n", " ") for t in texts])
    warn = []
    if "{hostname}" not in p["prompt"]:
        warn.append("The prompt %r has no {hostname}: pass --hostname with the name the prompt shows."
                    % p["prompt"])
    if host and not re.search(r"[\d-]", host):
        warn.append("The hostname %r is an ordinary word, so only exact-case matches were replaced." % host)
    report = s.report(review)
    if warn:
        report = report.replace("## Replaced", "## Warnings\n\n" + "\n".join("- " + w for w in warn)
                                + "\n\n## Replaced", 1)
    return p, report, warn


def write_outputs(out, cap, a):
    profile, report, warn = build_profile(cap, a)
    with open(os.path.join(out, "profile.json"), "w", encoding="utf-8") as f:
        json.dump(profile, f, indent=2, ensure_ascii=False)
        f.write("\n")
    with open(private(os.path.join(out, "LOCAL-scrub-report.md")), "w", encoding="utf-8") as f:
        f.write(report)
    print("\nWrote %s/profile.json (%d commands)." % (out, len(profile["commands"])))
    print("Check %s/LOCAL-scrub-report.md, then send only profile.json." % out)
    for w in warn:
        print("Warning: " + w)
    check(os.path.join(out, "profile.json"))


def check(path):
    """Run the simulator's --check-profile on the new profile, when console_sim.py is two folders up."""
    sim = os.path.join(HERE, "..", "..", "console_sim.py")
    if not os.path.isfile(sim):
        return
    import subprocess
    r = subprocess.run([sys.executable, sim, "--check-profile", path], capture_output=True, text=True)
    print((r.stdout or r.stderr).rstrip())


def private(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.close(fd)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vendor", help="command file: one of %s, or a path" % ", ".join(vendors()))
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--serial", metavar="PORT", help="local serial port, e.g. /dev/ttyUSB0 or COM3")
    how.add_argument("--ssh", metavar="HOST:PORT", help="console-server port, e.g. 192.0.2.10:3004")
    how.add_argument("--tcp", metavar="HOST:PORT", help="raw TCP console")
    how.add_argument("--rescrub", metavar="DIR", help="rebuild profile.json from DIR/LOCAL-capture.json")
    ap.add_argument("--out", help="folder for the results (created)")
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--ssh-user", help="console-server login name")
    ap.add_argument("--accept-new-host-key", action="store_true",
                    help="show an unknown console-server host key, ask before trusting it, and save it")
    ap.add_argument("--user", help="device login name, if the console asks for one")
    ap.add_argument("--boot", action="store_true", help="record from power-on first")
    ap.add_argument("--boot-wait", type=int, default=600, help="seconds to wait for boot output")
    ap.add_argument("--boot-idle", type=int, default=45, help="seconds of quiet that end the boot")
    ap.add_argument("--listen", type=int, default=3, help="seconds to listen before pressing Return")
    ap.add_argument("--timeout", type=int, default=60, help="seconds to wait for one command")
    ap.add_argument("--login-delay", type=float, default=1.0,
                    help="seconds to wait at a prompt before typing (some consoles drop input that arrives too soon)")
    ap.add_argument("--keep-ansi", action="store_true", help="keep terminal escape codes in command output")
    ap.add_argument("--hostname", help="the device's real hostname, if the prompt doesn't show it")
    ap.add_argument("--serial-number", help="the device's real chassis serial number")
    ap.add_argument("--scrub", action="append", default=[], metavar="REAL=FAKE",
                    help="replace REAL with FAKE everywhere (repeatable)")
    ap.add_argument("--model", help="model or PID, e.g. EX2300-24T")
    ap.add_argument("--os-version", help="software version, e.g. 21.4R3-S5")
    ap.add_argument("--description", help="one line for the profile list")
    ap.add_argument("--sim-hostname", default="LAB-DEVICE", help="hostname the simulator shows by default")
    a = ap.parse_args(argv)
    for x in a.scrub:
        if "=" not in x:
            ap.error("--scrub takes REAL=FAKE")

    if a.rescrub:
        with open(os.path.join(a.rescrub, "LOCAL-capture.json"), encoding="utf-8") as f:
            cap = json.load(f)
        write_outputs(a.rescrub, cap, a)
        return
    if not a.vendor or not a.out or not (a.serial or a.ssh or a.tcp):
        ap.error("give --vendor, --out and one of --serial, --ssh or --tcp")
    v = load_vendor(a.vendor)
    os.makedirs(a.out, exist_ok=True)
    if a.serial:
        t = Serial(a.serial, a.baud)
    else:
        host, _, port = (a.ssh or a.tcp).rpartition(":")
        if not host or not port.isdigit():
            ap.error("use HOST:PORT")
        if a.ssh:
            t = SSH(host, int(port), a.ssh_user or input("Console-server login name: "),
                    password("CAPTURE_SSH_PASSWORD", "Console-server password"), a.accept_new_host_key)
        else:
            t = TCP(host, int(port))
    with open(private(os.path.join(a.out, "LOCAL-raw-transcript.log")), "wb") as raw:
        try:
            cap = capture(Console(t, raw, a.keep_ansi, pace=a.login_delay), v, a)
        finally:
            t.close()
    if not a.keep_ansi:
        cap["commands"] = {k: clean(x) for k, x in cap["commands"].items()}
    with open(private(os.path.join(a.out, "LOCAL-capture.json")), "w", encoding="utf-8") as f:
        json.dump(cap, f, indent=2, ensure_ascii=False)
    write_outputs(a.out, cap, a)


if __name__ == "__main__":
    main()
