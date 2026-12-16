"""Field network tools: validation, parsing and live checks against local services."""

from __future__ import annotations

import datetime as dt
import http.server
import socket
import sys
import threading
import unittest

from app.tools import nettools
from app.tools.registry import ToolRegistry


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server API
        body = b"<html><head><title>Raza Test Page</title></head><body>ok</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class SubnetTests(unittest.TestCase):
    def test_ipv4_cidr(self):
        r = nettools.subnet_calculator("10.20.0.0/22")
        self.assertEqual((r["netmask"], r["wildcard"], r["broadcast"]), ("255.255.252.0", "0.0.3.255", "10.20.3.255"))
        self.assertEqual((r["first_usable"], r["last_usable"], r["usable_hosts"]), ("10.20.0.1", "10.20.3.254", 1022))
        self.assertTrue(r["private"])

    def test_address_and_mask(self):
        r = nettools.subnet_calculator("192.168.1.77 255.255.255.192")
        self.assertEqual(r["network"], "192.168.1.64/26")
        self.assertEqual(r["address"], "192.168.1.77")
        self.assertEqual(r["usable_hosts"], 62)

    def test_point_to_point_and_host_routes(self):
        self.assertEqual(nettools.subnet_calculator("10.0.0.0/31")["usable_hosts"], 2)
        self.assertEqual(nettools.subnet_calculator("10.0.0.5/32")["usable_hosts"], 1)

    def test_split(self):
        r = nettools.subnet_calculator("10.0.0.0/22", split_prefix=24)
        self.assertEqual(r["split"]["subnets"], ["10.0.0.0/24", "10.0.1.0/24", "10.0.2.0/24", "10.0.3.0/24"])
        big = nettools.subnet_calculator("10.0.0.0/8", split_prefix=24)["split"]
        self.assertEqual((big["count"], len(big["subnets"]), big["truncated"]), (65536, 64, True))
        with self.assertRaises(ValueError):
            nettools.subnet_calculator("10.0.0.0/24", split_prefix=20)

    def test_ipv6_and_invalid(self):
        r = nettools.subnet_calculator("2001:db8::/64")
        self.assertEqual((r["version"], r["broadcast"]), (6, None))
        for bad in ("", "300.1.1.1/24", "hello"):
            with self.assertRaises(ValueError):
                nettools.subnet_calculator(bad)


class PortTests(unittest.TestCase):
    def test_parse_ports(self):
        self.assertEqual(nettools.parse_ports("22, 80,443"), [22, 80, 443])
        self.assertEqual(nettools.parse_ports("8000-8003"), [8000, 8001, 8002, 8003])
        self.assertEqual(nettools.parse_ports([22, "22"]), [22])
        self.assertEqual(nettools.parse_ports(None), list(nettools.COMMON_PORTS))
        for bad in ("0", "70000", "1-100", "ssh", ",".join(str(p) for p in range(1, 70))):
            with self.assertRaises(ValueError, msg=bad):
                nettools.parse_ports(bad)

    def test_open_and_closed(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        open_port = listener.getsockname()[1]
        spare = socket.socket()
        spare.bind(("127.0.0.1", 0))
        closed_port = spare.getsockname()[1]
        spare.close()
        try:
            r = nettools.port_check("127.0.0.1", f"{open_port},{closed_port}", timeout=1)
        finally:
            listener.close()
        states = {p["port"]: p["state"] for p in r["ports"]}
        self.assertEqual(states, {open_port: "open", closed_port: "closed"})
        self.assertEqual(r["open"], [open_port])

    def test_rejects_bad_hosts(self):
        for bad in ("", "-oProxyCommand=x", "a b", "x" * 300):
            with self.assertRaises(ValueError):
                nettools.port_check(bad, "22")


class HttpTests(unittest.TestCase):
    def test_local_page(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            r = nettools.http_check(f"http://127.0.0.1:{server.server_port}/", timeout=5)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["title"], "Raza Test Page")
        self.assertIsInstance(r["elapsed_ms"], int)
        self.assertNotIn("certificate", r)

    def test_connection_refused_is_reported(self):
        spare = socket.socket()
        spare.bind(("127.0.0.1", 0))
        port = spare.getsockname()[1]
        spare.close()
        r = nettools.http_check(f"http://127.0.0.1:{port}/", timeout=2)
        self.assertEqual(r["error"], "connection failed")

    def test_validation(self):
        for bad in ("", "ftp://example.com", "https://bad host/"):
            with self.assertRaises(ValueError):
                nettools.http_check(bad)
        with self.assertRaises(ValueError):
            nettools.http_check("http://127.0.0.1/", method="POST")

    def test_certificate_details(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID

        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "raza.test")])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(1).not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(now + dt.timedelta(days=30, hours=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("raza.test")]), critical=False)
                .sign(key, hashes.SHA256()))
        info = nettools._describe_certificate(cert.public_bytes(serialization.Encoding.DER))
        self.assertEqual((info["subject"], info["names"], info["days_remaining"], info["self_signed"]),
                         ("raza.test", ["raza.test"], 30, True))


