"""Field network tools for a technician carrying RazaAI on a Jetson.

Every tool here is read-only: it observes the network and never changes the
device's configuration. Inputs are validated and the work is bounded, so a
small model cannot turn one call into a long scan or a scan of the internet.
"""

from __future__ import annotations

import concurrent.futures
import datetime as _dt
import ipaddress
import json
import re
import shutil
import socket
import ssl
import subprocess
import time
import urllib.parse

_HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
MAX_PORTS = 64
MAX_SCAN_HOSTS = 512
MAX_HOPS = 30


def _meta(name, timeout, risk="read_only"):
    return {"name": name, "category": "network", "risk": risk, "permission": "automatic", "timeout": timeout}


def _definition(name, description, properties, required=()):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": list(required)}}}


def _host(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("host must be a hostname or IP address")
    value = value.strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    if not _HOST_RE.fullmatch(value) or value.startswith(("-", ".")):
        raise ValueError(f"invalid hostname: {value!r}")
    return value


def _resolve(host: str) -> str | None:
    """First address for host, IPv4 first: many sites publish AAAA records
    that a school or client LAN cannot route."""
    for family in (socket.AF_INET, socket.AF_UNSPEC):
        try:
            return socket.getaddrinfo(host, None, family, proto=socket.IPPROTO_TCP)[0][4][0]
        except (socket.gaierror, OSError, IndexError):
            continue
    return None


# ---------------------------------------------------------------- port_check

COMMON_PORTS = (22, 53, 80, 443, 445, 3389, 8080, 8443)
_BANNER_PORTS = {21, 22, 25, 110, 143, 587}


def parse_ports(ports) -> list[int]:
    """Accept 443, "22,80,443", "8000-8010" or a list; at most 64 distinct ports."""
    if ports in (None, "", []):
        return list(COMMON_PORTS)
    items = ports if isinstance(ports, (list, tuple)) else re.split(r"[\s,]+", str(ports).strip())
    result: list[int] = []
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        match = re.fullmatch(r"(\d{1,5})\s*-\s*(\d{1,5})", text)
        if match:
            low, high = int(match[1]), int(match[2])
            if low > high:
                low, high = high, low
            if high - low + 1 > MAX_PORTS:
                raise ValueError(f"a port range may cover at most {MAX_PORTS} ports")
            numbers = range(low, high + 1)
        elif text.isdigit():
            numbers = [int(text)]
        else:
            raise ValueError(f"invalid port: {text!r}")
        for number in numbers:
            if not 1 <= number <= 65535:
                raise ValueError(f"port out of range: {number}")
            if number not in result:
                result.append(number)
    if len(result) > MAX_PORTS:
        raise ValueError(f"check at most {MAX_PORTS} ports at a time")
    return result


def _probe_port(address: str, port: int, timeout: float) -> dict:
    started = time.perf_counter()
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        service = socket.getservbyport(port, "tcp")
    except OSError:
        service = None
    entry = {"port": port, "service": service}
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect((address, port))
        except socket.timeout:
            return {**entry, "state": "filtered", "detail": "no answer (firewall or host down)"}
        except ConnectionRefusedError:
            return {**entry, "state": "closed", "detail": "connection refused"}
        except OSError as exc:
            return {**entry, "state": "unreachable", "detail": exc.strerror or str(exc)}
        entry.update(state="open", latency_ms=round((time.perf_counter() - started) * 1000, 1))
        if port in _BANNER_PORTS:
            try:
                sock.settimeout(min(1.0, timeout))
                banner = sock.recv(200).decode("utf-8", "replace").strip()
                if banner:
                    entry["banner"] = banner.splitlines()[0][:120]
            except OSError:
                pass
        return entry


def port_check(host, ports=None, timeout=2):
    """TCP connect test of one host's ports, with service names and banners."""
    host = _host(host)
    port_list = parse_ports(ports)
    try:
        timeout = max(0.2, min(float(timeout), 5.0))
    except (TypeError, ValueError):
        raise ValueError("timeout must be a number of seconds")
    address = _resolve(host)
    if address is None:
        return {"host": host, "resolved": None, "ports": [], "error": f"could not resolve {host}"}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(32, len(port_list))) as pool:
        results = list(pool.map(lambda p: _probe_port(address, p, timeout), port_list))
    return {"host": host, "resolved": address, "ports": results,
            "open": [r["port"] for r in results if r["state"] == "open"]}


