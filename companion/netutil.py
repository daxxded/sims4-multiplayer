"""Connection helpers: invite codes, automatic port forwarding (UPnP), probing.

UPnP asks the home router to forward the lobby port, so most hosts never
touch their router settings. It only talks to devices on the local network
and only uses the router's own replies (no outside service).
"""

import base64
import ipaddress
import os
import re
import socket
import struct
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import s4mp_protocol as P

# ---------------------------------------------------------------------------
# Invite codes: IPv4 + port + checksum -> S4MP-XXXX-XXXX-XXXX
# ---------------------------------------------------------------------------

_CODE_RE = re.compile(r"^\s*S4MP[-\s]*([A-Z2-7]{4})[-\s]*([A-Z2-7]{4})[-\s]*([A-Z2-7]{4})\s*$", re.IGNORECASE)


def _checksum(data):
    c = 0x5A
    for b in data:
        c = ((c * 31) + b) & 0xFF
    return c


def make_invite_code(ip, port):
    raw = socket.inet_aton(ip) + struct.pack(">H", int(port))
    raw += bytes([_checksum(raw)])
    text = base64.b32encode(raw).decode("ascii").rstrip("=")  # 7 bytes -> 12 chars
    return "S4MP-%s-%s-%s" % (text[0:4], text[4:8], text[8:12])


def parse_invite_code(code):
    """Return (ip, port) or None if this is not a valid code."""
    m = _CODE_RE.match(code or "")
    if not m:
        return None
    text = "".join(m.groups()).upper() + "===="
    try:
        raw = base64.b32decode(text)
    except (ValueError, TypeError):
        return None
    if len(raw) != 7 or _checksum(raw[:6]) != raw[6]:
        return None
    # The last letter also carries unused bits: re-encode so any typo there is caught too.
    if base64.b32encode(raw).decode("ascii").rstrip("=") != "".join(m.groups()).upper():
        return None
    return socket.inet_ntoa(raw[:4]), struct.unpack(">H", raw[4:6])[0]


def looks_like_code(text):
    return bool(re.match(r"^\s*S4MP", text or "", re.IGNORECASE))


def is_private_ip(ip):
    try:
        a = ipaddress.ip_address(ip)
        return a.is_private or a.is_loopback or a.is_link_local
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Probe a lobby before joining
# ---------------------------------------------------------------------------

def probe_lobby(host, port, timeout=5.0):
    """Connect, read the host's challenge (lobby preview), disconnect.

    Returns (preview dict, None) or (None, friendly error).
    """
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except socket.gaierror:
        return None, "That address does not exist. Check the spelling."
    except socket.timeout:
        return None, ("No answer from %s:%d. The host may not have the port open "
                      "(router or firewall), or the address is wrong." % (host, port))
    except ConnectionRefusedError:
        return None, "%s answered, but nothing is listening on port %d. Is the lobby created?" % (host, port)
    except OSError as e:
        return None, "Could not connect: %s" % e
    try:
        sock.settimeout(timeout)
        buf = P.LineBuffer(limit=64 * 1024)
        while True:
            data = sock.recv(4096)
            if not data:
                return None, "The host closed the connection."
            msgs = buf.feed(data)
            if msgs:
                m = msgs[0]
                if m.get("t") != P.CHALLENGE:
                    return None, "Something answered, but it is not a Sims 4 Multiplayer lobby."
                return m.get("lobby") or {}, None
    except (OSError, P.ProtocolError):
        return None, "Something answered, but it is not a Sims 4 Multiplayer lobby."
    finally:
        try:
            sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# UPnP IGD port mapping
# ---------------------------------------------------------------------------

SSDP_ADDR = ("239.255.255.250", 1900)
SEARCH_TARGETS = ("urn:schemas-upnp-org:device:InternetGatewayDevice:1",
                  "urn:schemas-upnp-org:device:InternetGatewayDevice:2")
SERVICE_TYPES = ("urn:schemas-upnp-org:service:WANIPConnection:2",
                 "urn:schemas-upnp-org:service:WANIPConnection:1",
                 "urn:schemas-upnp-org:service:WANPPPConnection:1")


class UPnPError(Exception):
    pass


