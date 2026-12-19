"""Pruebas sin red ni DNS real: Cloudflare, check-host y el listado se simulan.

    python3 -m unittest -v

Las zonas falsas incluyen el caso que más problemas da en la práctica: un apex
con CAA, MX y TXT junto al CNAME/A que se conmuta.
"""

import copy
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("failover", HERE / "failover.py")
lf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lf)

# Solo direcciones y dominios de documentación (RFC 5737 / RFC 2606).
TARGET = "203.0.113.10"
TUN = "00000000-0000-0000-0000-000000000000.cfargotunnel.com"
RECORDS = {
    "example.com": ["app", "api", "mcp"],
    "example.org": ["@", "www"],
    "example.net": ["@", "www"],
}
OK_NODE = [[1, 0.16, "OK", "200", "188.114.96.1"]]
FAIL_NODE = [[0, 10.0, "Connection timed out", None, None]]
ERR_NODE = [None, {"message": "Connect timeout"}]


def make_cfg(state_file=Path("/nonexistent/state.json")):
    return lf.Config(target_ip=TARGET, probe_host="app.example.com",
                     records=copy.deepcopy(RECORDS), proxy_type="CNAME",
                     proxy_content=TUN, token="token-falso",
                     own_ip_prefixes=["203.0.113."], state_file=state_file)


CFG = make_cfg()


class FakeCF(lf.CF):
    """Cloudflare en memoria; rechaza (como la API real) dos A/CNAME en un nombre."""

    def __init__(self, records, fail_on=()):
        super().__init__("token-falso")
        self.records = records
        self.fail_on = set(fail_on)
        self.puts = []

    def zone_id(self, zone):
        return zone

    def _req(self, method, path, body=None):
        if method == "GET":
            name = path.split("name=")[1]
            return sorted([copy.deepcopy(r) for r in self.records if r["name"] == name],
                          key=lambda r: r["type"])
        if method == "PUT":
            rid = path.rsplit("/", 1)[1]
            rec = next(r for r in self.records if r["id"] == rid)
            if rec["name"] in self.fail_on:
                raise RuntimeError("HTTP Error 400: Bad Request")
            others = [r for r in self.records if r["name"] == rec["name"] and r["id"] != rid]
            if body["type"] in ("A", "CNAME") and any(o["type"] in ("A", "CNAME") for o in others):
                raise RuntimeError("HTTP Error 400: Bad Request")
            self.puts.append((rec["name"], rec["type"], body["type"]))
            rec.update(type=body["type"], content=body["content"], proxied=body["proxied"])
            return rec
        raise AssertionError(method)


def zone_records(mode="proxy", partial_direct=()):
    recs, i = [], 0
    for zone, names in RECORDS.items():
        for n in names:
            fq = lf.fqdn_of(zone, n)
            i += 1
            direct = mode == "direct" or fq in partial_direct
            recs.append({"id": f"r{i}", "name": fq,
                         "type": "A" if direct else "CNAME",
                         "content": TARGET if direct else TUN, "proxied": not direct})
            if n == "@":
                for t, c in (("CAA", '0 issue "letsencrypt.org"'), ("MX", "mx.example"),
                             ("TXT", "v=spf1 -all")):
                    i += 1
                    recs.append({"id": f"r{i}", "name": fq, "type": t,
                                 "content": c, "proxied": False})
    return recs


def blocklist(blocked_cf=(), other=()):
    data = [{"ip": ip, "isp": "Movistar", "description": "Cloudflare",
             "stateChanges": [{"state": True}]} for ip in blocked_cf]
    data += [{"ip": ip, "isp": "Movistar", "description": "Otro",
              "stateChanges": [{"state": True}]} for ip in other]
    data.append({"ip": "188.114.96.1", "isp": "DIGI", "description": "Cloudflare",
                 "stateChanges": [{"state": True}, {"state": False}]})
    return {"lastUpdate": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"),
            "data": data}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_file = Path(self.tmp.name) / "state.json"
        self.cfg = make_cfg(self.state_file)
        self.p = mock.patch.object(lf.time, "sleep", lambda s: None)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def write_state(self, **kw):
        st = {"mode": "proxy", "cf_ips": [], "blocked_streak": 0, "clear_streak": 0}
        st.update(kw)
        self.state_file.write_text(json.dumps(st))

    def state(self):
        return json.loads(self.state_file.read_text())

    def run_pass(self, fake, probe=None, h=None, view=("188.114.96.1",), dry_run=False, dns=None):
        with mock.patch.object(lf, "checkhost_spain_probe", lambda cfg, url: probe), \
             mock.patch.object(lf, "fetch_blocklist", return_value=h if h is not None else blocklist(),
                               side_effect=h if isinstance(h, Exception) else None), \
             mock.patch.object(lf, "spanish_view_ips", lambda cfg: list(view)), \
             mock.patch.object(lf, "es_nodes", return_value=["a", "b"] if dns else []), \
             mock.patch.object(lf, "get_json", side_effect=dns):
            buf = io.StringIO()
            with redirect_stdout(buf):
                lf.run_pass(self.cfg, fake, dry_run=dry_run)
        return buf.getvalue()