class ParserTests(unittest.TestCase):
    def test_traceroute_output(self):
        sample = ("traceroute to 1.1.1.1 (1.1.1.1), 20 hops max, 60 byte packets\n"
                  " 1  192.168.55.100  0.512 ms\n 2  *\n 3  10.1.0.1  4.210 ms\n 4  1.1.1.1  12.0 ms\n")
        hops = nettools.parse_trace(sample)
        self.assertEqual([h["hop"] for h in hops], [1, 2, 3, 4])
        self.assertEqual(hops[0], {"hop": 1, "address": "192.168.55.100", "rtt_ms": 0.512})
        self.assertIsNone(hops[1]["address"])

    def test_tracepath_output(self):
        sample = (" 1?: [LOCALHOST]                      pmtu 1500\n"
                  " 1:  192.168.1.1                                           1.022ms\n"
                  " 1:  192.168.1.1                                           0.980ms\n"
                  " 2:  no reply\n"
                  "     Resume: pmtu 1500\n")
        hops = nettools.parse_trace(sample)
        self.assertEqual(hops[0]["address"], "192.168.1.1")
        self.assertEqual(hops[1], {"hop": 2, "address": None, "rtt_ms": None})

    def test_nmcli_wifi(self):
        sample = ("*:Horizon Staff:AA\\:BB\\:CC\\:DD\\:EE\\:01:36:5180 MHz:540 Mbit/s:78:WPA2 802.1X\n"
                  " :Guest\\: Visitors:AA\\:BB\\:CC\\:DD\\:EE\\:02:6:2437 MHz:130 Mbit/s:91:WPA2\n"
                  " ::AA\\:BB\\:CC\\:DD\\:EE\\:03:6:2437 MHz:65 Mbit/s:20:\n")
        nets = nettools.parse_nmcli_wifi(sample)
        self.assertEqual([n["ssid"] for n in nets], ["Guest: Visitors", "Horizon Staff", "(hidden)"])
        staff = nets[1]
        self.assertEqual((staff["bssid"], staff["channel"], staff["band"], staff["in_use"]),
                         ("AA:BB:CC:DD:EE:01", 36, "5 GHz", True))
        self.assertEqual(nets[2]["security"], "open")
        blank = nettools.parse_nmcli_wifi(" :Lab:AA\\:BB\\:CC\\:DD\\:EE\\:04:1::54 Mbit/s:40:WPA2\n")
        self.assertIsNone(blank[0]["band"])  # nmcli left FREQ empty


