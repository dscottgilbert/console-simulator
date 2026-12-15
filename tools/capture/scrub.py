"""Scrub a console capture so it can leave the lab.

Replaces, consistently across the whole capture:
  hostname        -> {hostname}           (the simulator fills it in)
  chassis serial  -> {serial}             (other serial numbers -> SIMSN0001, ...)
  MAC addresses   -> 02:00:00:xx:xx:xx    (locally administered, same format and case)
  IPv4 addresses  -> 192.0.2.x, 198.51.100.x, 203.0.113.x, then 198.18.x.x
  IPv6 addresses  -> 2001:db8::x, link-local fe80::200:ff:fe00:x
  user names      -> admin, user1, user2, ...
  domain names    -> example.net
  secrets         -> <removed>            (passwords, hashes, keys, communities, certificates)
  SNMP location and contact -> <removed>

Every replacement is listed in the report. Secrets are counted and located, never shown.
Words the reviewer still has to check (possible serials, domain names) are listed too.
"""
import ipaddress
import re

DOC_V4 = ["192.0.2", "198.51.100", "203.0.113"]

SECRET_WORDS = {"password", "passwd", "secret", "passphrase", "community", "key", "key-string",
                "pre-shared-key", "psk", "wpa-psk", "encrypted-password", "authentication-key", "auth-key",
                "private-key", "token", "md5-key", "message-digest-key", "sha-key", "priv-key", "auth-password",
                "priv-password", "plaintext-password", "shared-secret", "shared-key", "auth", "priv",
                "encryption-key"}
SECRET_SUFFIXES = ("-key", "-password", "-secret", "-psk", "-passphrase", "-community", "-token")
# Tokens that can sit between a keyword and its value. Numbers count only when short (encryption types
# 0, 5, 7, 8, 9 and key IDs), after aes or des (key size), or before an algorithm; any longer number is
# taken as the value. Words like level and type count only when a short number follows them.
RX_ALGO = re.compile(r"(?i)md5|sha\d*|hmac-\S+|aes\d*|des\d*|3des")
RX_ENCODING = re.compile(r"(?i)ascii|hex|cipher|encrypted|ascii-text|plaintext|unencrypted")
RX_TAKES_NUMBER = re.compile(r"(?i)level|type|mode|index|algorithm|encryption-type")
# Words that, right after a keyword, show there is no secret on the line ("Press any key to continue",
# "Password encryption: disabled"). Anything else after a keyword is removed.
SAFE_AFTER_SECRET = {"none", "disabled", "enabled", "required", "prompt", "to", "is", "not", "set", "configured",
                     "generate", "rsa", "ec", "pair", "exchange", "chain", "on", "off", "yes", "no", "[none]",
                     "<none>", "n/a", "-", "not-set", "for", "of", "the", "with", "and", "or", "in", "at"}
RX_TOKEN = re.compile(r'"[^"]*"|\S+')
RX_HASH = re.compile(r"\$\d[a-z]?\$[^\s\"';]+")
RX_PUBKEY = re.compile(r"\b(ssh-(?:rsa|dss|ed25519)|ecdsa-sha2-\S+)\s+[A-Za-z0-9+/=]{40,}")
RX_PEM = re.compile(r"-----BEGIN [A-Z ]+-----.*?-----END [A-Z ]+-----", re.S)
RX_HEX_BLOCK = re.compile(r"^(?:\s*[0-9A-Fa-f]{8}){4,}\s*$")
RX_SNMP_INFO = re.compile(r"(?i)^(\s*(?:set\s+)?(?:snmp-server\s+|snmp\s+|system\s+)?(?:location|contact|"
                          r"sys-?location|sys-?contact)\b)(\s*[:=]\s*|\s+)(\"[^\"]*\"|.+)$")