class TestConfig(unittest.TestCase):
    def test_example_config_loads_and_is_valid_with_token(self):
        with mock.patch.dict("os.environ", {"CF_API_TOKEN": "x"}):
            cfg = lf.load_config(HERE / "config.example.toml")
        self.assertEqual(lf.config_errors(cfg), [])
        self.assertIn("www.example.com", cfg.hostnames())

    def test_missing_token_is_reported(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            cfg = lf.load_config(HERE / "config.example.toml")
        self.assertTrue(any("token" in e for e in lf.config_errors(cfg)))

    def test_token_file(self):
        with tempfile.TemporaryDirectory() as d:
            tok = Path(d) / "cf.env"
            tok.write_text("CF_API_TOKEN=abc\n")
            conf = Path(d) / "c.toml"
            conf.write_text((HERE / "config.example.toml").read_text().replace(
                'token_file = "/etc/cloudflare-block-failover/cloudflare.env"',
                f'token_file = "{tok}"'))
            with mock.patch.dict("os.environ", {}, clear=True):
                self.assertEqual(lf.load_config(conf).token, "abc")

    def test_missing_config_file_exits_2(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(lf.main(["--config", "/nonexistent.toml"]), 2)


class TestParseCheckhost(unittest.TestCase):
    def test_success_is_ok(self):
        self.assertEqual(lf.parse_checkhost_http(OK_NODE), (True, "OK 200"))

    def test_failure(self):
        self.assertEqual(lf.parse_checkhost_http(FAIL_NODE), (False, "Connection timed out"))

    def test_error_dict_does_not_crash(self):
        self.assertEqual(lf.parse_checkhost_http(ERR_NODE), (False, "Connect timeout"))

    def test_pending(self):
        self.assertIsNone(lf.parse_checkhost_http(None))
        self.assertIsNone(lf.parse_checkhost_http([]))

    def test_tally(self):
        self.assertEqual(lf.tally_checkhost(["a", "b"], {"a": OK_NODE, "b": OK_NODE})[:2], (2, 0))
        ok, fail, d = lf.tally_checkhost(["a", "b"], {"a": ERR_NODE, "b": OK_NODE})
        self.assertEqual((ok, fail, d["a"]), (1, 1, "Connect timeout"))
        self.assertIsNone(lf.tally_checkhost(["a", "b"], {"a": OK_NODE, "b": None}))


class TestFindRecord(unittest.TestCase):
    def test_apex_with_caa_returns_cname(self):
        self.assertEqual(FakeCF(zone_records()).find_record("example.org", "@")["type"], "CNAME")

    def test_apex_in_direct_returns_a(self):
        self.assertEqual(FakeCF(zone_records("direct")).find_record("example.net", "@")["type"], "A")

    def test_ambiguous_raises(self):
        recs = zone_records()
        recs.append({"id": "dup", "name": "example.org", "type": "A",
                     "content": "198.51.100.1", "proxied": False})
        with self.assertRaises(RuntimeError):
            FakeCF(recs).find_record("example.org", "@")

    def test_missing_returns_none(self):
        self.assertIsNone(FakeCF([]).find_record("example.com", "app"))


class TestSync(unittest.TestCase):
    def sync(self, cf, mode, **kw):
        with redirect_stdout(io.StringIO()):
            return lf.sync_records(CFG, cf, mode, **kw)

    def test_to_direct_only_touches_a_cname(self):
        recs = zone_records()
        before = [copy.deepcopy(r) for r in recs if r["type"] not in ("A", "CNAME")]
        cf = FakeCF(recs)
        res = self.sync(cf, "direct")
        self.assertEqual(res["failed"], [])
        self.assertEqual(len(res["changed"]), len(CFG.hostnames()))
        self.assertEqual(before, [r for r in recs if r["type"] not in ("A", "CNAME")])

    def test_roundtrip(self):
        recs = zone_records()
        cf = FakeCF(recs)
        self.sync(cf, "direct")
        self.assertEqual(self.sync(cf, "proxy")["failed"], [])
        self.assertEqual(recs, zone_records())

    def test_idempotent(self):
        cf = FakeCF(zone_records("direct"))
        self.assertEqual((self.sync(cf, "direct")["changed"], cf.puts), ([], []))

    def test_precheck_blocks_all_writes(self):
        cf = FakeCF([r for r in zone_records() if r["name"] != "www.example.net"])
        with self.assertRaises(RuntimeError):
            self.sync(cf, "direct")
        self.assertEqual(cf.puts, [])

    def test_partial_failure_continues(self):
        res = self.sync(FakeCF(zone_records(), fail_on={"example.org"}), "direct")
        self.assertEqual(res["failed"], ["example.org"])
        self.assertIn("example.net", res["changed"])

    def test_dry_run_writes_nothing(self):
        cf = FakeCF(zone_records(partial_direct={"app.example.com"}))
        self.assertEqual(self.sync(cf, "proxy", dry_run=True)["changed"], ["app.example.com"])
        self.assertEqual(cf.puts, [])


class TestSnapshot(unittest.TestCase):
    def test_uses_blocked_cf_ips(self):
        snap = lf.snapshot_ips(CFG, blocklist(["188.114.97.5"], other=["198.51.100.9"]), lambda: [])
        self.assertEqual(snap, ["188.114.97.5"])

    def test_fallback_excludes_own_ips(self):
        self.assertEqual(lf.snapshot_ips(CFG, blocklist(), lambda: [TARGET, "203.0.113.11"]), [])

    def test_fallback_keeps_cf_view(self):
        self.assertEqual(lf.snapshot_ips(CFG, None, lambda: ["188.114.96.1", TARGET]),
                         ["188.114.96.1"])

    def test_empty_snapshot_means_any_cf(self):
        self.assertEqual(lf.blocked_isps(CFG, [], blocklist(["104.21.1.1"])), {"movistar"})
        self.assertEqual(lf.blocked_isps(CFG, [], blocklist(other=["198.51.100.9"])), set())


class TestPass(Base):
    @staticmethod
    def dns_answers(answers):
        def lookup(url, timeout):
            parts = urlsplit(url)
            if parts.path == "/check-dns":
                host = parse_qs(parts.query)["host"][0]
                if host == "app.example.com":
                    raise TimeoutError("DNS timeout")
                return {"request_id": host}
            host = parts.path.rsplit("/", 1)[1]
            return {"a": [{"A": ["188.114.96.2"]}], "b": [answers.get(host, {})]}
        return lookup

    def test_listed_aaaa_switches_even_with_healthy_probe(self):
        self.write_state()
        fake = FakeCF(zone_records())
        blocked = "2a06:98c1:3120::5"
        dns = self.dns_answers({"mcp.example.com": {"AAAA": ["2a06:98c1:3120:0:0:0:0:5"]}})
        out = self.run_pass(fake, probe=(2, 0, {}), h=blocklist([blocked, "104.21.1.1"]), dns=dns)
        self.assertEqual(fake.records, zone_records("direct"))
        self.assertEqual(self.state()["cf_ips"], [blocked])
        self.assertIn("mcp.example.com", out)

    def test_stale_or_unrelated_listing_does_not_switch(self):
        ip = "188.114.96.1"
        dns = self.dns_answers({"api.example.com": {"A": [ip]}})
        stale = blocklist([ip])
        stale["lastUpdate"] = (datetime.now(timezone.utc) - timedelta(minutes=30)).strftime(
            "%Y-%m-%d %H:%M:%SZ")
        for feed in (stale, blocklist(["104.21.1.1"])):
            with self.subTest(feed=feed):
                self.write_state()
                fake = FakeCF(zone_records())
                self.run_pass(fake, probe=(2, 0, {}), h=feed, dns=dns)
                self.assertEqual(self.state()["mode"], "proxy")
                self.assertEqual(fake.puts, [])

    def test_listing_outage_falls_back_to_probe(self):
        self.write_state(blocked_streak=1)
        self.run_pass(FakeCF(zone_records()), probe=(0, 2, {}), h=TimeoutError("timeout"))
        self.assertEqual(self.state()["mode"], "direct")

    def test_healthy_probe_does_not_switch(self):
        self.write_state(blocked_streak=1)
        fake = FakeCF(zone_records())
        out = self.run_pass(fake, probe=lf.tally_checkhost(["a", "b"], {"a": OK_NODE, "b": OK_NODE}))
        self.assertEqual(fake.puts, [])
        self.assertEqual((self.state()["mode"], self.state()["blocked_streak"]), ("proxy", 0))
        self.assertIn("Sonda sana", out)

    def test_half_switched_dns_is_reconciled(self):
        names = {lf.fqdn_of("example.com", n) for n in RECORDS["example.com"]}
        recs = zone_records(partial_direct=names)
        self.write_state()
        fake = FakeCF(recs)
        self.run_pass(fake, probe=(2, 0, {}))
        self.assertEqual(recs, zone_records())
        self.assertEqual(len(fake.puts), len(names))

    def test_block_switches_everything_and_saves_state(self):
        self.write_state(blocked_streak=1)
        recs = zone_records()
        out = self.run_pass(FakeCF(recs), probe=(0, 2, {}), h=blocklist(["188.114.97.5"]))
        self.assertEqual((self.state()["mode"], self.state()["cf_ips"]), ("direct", ["188.114.97.5"]))
        self.assertEqual(recs, zone_records("direct"))
        self.assertIn("CONMUTANDO A DIRECTO", out)

    def test_failed_record_is_retried_next_pass(self):
        self.write_state(blocked_streak=1)
        fake = FakeCF(zone_records(), fail_on={"www.example.org"})
        self.run_pass(fake, probe=(0, 2, {}), h=blocklist(["188.114.97.5"]))
        self.assertEqual(self.state()["mode"], "direct")
        fake.fail_on.clear()
        self.run_pass(fake, h=blocklist(["188.114.97.5"]))
        self.assertEqual(fake.records, zone_records("direct"))

    def test_precheck_failure_keeps_mode(self):
        self.write_state(blocked_streak=1)
        fake = FakeCF([r for r in zone_records() if r["name"] != "www.example.net"])
        out = self.run_pass(fake, probe=(0, 2, {}), h=blocklist(["188.114.97.5"]))
        self.assertEqual((fake.puts, self.state()["mode"]), ([], "proxy"))
        self.assertIn("no encontrado", out)

    def test_return_to_proxy_after_two_clear_reads(self):
        self.write_state(mode="direct", cf_ips=["188.114.97.5"])
        recs = zone_records("direct")
        fake = FakeCF(recs)
        self.run_pass(fake, h=blocklist())
        self.assertEqual((self.state()["mode"], fake.puts), ("direct", []))
        out = self.run_pass(fake, h=blocklist())
        self.assertIn("VOLVIENDO AL PROXY", out)
        self.assertEqual(recs, zone_records())

    def test_empty_snapshot_waits_for_global_clear(self):
        self.write_state(mode="direct", cf_ips=[])
        fake = FakeCF(zone_records("direct"))
        for _ in range(3):
            self.run_pass(fake, h=blocklist(["104.21.1.1"]))
        self.assertEqual((self.state()["mode"], self.state()["clear_streak"]), ("direct", 0))

    def test_dry_run_saves_nothing(self):
        self.write_state(blocked_streak=1)
        before = self.state_file.read_text()
        fake = FakeCF(zone_records())
        out = self.run_pass(fake, probe=(0, 2, {}), h=blocklist(["188.114.97.5"]), dry_run=True)
        self.assertEqual((fake.puts, self.state_file.read_text()), ([], before))
        self.assertIn("[dry-run]", out)


class TestCheck(Base):
    def test_check_reports_modes(self):
        recs = zone_records(partial_direct={"app.example.com"})
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = lf.run_check(self.cfg, FakeCF(recs))
        self.assertEqual(rc, 0)
        self.assertIn("app.example.com: A 203.0.113.10 proxied=False → directo", buf.getvalue())

    def test_check_flags_missing_record(self):
        with redirect_stdout(io.StringIO()):
            rc = lf.run_check(self.cfg, FakeCF([r for r in zone_records() if r["name"] != "api.example.com"]))
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