class ScanSafetyTests(unittest.TestCase):
    def test_refuses_public_and_large_networks(self):
        for bad in ("8.8.8.0/24", "10.0.0.0/16", "2001:db8::/120"):
            with self.assertRaises(ValueError, msg=bad):
                nettools.lan_scan(bad)

    def test_sweep_reports_live_hosts_with_mac_and_name(self):
        from unittest.mock import patch

        with patch.object(nettools.shutil, "which", return_value="/usr/bin/ping"), \
             patch.object(nettools, "_ping_once", side_effect=lambda a: a == "192.168.50.2"), \
             patch.object(nettools, "_neighbors", return_value=[{"ip": "192.168.50.2", "mac": "aa:bb:cc:00:11:22"}]), \
             patch.object(nettools, "_reverse_name", return_value="printer.local"):
            r = nettools.lan_scan("192.168.50.0/29")
        self.assertEqual(r["scanned"], 6)
        self.assertEqual(r["hosts"], [{"ip": "192.168.50.2", "mac": "aa:bb:cc:00:11:22", "name": "printer.local"}])


    def test_default_scan_uses_the_lan_not_the_usb_link(self):
        from unittest.mock import patch

        tables = {
            ("-4", "route", "show", "default"): [{"dst": "default", "gateway": "10.1.20.1", "dev": "wlan0"}],
            ("-4", "addr", "show"): [
                {"ifname": "lo", "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8}]},
                {"ifname": "l4tbr0", "addr_info": [{"family": "inet", "local": "192.168.55.1", "prefixlen": 24}]},
                {"ifname": "eth0", "addr_info": [{"family": "inet", "local": "172.20.4.50", "prefixlen": 24}]},
                {"ifname": "wlan0", "addr_info": [{"family": "inet", "local": "10.1.20.77", "prefixlen": 24}]},
            ],
        }
        with patch.object(nettools, "_ip_json", side_effect=lambda *args: tables[args]):
            networks = [str(n) for n in nettools._local_networks()]
        self.assertEqual(networks, ["10.1.20.0/24", "172.20.4.0/24"])

    def test_missing_ping_is_reported(self):
        from unittest.mock import patch

        with patch.object(nettools.shutil, "which", return_value=None):
            result = nettools.lan_scan("192.168.50.0/29")
        self.assertIn("ping", result["error"])


class HttpCheckTests(unittest.TestCase):
    def test_unreachable_server_skips_the_certificate_probe(self):
        from unittest.mock import patch
        import requests

        with patch("requests.request", side_effect=requests.exceptions.ConnectTimeout("timed out")), \
             patch.object(nettools, "_certificate") as certificate:
            result = nettools.http_check("https://10.255.255.1", timeout=2)
        certificate.assert_not_called()
        self.assertIn("error", result)
        self.assertNotIn("certificate", result)


class RegistrationTests(unittest.TestCase):
    def test_registered_and_exposed(self):
        registry = ToolRegistry()
        exposed = {d["function"]["name"] for d in registry.get_definitions(categories={"network"})}
        for name in nettools.NETTOOLS:
            self.assertIn(name, exposed)
            self.assertEqual(registry.get_metadata(name)["category"], "network")
        result = registry.execute("subnet_calculator", {"network": "172.16.0.0/12"})
        self.assertTrue(result.success)
        self.assertEqual(result.result["usable_hosts"], 1048574)
        bad = registry.execute("lan_scan", {"network": "1.1.1.0/24"})
        self.assertFalse(bad.success)
        self.assertIn("private", bad.error)

    def test_agent_offers_field_tools(self):
        from app.agent.agent import RazaAgent

        pick = RazaAgent._field_network_tools
        self.assertIn("port_check", pick("is rdp open on 10.0.0.5"))
        self.assertIn("http_check", pick("when does the certificate on intranet.example.edu.au expire"))
        self.assertIn("subnet_calculator", pick("how many usable hosts in 10.4.0.0/21"))
        self.assertIn("lan_scan", pick("what devices are on this network"))
        passive = pick("what is the mac address of 10.0.0.1")
        self.assertIn("lan_neighbors", passive)
        self.assertNotIn("lan_scan", passive)  # an active sweep needs an explicit ask
        self.assertIn("wifi_scan", pick("why is the wifi slow in the library"))
        self.assertIn("traceroute", pick("traceroute to 8.8.8.8"))
        self.assertEqual(pick("write me a haiku about autumn"), set())
        self.assertEqual(pick("aruba switch port 1/1/3 is down"), set())


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.exit(0 if result.wasSuccessful() else 1)