PORT_CHECK_METADATA = _meta("port_check", 45)
PORT_CHECK_DEFINITION = _definition(
    "port_check",
    "Test which TCP ports on a host accept connections (open, closed or filtered), with service names "
    "and SSH/SMTP banners. Use for 'is RDP/SSH/HTTPS reachable', firewall and service checks.",
    {"host": {"type": "string", "description": "Hostname or IP address."},
     "ports": {"type": "string", "description": "Ports such as '22,443' or '8000-8010' (max 64). Default: common ports."},
     "timeout": {"type": "number", "description": "Seconds per port, 0.2 to 5. Default 2."}},
    ("host",),
)


# ---------------------------------------------------------------- traceroute

_HOP_RE = re.compile(r"^\s*(\d+)[?:]?\s+(.*)$")
_RTT_RE = re.compile(r"([\d.]+)\s*ms")
_ADDR_RE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]+:[0-9a-fA-F:]+)")


def parse_trace(output: str) -> list[dict]:
    hops: dict[int, dict] = {}
    for line in output.splitlines():
        match = _HOP_RE.match(line)
        if not match:
            continue
        number, rest = int(match[1]), match[2]
        if "no reply" in rest or rest.strip().startswith("*"):
            hops.setdefault(number, {"hop": number, "address": None, "rtt_ms": None})
            continue
        address = _ADDR_RE.search(rest)
        rtt = _RTT_RE.search(rest)
        hop = {"hop": number, "address": address[1] if address else None,
               "rtt_ms": float(rtt[1]) if rtt else None}
        if number not in hops or hops[number]["address"] is None:
            hops[number] = hop
    return [hops[n] for n in sorted(hops)]


def traceroute(target, max_hops=20):
    """Show the router path to a host using traceroute or tracepath (no root needed)."""
    target = _host(target)
    try:
        max_hops = max(1, min(int(max_hops), MAX_HOPS))
    except (TypeError, ValueError):
        raise ValueError("max_hops must be an integer")
    if shutil.which("traceroute"):
        command = ["traceroute", "-n", "-q", "1", "-w", "1", "-m", str(max_hops), target]
    elif shutil.which("tracepath"):
        command = ["tracepath", "-n", "-m", str(max_hops), target]
    else:
        return {"target": target, "hops": [], "error": "neither traceroute nor tracepath is installed "
                "(sudo apt install traceroute)"}
    proc = subprocess.run(command, capture_output=True, text=True, timeout=max_hops * 2 + 10, check=False)
    hops = parse_trace(proc.stdout)
    destination = _resolve(target)
    reached = bool(destination and any(h["address"] == destination for h in hops))
    return {"target": target, "resolved": destination, "tool": command[0], "hops": hops, "reached": reached,
            "error": proc.stderr.strip() or None if proc.returncode and not hops else None}


TRACEROUTE_METADATA = _meta("traceroute", 75)
TRACEROUTE_DEFINITION = _definition(
    "traceroute",
    "Trace the router path (hops and latency) from this device to a host, to find where traffic stops "
    "or slows down.",
    {"target": {"type": "string", "description": "Hostname or IP address."},
     "max_hops": {"type": "integer", "description": "Maximum hops, 1 to 30. Default 20."}},
    ("target",),
)