class PortMapper(object):
    """Opens one TCP port on the router. Use from a worker thread."""

    def __init__(self, port, local_ip, description="Sims 4 Multiplayer"):
        self.port = int(port)
        self.local_ip = local_ip
        self.description = description
        self.control_url = None
        self.service = None
        self.mapped = False
        self.external_ip = None
        self._lock = threading.Lock()

    def _discover(self, timeout=2.5):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.settimeout(timeout)
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            if self.local_ip:
                try:
                    sock.bind((self.local_ip, 0))
                except OSError:
                    pass
            for st in SEARCH_TARGETS:
                msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
                       "MAN: \"ssdp:discover\"\r\nMX: 2\r\nST: %s\r\n\r\n" % st)
                sock.sendto(msg.encode("ascii"), SSDP_ADDR)
            locations = []
            while True:
                try:
                    data, addr = sock.recvfrom(8192)
                except socket.timeout:
                    break
                m = re.search(rb"(?im)^location:\s*(\S+)", data)
                if not m:
                    continue
                loc = m.group(1).decode("ascii", "replace")
                host = urllib.parse.urlparse(loc).hostname or ""
                # Only trust a router on our own network that answered itself.
                if host == addr[0] and is_private_ip(host) and loc not in locations:
                    locations.append(loc)
            return locations
        finally:
            sock.close()

    def _find_service(self, location):
        with urllib.request.urlopen(location, timeout=4) as r:
            xml = r.read(512 * 1024)
        root = ET.fromstring(xml)
        for el in root.iter():
            if not el.tag.endswith("service"):
                continue
            stype = ctrl = None
            for child in el:
                if child.tag.endswith("serviceType"):
                    stype = (child.text or "").strip()
                elif child.tag.endswith("controlURL"):
                    ctrl = (child.text or "").strip()
            if stype in SERVICE_TYPES and ctrl:
                url = urllib.parse.urljoin(location, ctrl)
                if urllib.parse.urlparse(url).hostname == urllib.parse.urlparse(location).hostname:
                    return url, stype
        return None, None

    def _soap(self, action, args):
        body = "".join("<%s>%s</%s>" % (k, _xml_escape(str(v)), k) for k, v in args)
        envelope = ('<?xml version="1.0"?>'
                    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                    's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                    '<u:%s xmlns:u="%s">%s</u:%s></s:Body></s:Envelope>'
                    % (action, self.service, body, action)).encode("utf-8")
        req = urllib.request.Request(self.control_url, data=envelope, method="POST", headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": '"%s#%s"' % (self.service, action)})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.read(256 * 1024).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            detail = e.read(4096).decode("utf-8", "replace")
            m = re.search(r"<errorDescription>([^<]*)<", detail)
            raise UPnPError(m.group(1) if m else "router refused (%d)" % e.code)
        except OSError as e:
            raise UPnPError(str(e))

    def open(self):
        """Returns the external IP. Raises UPnPError with a readable reason."""
        with self._lock:
            locations = self._discover()
            if not locations:
                raise UPnPError("No router answered. UPnP may be off in the router settings.")
            for loc in locations:
                try:
                    self.control_url, self.service = self._find_service(loc)
                except (OSError, ET.ParseError):
                    continue
                if self.control_url:
                    break
            if not self.control_url:
                raise UPnPError("The router does not offer port forwarding over UPnP.")
            self._soap("AddPortMapping", [
                ("NewRemoteHost", ""), ("NewExternalPort", self.port), ("NewProtocol", "TCP"),
                ("NewInternalPort", self.port), ("NewInternalClient", self.local_ip),
                ("NewEnabled", 1), ("NewPortMappingDescription", self.description),
                ("NewLeaseDuration", 0)])
            self.mapped = True
            try:
                resp = self._soap("GetExternalIPAddress", [])
                m = re.search(r"<NewExternalIPAddress>([^<]*)<", resp)
                ip = (m.group(1).strip() if m else "") or None
                self.external_ip = ip
            except UPnPError:
                self.external_ip = None
            return self.external_ip

    def close(self):
        with self._lock:
            if not self.mapped:
                return
            try:
                self._soap("DeletePortMapping", [("NewRemoteHost", ""), ("NewExternalPort", self.port),
                                                 ("NewProtocol", "TCP")])
            except UPnPError:
                pass
            self.mapped = False


# ---------------------------------------------------------------------------
# Windows Firewall: friends cannot reach a host whose firewall blocks the port
# ---------------------------------------------------------------------------

FIREWALL_RULE = "Sims 4 Multiplayer"


def firewall_rule_ok(port):
    """True if our inbound rule exists for this port, False if not, None if unknown."""
    if os.name != "nt":
        return None
    try:
        r = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", "name=%s" % FIREWALL_RULE],
                           capture_output=True, text=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return False
    return re.search(r"\b%d\b" % int(port), r.stdout) is not None


def request_firewall_rule(port):
    """Ask Windows (with its own approval prompt) to let the lobby port in.

    Returns None when the prompt was shown, or an error string.
    """
    if os.name != "nt":
        return "Only needed on Windows."
    import ctypes
    port = int(port)
    args = ('/c netsh advfirewall firewall delete rule name="{n}" >nul 2>&1 & '
            'netsh advfirewall firewall add rule name="{n}" dir=in action=allow protocol=TCP '
            'localport={p} profile=private,public').format(n=FIREWALL_RULE, p=port)
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", args, None, 0)
    if rc <= 32:
        return "Windows did not allow the change (code %d)." % rc
    return None


def _xml_escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def describe_external_ip(ip):
    """Carrier-grade NAT (100.64/10) or a private address means port forwarding cannot work."""
    if not ip:
        return None
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if a in ipaddress.ip_network("100.64.0.0/10") or a.is_private:
        return ("Your internet provider shares one public address between many homes (CGNAT), "
                "so friends cannot reach your router directly. Use playit.gg, Tailscale or ZeroTier.")
    return None