RX_USERNAME_CFG = re.compile(r"(?im)^\s*(?:username\s+|local-user\s+|user\s+(?=\S+\s*\{))\"?([A-Za-z0-9_.@-]+)")
RX_DOMAIN_CFG = re.compile(r"(?i)\b(?:ip\s+domain[- ]name|ip\s+domain\s+name|domain-name|domain\s+name|"
                           r"dns\s+domain|search\s+domain)\s*[:=]?\s+\"?([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
RX_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
RX_CHASSIS_SERIAL = re.compile(r"(?i)(system serial number|chassis serial(?: number)?|processor board id|^S/N)"
                               r"(\s*[:=]\s*|\s+)\"?([A-Z0-9][A-Z0-9-]{5,23})\b")
# A Lantronix device ID (the Lantronix OUI 00204A, then 26 letters and digits), bare or after a label. SLC, EMG and
# Lantronix switch consoles show it, for example in Percepxion status and configuration.
RX_DEVICE_ID = re.compile(r"\b00204A[A-Z0-9]{26}\b")
# A neighbor's name: LLDP "System Name : x" or "SysName: x", CDP "Device ID: x". The device's own name in the same
# form has become {hostname} by the time this runs, and a Lantronix device ID is handled above.
RX_NEIGHBOR = re.compile(r"(?i)^(\s*(?:system\s*name|sysname|device\s*id)\s*:\s*)(\S.*?)(\s*)$")
RX_SERIAL_LABEL = re.compile(r"(?i)(serial[\s_-]*(?:number|num|no\.?|#)?|\bS/?N|processor board id)(\s*[:=]\s*|\s{2,}|\s+is\s+)\"?([A-Z0-9][A-Z0-9-]{5,23})\b")
RX_MAC = re.compile(r"(?i)\b(?:[0-9a-f]{2}([:-])(?:[0-9a-f]{2}\1){4}[0-9a-f]{2}|"
                    r"[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}|[0-9a-f]{6}-[0-9a-f]{6})\b")
RX_V4 = re.compile(r"(?<![\w.])((?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3})(?![\w.]*\d)")
RX_V6 = re.compile(r"(?i)(?<![\w:.])([0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7})(?:/\d{1,3})?(?![\w:])")
RX_VERSIONISH = re.compile(r"(?i)\b(version|ver|release|firmware|software|boot|rev|build|v)\W{0,3}$")
RX_REVIEW_SERIAL = re.compile(r"\b(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{9,16}\b")
RX_REVIEW_FQDN = re.compile(r"(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|local|lan|corp|internal|"
                            r"io|home|intra|priv|us|uk|de|edu|gov)\b")
SAFE_DOMAINS = ("example.net", "example.com", "example.org", "cisco.com", "juniper.net", "arista.com",
                "hpe.com", "arubanetworks.com", "tp-link.com", "fortinet.com", "lantronix.com",
                "transition.com")


def fit_sub(rx, fn, line, flags=0):
    """re.sub that keeps table columns lined up: a longer or shorter replacement
    takes or gives back spaces that follow it."""
    if isinstance(rx, str):
        rx = re.compile(rx, flags)
    out, pos = [], 0
    for m in rx.finditer(line):
        if m.start() < pos:
            continue
        old, new = m.group(0), fn(m)
        out.append(line[pos:m.start()])
        out.append(new)
        pos = m.end()
        d = len(new) - len(old)
        if "{" in new or d == 0:
            continue
        gap = len(line[pos:]) - len(line[pos:].lstrip(" "))
        if d > 0 and gap > d:
            pos += d
        elif d < 0 and gap >= 2:
            out.append(" " * -d)
    out.append(line[pos:])
    return "".join(out)


def is_mask(ip):
    n = int(ip)
    inv = (~n) & 0xFFFFFFFF
    return n != 0 and (inv & (inv + 1)) == 0 or ip.exploded.startswith("255.")


def kept_v4(text, start, old):
    """True for an IPv4-looking word the scrubber leaves alone: a version number, a mask or wildcard, loopback,
    multicast, a documentation address or 198.18.0.0/15 (where it puts addresses past the third documentation net)."""
    if RX_VERSIONISH.search(text[max(0, start - 12):start]):
        return True
    ip = ipaddress.IPv4Address(old)
    return (ip.packed[0] == 0 or old == "255.255.255.255" or is_mask(ip) or ip.is_loopback or ip.is_multicast
            or any(old.startswith(p + ".") for p in DOC_V4) or ip in ipaddress.ip_network("198.18.0.0/15"))


def kept_v6(ip, made=False):
    """True for an IPv6 address the scrubber leaves alone; made=True also accepts the link-local form it writes."""
    return (ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip in ipaddress.ip_network("2001:db8::/32")
            or (made and ip in ipaddress.ip_network("fe80::200:ff:fe00:0/112")))


def real_addresses(text):
    """The addresses in text the scrubber would replace: what a finished profile can't hold."""
    out = [m.group(1) for m in RX_V4.finditer(text) if not kept_v4(text, m.start(), m.group(1))]
    for m in RX_V6.finditer(text):
        try:
            ip = ipaddress.IPv6Address(m.group(1))
        except ValueError:
            continue
        if not kept_v6(ip, made=True):
            out.append(m.group(1))
    return out


class Scrubber:
    def __init__(self, hostname, user=None, serial=None, extra=None):
        self.hostname = hostname
        self.user = user
        self.serial = serial
        self.extra = list(extra or [])       # [(old, new), ...] from --scrub
        self.maps = {k: {} for k in ("hostname", "serial", "mac", "ipv4", "ipv6", "user",
                                     "domain", "email", "extra", "device id", "neighbor")}
        self.counts = {}
        self.secrets = []                    # (where, kind)
        self.v4_nets = {}
        self.where = ""

    # ---- bookkeeping -----------------------------------------------------
    def _note(self, kind, old, new):
        self.maps[kind].setdefault(old, new)
        self.counts[(kind, old)] = self.counts.get((kind, old), 0) + 1
        return self.maps[kind][old]

    def _secret(self, kind):
        self.secrets.append((self.where, kind))
        return "<removed>"

    # ---- learning pass: find names worth replacing everywhere --------------
    def learn(self, texts):
        for text in texts:
            for m in RX_USERNAME_CFG.finditer(text):
                self._map_user(m.group(1))
            for m in RX_DOMAIN_CFG.finditer(text):
                self.maps["domain"].setdefault(m.group(1).lower(), "example.net")
        if not self.serial:
            for rx in (RX_CHASSIS_SERIAL, RX_SERIAL_LABEL):
                for text in texts:
                    m = next((m for m in rx.finditer(text or "") if any(c.isdigit() for c in m.group(3))), None)
                    if m:
                        self.serial = m.group(3)
                        break
                if self.serial:
                    break
        if self.user:
            self._map_user(self.user)

    def _map_user(self, name):
        if name.lower() in ("admin", "root", "sysadmin") or name in self.maps["user"]:
            return
        self.maps["user"][name] = "user%d" % (len(self.maps["user"]) + 1)

    # ---- the replacements ------------------------------------------------
    def text(self, text, where=""):
        """Scrub one piece of console text."""
        if not text:
            return text
        self.where = where
        text = RX_PEM.sub(lambda m: self._secret("certificate or key block"), text)
        lines = []
        for line in text.split("\n"):
            lines.append(self._line(line))
        return "\n".join(lines)

    def _line(self, line):
        if RX_HEX_BLOCK.match(line):
            self._secret("certificate hex")
            return ""
        for old, new in self.extra:
            if old in line:
                self._note("extra", old, new)
                line = line.replace(old, new)
        line = RX_PUBKEY.sub(lambda m: m.group(1) + " " + self._secret("public key"), line)
        line = RX_HASH.sub(lambda m: self._secret("password hash"), line)
        line = self._secrets(line)
        line = RX_SNMP_INFO.sub(lambda m: m.group(1) + m.group(2) + self._secret("location or contact"), line)
        line = fit_sub(RX_EMAIL, lambda m: m.group(0) if m.group(1).lower().endswith(SAFE_DOMAINS)
                       else self._note("email", m.group(0), "user@example.net"), line)
        for dom, new in self.maps["domain"].items():
            line = fit_sub(r"\b" + re.escape(dom) + r"\b", lambda m: self._note("domain", dom, new), line, re.I)
        line = RX_SERIAL_LABEL.sub(self._serial_label, line)
        if self.serial:
            line = fit_sub(r"\b" + re.escape(self.serial) + r"\b",
                           lambda m: self._note("serial", self.serial, "{serial}"), line)
        for old, new in self.maps["serial"].items():
            if old != self.serial and old in line:
                line = fit_sub(r"\b" + re.escape(old) + r"\b", lambda m: self._note("serial", old, new), line)
        if self.hostname:
            flags = re.I if re.search(r"[\d-]", self.hostname) else 0
            line = fit_sub(r"(?<![\w-])" + re.escape(self.hostname) + r"(?![\w-])",
                           lambda m: self._note("hostname", self.hostname, "{hostname}"), line, flags)
        for old, new in self.maps["user"].items():
            line = fit_sub(r"(?<![\w.@-])" + re.escape(old) + r"(?![\w.@-])",
                           lambda m: self._note("user", old, new), line)
        line = fit_sub(RX_DEVICE_ID, self._device_id, line)
        line = RX_NEIGHBOR.sub(self._neighbor, line)
        line = fit_sub(RX_MAC, self._mac, line)
        line = fit_sub(RX_V6, self._v6, line)
        line = fit_sub(RX_V4, self._v4, line)
        return line

    def _device_id(self, m):
        old = m.group(0)
        new = self.maps["device id"].get(old) or "00204ASIMDEVICE%017d" % (len(self.maps["device id"]) + 1)
        return self._note("device id", old, new)

    def _neighbor(self, m):
        name = m.group(2)
        if "{hostname}" in name or name.startswith("00204ASIMDEVICE") or name.lower() in ("", "none", "n/a", "-"):
            return m.group(0)
        new = self.maps["neighbor"].get(name) or "neighbor-%d" % (len(self.maps["neighbor"]) + 1)
        return m.group(1) + self._note("neighbor", name, new) + m.group(3)

    @staticmethod
    def _is_keyword(tok):
        t = tok.lower().rstrip(":=")
        return t in SECRET_WORDS or (t.endswith(SECRET_SUFFIXES) and t not in SAFE_AFTER_SECRET)

    def _tokens(self, line):
        """Words with their positions. A keyword glued to its value ("password:x", "key=x") is split,
        and a lone ":" or "=" is marked as a separator."""
        out = []
        for m in RX_TOKEN.finditer(line):
            t = m.group(0)
            k = re.match(r"([^:=\s\"]+)([:=]+)(.+)", t)
            if k and self._is_keyword(k.group(1)):
                out.append((m.start(), m.start() + len(k.group(1)) + len(k.group(2)), k.group(1) + k.group(2)))
                out.append((m.start() + len(k.group(1)) + len(k.group(2)), m.end(), k.group(3)))
            else:
                out.append((m.start(), m.end(), t))
        return out

    @staticmethod
    def _quiet(t):
        """True when a word shows there is no secret here: a label, a safe word or an earlier removal."""
        return "<removed>" in t or (t.endswith(":") and len(t) > 1) or t.strip('"').lower() in SAFE_AFTER_SECRET

    def _qualifier(self, toks, j):
        """Is toks[j] a qualifier (not the value), given its neighbours?"""
        t = toks[j][2].strip('"')
        nxt = toks[j + 1][2] if j + 1 < len(toks) else None
        prev = toks[j - 1][2] if j > 0 else ""
        if nxt is None or nxt.endswith(":"):
            return False
        if t.isdigit():
            return len(t) <= 2 or bool(re.fullmatch(r"(?i)aes\d*|des\d*", prev)) or \
                (len(t) <= 3 and bool(RX_ALGO.fullmatch(nxt)))
        if RX_ALGO.fullmatch(t) or RX_ENCODING.fullmatch(t):
            return True
        if RX_TAKES_NUMBER.fullmatch(t):
            return nxt.isdigit() and len(nxt) <= 3
        return False

    def _ambiguous(self, toks, j):
        """A word like level or type followed by something other than a short number."""
        t = toks[j][2].strip('"')
        nxt = toks[j + 1][2] if j + 1 < len(toks) else None
        return bool(RX_TAKES_NUMBER.fullmatch(t)) and nxt is not None and not self._quiet(nxt)

    def _secrets(self, line):
        """Walk the line's words. After a secret keyword, skip separators and qualifiers; the first other
        word is the secret unless it shows there is none. A keyword with nothing usable after it is taken
        as the value of the keyword before it. When in doubt, remove."""
        toks = self._tokens(line)
        cut = []  # (start, end, keyword)
        i = 0
        while i < len(toks):
            tok = toks[i][2]
            if not self._is_keyword(tok):
                i += 1
                continue
            kw, j, nxt = tok.lower().rstrip(":="), i + 1, None
            while j < len(toks):
                t = toks[j][2]
                if t in (":", "=", ":=", "::"):
                    j += 1
                    continue
                if self._is_keyword(t):
                    # Before this keyword has a value, a keyword-like word may be the value itself:
                    # cut it, then walk again from it in case it has its own value.
                    cut.append((toks[j][0], toks[j][1], kw))
                    nxt = j
                    break
                if self._quiet(t):
                    break
                if self._qualifier(toks, j):
                    j += 1
                    continue
                if self._ambiguous(toks, j):
                    cut.append((toks[j][0], toks[j][1], kw))  # may be the value or a qualifier: cut it
                    j += 1                                    # and keep looking for the value
                    continue
                cut.append((toks[j][0], toks[j][1], kw))
                nxt = j + 1
                break
            i = nxt if nxt is not None and nxt > i else max(j, i + 1)
        for start, end, kw in reversed(cut):
            q = '"' if line[start] == '"' else ""
            line = line[:start] + q + self._secret(kw) + q + line[end:]
        return line

    def _serial_label(self, m):
        val = m.group(3)
        if not any(c.isdigit() for c in val):
            return m.group(0)
        if val == self.serial:
            new = "{serial}"
        else:
            new = self.maps["serial"].get(val) or "SIMSN%04d" % (
                len([v for v in self.maps["serial"] if v != self.serial]) + 1)
        return m.group(1) + m.group(2) + self._note("serial", val, new)

    def _mac(self, m):
        old = m.group(0)
        hexd = re.sub(r"[^0-9a-fA-F]", "", old)
        if hexd.lower() in ("000000000000", "ffffffffffff") or hexd.lower().startswith("0200005e"):
            return old
        if old.lower() in self.maps["mac"]:
            return self._note("mac", old.lower(), self.maps["mac"][old.lower()])
        n = len(self.maps["mac"]) + 1
        new = "020000%06x" % n
        if "." in old:
            out = ".".join(new[i:i + 4] for i in range(0, 12, 4))
        elif re.fullmatch(r"(?i)[0-9a-f]{6}-[0-9a-f]{6}", old):
            out = new[:6] + "-" + new[6:]
        else:
            sep = ":" if ":" in old else "-"
            out = sep.join(new[i:i + 2] for i in range(0, 12, 2))
        if old.upper() == old and any(c.isalpha() for c in old):
            out = out.upper()
        return self._note("mac", old.lower(), out)

    def _v4(self, m):
        old = m.group(1)
        if kept_v4(m.string, m.start(), old):
            return old
        if old in self.maps["ipv4"]:
            return self._note("ipv4", old, self.maps["ipv4"][old])
        net = old.rsplit(".", 1)[0]
        if net not in self.v4_nets:
            i = len(self.v4_nets)
            self.v4_nets[net] = DOC_V4[i] if i < len(DOC_V4) else "198.%d.%d" % (18 + (i - 3) // 256, (i - 3) % 256)
        return self._note("ipv4", old, self.v4_nets[net] + "." + old.rsplit(".", 1)[1])

    def _v6(self, m):
        full = m.group(0)
        old = m.group(1)
        try:
            ip = ipaddress.IPv6Address(old)
        except ValueError:
            return full
        if kept_v6(ip):
            return full
        key = ip.compressed
        if key not in self.maps["ipv6"]:
            n = len(self.maps["ipv6"]) + 1
            self.maps["ipv6"][key] = ("fe80::200:ff:fe00:%x" % n) if ip.is_link_local else ("2001:db8::%x" % n)
        new = self._note("ipv6", key, self.maps["ipv6"][key])
        return full.replace(old, new.upper() if old.upper() == old and any(c.isalpha() for c in old) else new)

    # ---- review ----------------------------------------------------------
    def review(self, texts):
        """Words left in the scrubbed text that a person should look at."""
        seen = {}
        for text in texts:
            for rx, kind in ((RX_REVIEW_SERIAL, "possible serial"), (RX_REVIEW_FQDN, "domain name")):
                for m in rx.finditer(text or ""):
                    w = m.group(0)
                    if kind == "domain name" and (w.lower().endswith(SAFE_DOMAINS) or "{" in w):
                        continue
                    if kind == "possible serial" and (w.startswith("SIMSN") or re.fullmatch(r"\d+[KMGB]", w)):
                        continue
                    seen[(kind, w)] = seen.get((kind, w), 0) + 1
        return sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))

    def report(self, review):
        out = ["# Scrub report", "",
               "Keep this file in the lab: it lists the real values. Check that every value in",
               "the profile is fake, then send only `profile.json`.", "",
               "## Replaced", "", "| Kind | Real value | Replaced with | Times |", "|---|---|---|---|"]
        for (kind, old), n in sorted(self.counts.items()):
            out.append("| %s | `%s` | `%s` | %d |" % (kind, old, self.maps[kind][old], n))
        if not self.counts:
            out.append("| (nothing) | | | |")
        out += ["", "## Secrets removed", ""]
        if self.secrets:
            tally = {}
            for where, kind in self.secrets:
                tally.setdefault((where, kind), 0)
                tally[(where, kind)] += 1
            out += ["| Where | Kind | Times |", "|---|---|---|"]
            out += ["| %s | %s | %d |" % (w or "-", k, n) for (w, k), n in sorted(tally.items())]
        else:
            out.append("None found.")
        out += ["", "## Check these by hand", "",
                "The scrubber left these words alone. If one is a real serial number, name or",
                "domain, rerun with `--scrub REAL=FAKE` (see README.md beside capture.py).", ""]
        if review:
            out += ["| Kind | Word | Times |", "|---|---|---|"]
            out += ["| %s | `%s` | %d |" % (k, w, n) for (k, w), n in review[:60]]
            if len(review) > 60:
                out.append("| ... | %d more | |" % (len(review) - 60))
        else:
            out.append("Nothing left to check.")
        return "\n".join(out) + "\n"