# ---------------------------------------------------------------- http_check

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def _certificate(host: str, port: int, timeout: float) -> dict:
    """Verify the server certificate, then read its details even if verification failed."""
    result: dict = {}
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as tls:
                result.update(verified=True, tls_version=tls.version())
    except ssl.SSLCertVerificationError as exc:
        result.update(verified=False, verify_error=exc.verify_message or str(exc))
    except (OSError, ssl.SSLError) as exc:
        return {"error": str(exc)}
    insecure = ssl.create_default_context()
    insecure.check_hostname = False
    insecure.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with insecure.wrap_socket(raw, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
                result.setdefault("tls_version", tls.version())
    except (OSError, ssl.SSLError) as exc:
        result["error"] = str(exc)
        return result
    result.update(_describe_certificate(der))
    return result


def _describe_certificate(der: bytes | None) -> dict:
    if not der:
        return {}
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
    except ImportError:
        return {}
    cert = x509.load_der_x509_certificate(der)

    def first(name, oid):
        values = name.get_attributes_for_oid(oid)
        return values[0].value if values else None

    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        names = []
    expires = cert.not_valid_after_utc
    return {
        "subject": first(cert.subject, NameOID.COMMON_NAME),
        "issuer": first(cert.issuer, NameOID.ORGANIZATION_NAME) or first(cert.issuer, NameOID.COMMON_NAME),
        "names": list(names)[:10],
        "not_after": expires.isoformat(),
        "days_remaining": (expires - _dt.datetime.now(_dt.timezone.utc)).days,
        "self_signed": cert.issuer == cert.subject,
    }


def http_check(url, method="GET", timeout=10):
    """Fetch a URL's status, timing, redirects, server and TLS certificate details."""
    import requests

    text = str(url or "").strip()
    if not text:
        raise ValueError("url is required")
    if "://" not in text:
        text = "https://" + text
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("url must be an http or https address")
    _host(parsed.hostname)
    method = str(method or "GET").upper()
    if method not in {"GET", "HEAD"}:
        raise ValueError("method must be GET or HEAD")
    try:
        timeout = max(1.0, min(float(timeout), 20.0))
    except (TypeError, ValueError):
        raise ValueError("timeout must be a number of seconds")
    result = {"url": text, "method": method}
    started = time.perf_counter()
    try:
        response = requests.request(method, text, timeout=timeout, allow_redirects=True, stream=True,
                                    headers={"User-Agent": "RazaAI-http-check/1.0"})
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        result.update(status=response.status_code, reason=response.reason, final_url=response.url,
                      redirects=[f"{r.status_code} {r.headers.get('Location', '')}" for r in response.history],
                      server=response.headers.get("Server"), content_type=response.headers.get("Content-Type"))
        if method == "GET" and "html" in str(response.headers.get("Content-Type", "")):
            raw = response.raw.read(65536, decode_content=True)
            try:
                body = raw.decode(response.encoding or "utf-8", "replace")
            except LookupError:  # an encoding name Python does not know
                body = raw.decode("utf-8", "replace")
            title = _TITLE_RE.search(body)
            if title:
                result["title"] = " ".join(title[1].split())[:120]
        response.close()
    except requests.exceptions.SSLError as exc:
        # The certificate details below usually explain this one.
        result.update(error="TLS handshake or certificate verification failed", detail=str(exc)[:300])
    except requests.exceptions.ConnectionError as exc:
        result.update(error="connection failed", detail=str(exc)[:300])
    except requests.exceptions.Timeout:
        result.update(error=f"no response within {timeout:g} seconds")
    except requests.exceptions.RequestException as exc:
        result.update(error="request failed", detail=str(exc)[:300])
    # Skip the certificate when the server never answered: two more connection
    # timeouts would push the tool past its deadline and lose this result.
    reachable = "status" in result or result.get("error", "").startswith("TLS")
    if parsed.scheme == "https" and reachable:
        result["certificate"] = _certificate(parsed.hostname, parsed.port or 443, min(timeout, 5.0))
    return result


HTTP_CHECK_METADATA = _meta("http_check", 45)
HTTP_CHECK_DEFINITION = _definition(
    "http_check",
    "Check a website or web service: HTTP status, response time, redirects, server header, page title, "
    "and the TLS certificate's issuer, names and days until expiry. Works for intranet and public URLs.",
    {"url": {"type": "string", "description": "URL or hostname, e.g. https://intranet.example.edu.au"},
     "method": {"type": "string", "enum": ["GET", "HEAD"], "description": "Default GET."},
     "timeout": {"type": "number", "description": "Seconds, 1 to 20. Default 10."}},
    ("url",),
)


# ---------------------------------------------------------- subnet_calculator

def subnet_calculator(network, split_prefix=None):
    """IPv4/IPv6 subnet maths: mask, range, broadcast, host count and optional splits."""
    text = str(network or "").strip()
    parts = text.split()
    if len(parts) == 2 and "/" not in parts[0]:
        text = f"{parts[0]}/{parts[1]}"  # "192.168.1.10 255.255.255.0"
    try:
        interface = ipaddress.ip_interface(text)
    except ValueError as exc:
        raise ValueError(f"not an address with prefix or mask: {network!r}") from exc
    net = interface.network
    hosts = net.num_addresses
    if net.version == 4:
        usable = hosts - 2 if net.prefixlen <= 30 else hosts
        first = net.network_address + (1 if net.prefixlen <= 30 else 0)
        last = net.broadcast_address - (1 if net.prefixlen <= 30 else 0)
    else:
        usable, first, last = hosts, net.network_address, net.broadcast_address
    result = {
        "input": str(network), "network": str(net), "version": net.version, "prefix": net.prefixlen,
        "netmask": str(net.netmask), "wildcard": str(net.hostmask),
        "broadcast": str(net.broadcast_address) if net.version == 4 else None,
        "first_usable": str(first), "last_usable": str(last), "usable_hosts": usable,
        "private": net.is_private,
    }
    if interface.ip != net.network_address:
        result["address"] = str(interface.ip)
    if split_prefix not in (None, ""):
        new_prefix = int(split_prefix)
        if not net.prefixlen < new_prefix <= net.max_prefixlen:
            raise ValueError(f"split_prefix must be between {net.prefixlen + 1} and {net.max_prefixlen}")
        count = 2 ** (new_prefix - net.prefixlen)
        subnets = []
        for index, subnet in enumerate(net.subnets(new_prefix=new_prefix)):
            if index == 64:
                break
            subnets.append(str(subnet))
        result["split"] = {"prefix": new_prefix, "count": count, "subnets": subnets,
                           "truncated": count > len(subnets)}
    return result


SUBNET_CALCULATOR_METADATA = _meta("subnet_calculator", 5)
SUBNET_CALCULATOR_DEFINITION = _definition(
    "subnet_calculator",
    "Calculate subnet details exactly (never do subnet maths in your head): netmask, wildcard, network, "
    "broadcast, usable range and host count, and optionally split it into smaller subnets.",
    {"network": {"type": "string", "description": "CIDR or address and mask, e.g. 10.20.0.0/22 or '192.168.1.10 255.255.255.0'."},
     "split_prefix": {"type": "integer", "description": "Optional new prefix length to split into, e.g. 24."}},
    ("network",),
)


# ------------------------------------------------------ lan_neighbors / scan

def _neighbors() -> list[dict]:
    proc = subprocess.run(["ip", "-j", "neigh", "show"], capture_output=True, text=True, timeout=5, check=False)
    try:
        rows = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        rows = []
    found = []
    for row in rows:
        state = row.get("state") or []
        if "FAILED" in state or "INCOMPLETE" in state:
            continue
        found.append({"ip": row.get("dst"), "mac": row.get("lladdr"), "interface": row.get("dev"),
                      "state": ",".join(state) if isinstance(state, list) else str(state)})
    return found


def lan_neighbors():
    """Hosts this device has recently talked to on the local network (ARP/NDP table)."""
    if not shutil.which("ip"):
        return {"neighbors": [], "error": "the `ip` command is not available"}
    return {"neighbors": _neighbors()}


LAN_NEIGHBORS_METADATA = _meta("lan_neighbors", 10)
LAN_NEIGHBORS_DEFINITION = _definition(
    "lan_neighbors",
    "List devices this Jetson has recently seen on its local networks (IP, MAC address, interface) from "
    "the ARP/neighbour table. Fast and passive.",
    {},
)


# Container bridges and the Jetson's USB device-mode link (l4tbr0, usb0, rndis0)
# are not the site LAN a technician means by "this network".
_NOT_LAN = ("lo", "docker", "br-", "veth", "virbr", "l4tbr", "usb", "rndis", "dummy", "can", "tun", "wg")


def _ip_json(*args) -> list:
    proc = subprocess.run(["ip", "-j", *args], capture_output=True, text=True, timeout=5, check=False)
    try:
        return json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return []


def _local_networks() -> list[ipaddress.IPv4Network]:
    """This device's IPv4 LANs, the one with the default route first."""
    default_devs = [row.get("dev") for row in _ip_json("-4", "route", "show", "default") if row.get("dev")]
    found = []
    for row in _ip_json("-4", "addr", "show"):
        name = str(row.get("ifname") or "")
        if name.startswith(_NOT_LAN):
            continue
        for info in row.get("addr_info") or []:
            if info.get("family") == "inet":
                network = ipaddress.ip_interface(f"{info['local']}/{info['prefixlen']}").network
                rank = default_devs.index(name) if name in default_devs else len(default_devs)
                found.append((rank, network))
    return [network for _rank, network in sorted(found, key=lambda item: item[0])]


def _ping_once(address: str) -> bool:
    proc = subprocess.run(["ping", "-n", "-c", "1", "-W", "1", address], capture_output=True, timeout=5, check=False)
    return proc.returncode == 0


def _reverse_name(address: str) -> str | None:
    try:
        return socket.gethostbyaddr(address)[0]
    except (socket.herror, socket.gaierror, OSError):
        return None


def lan_scan(network=None):
    """Ping-sweep a private subnet (max 512 addresses) and list live hosts with MAC and name."""
    if network in (None, ""):
        candidates = [n for n in _local_networks() if n.is_private and n.num_addresses <= 4096]
        if not candidates:
            raise ValueError("no private local network found; pass network, e.g. 192.168.1.0/24")
        net = candidates[0]
        if net.num_addresses > MAX_SCAN_HOSTS:
            raise ValueError(f"the local network {net} is larger than {MAX_SCAN_HOSTS} addresses; "
                             "pass a smaller network such as a /24 inside it")
    else:
        net = ipaddress.ip_network(str(network).strip(), strict=False)
    if net.version != 4:
        raise ValueError("lan_scan supports IPv4 networks")
    if not (net.is_private or net.is_link_local):
        raise ValueError("lan_scan only scans private or link-local networks")
    if net.num_addresses > MAX_SCAN_HOSTS:
        raise ValueError(f"scan at most {MAX_SCAN_HOSTS} addresses (a /23); split the network first")
    if not shutil.which("ping"):
        return {"network": str(net), "hosts": [], "error": "the ping command is not installed (iputils-ping)"}
    addresses = [str(a) for a in (net.hosts() if net.prefixlen < 31 else net)]
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
        alive = [a for a, up in zip(addresses, pool.map(_ping_once, addresses)) if up]
    macs = {row["ip"]: row["mac"] for row in _neighbors() if row.get("mac")}
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        names = dict(zip(alive, pool.map(_reverse_name, alive)))
    hosts = [{"ip": a, "mac": macs.get(a), "name": names.get(a)} for a in alive]
    return {"network": str(net), "scanned": len(addresses), "hosts": hosts,
            "seconds": round(time.perf_counter() - started, 1),
            "note": "Hosts that block ping do not appear; use port_check on a specific address."}


LAN_SCAN_METADATA = _meta("lan_scan", 90, risk="network_probe")
LAN_SCAN_DEFINITION = _definition(
    "lan_scan",
    "Find live devices on a private subnet (ping sweep, at most 512 addresses) with MAC addresses and "
    "DNS names. Defaults to this device's own LAN. Only for networks you are authorised to test.",
    {"network": {"type": "string", "description": "Private IPv4 network such as 192.168.1.0/24. Optional."}},
)


# ---------------------------------------------------------------- wifi_scan

def _split_nmcli(line: str) -> list[str]:
    """Split nmcli terse output, where literal colons are escaped as \\:."""
    fields, current, escaped = [], [], False
    for char in line:
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
    fields.append("".join(current))
    return fields


def _band(freq: str) -> str | None:
    mhz = freq.split()[0] if freq.split() else ""
    if not mhz.isdigit():
        return None
    return "6 GHz" if int(mhz) > 5925 else "5 GHz" if int(mhz) > 4000 else "2.4 GHz"


def parse_nmcli_wifi(output: str) -> list[dict]:
    networks = []
    for line in output.splitlines():
        fields = _split_nmcli(line)
        if len(fields) < 8:
            continue
        in_use, ssid, bssid, channel, freq, rate, signal, security = fields[:8]
        networks.append({
            "in_use": in_use.strip() == "*", "ssid": ssid or "(hidden)", "bssid": bssid,
            "channel": int(channel) if channel.isdigit() else channel,
            "band": _band(freq),
            "rate": rate, "signal": int(signal) if signal.isdigit() else None, "security": security or "open",
        })
    networks.sort(key=lambda n: -(n["signal"] or 0))
    return networks


def wifi_scan():
    """Nearby Wi-Fi networks with signal, channel, band and security, plus channel crowding."""
    if not shutil.which("nmcli"):
        return {"networks": [], "error": "nmcli (NetworkManager) is not available"}
    proc = subprocess.run(
        ["nmcli", "-t", "-f", "IN-USE,SSID,BSSID,CHAN,FREQ,RATE,SIGNAL,SECURITY", "device", "wifi", "list",
         "--rescan", "auto"], capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode:
        return {"networks": [], "error": proc.stderr.strip() or "nmcli failed (is there a Wi-Fi adapter?)"}
    networks = parse_nmcli_wifi(proc.stdout)
    crowding: dict[str, int] = {}
    for item in networks:
        crowding[str(item["channel"])] = crowding.get(str(item["channel"]), 0) + 1
    connected = next((n for n in networks if n["in_use"]), None)
    return {"networks": networks[:40], "count": len(networks), "connected": connected,
            "access_points_per_channel": dict(sorted(crowding.items(), key=lambda kv: -kv[1]))}


WIFI_SCAN_METADATA = _meta("wifi_scan", 40)
WIFI_SCAN_DEFINITION = _definition(
    "wifi_scan",
    "Scan nearby Wi-Fi networks: SSID, BSSID, signal %, channel, band and security, the network this "
    "device is on, and how crowded each channel is. Use for wireless coverage and interference questions.",
    {},
)


NETTOOLS = {
    "port_check": (port_check, PORT_CHECK_DEFINITION, PORT_CHECK_METADATA),
    "traceroute": (traceroute, TRACEROUTE_DEFINITION, TRACEROUTE_METADATA),
    "http_check": (http_check, HTTP_CHECK_DEFINITION, HTTP_CHECK_METADATA),
    "subnet_calculator": (subnet_calculator, SUBNET_CALCULATOR_DEFINITION, SUBNET_CALCULATOR_METADATA),
    "lan_neighbors": (lan_neighbors, LAN_NEIGHBORS_DEFINITION, LAN_NEIGHBORS_METADATA),
    "lan_scan": (lan_scan, LAN_SCAN_DEFINITION, LAN_SCAN_METADATA),
    "wifi_scan": (wifi_scan, WIFI_SCAN_DEFINITION, WIFI_SCAN_METADATA),
}
