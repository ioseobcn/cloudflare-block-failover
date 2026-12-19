#!/usr/bin/env python3
"""cloudflare-block-failover: saca tus webs de las IP de Cloudflare bloqueadas
durante los partidos de LaLiga y las devuelve al proxy cuando acaba el bloqueo.

Cada pasada (cron cada 5 minutos):

  MODO PROXY (normal): resuelve tus hostnames desde nodos españoles y los cruza
  con el listado público de IP bloqueadas de hayahora.futbol. Si alguna de las
  IP que recibe España está bloqueada en una operadora vigilada, pasa los
  registros a «directo»: A <tu IP propia>, sin proxy (nube gris).
  Si el listado no está disponible, una sonda HTTP desde nodos españoles de
  check-host.net también puede activar el cambio (dos rondas seguidas con
  mayoría de fallos).

  MODO DIRECTO: vigila en el listado las IP de Cloudflare que estaban
  bloqueadas al conmutar. Cuando llevan dos lecturas seguidas libres, devuelve
  los registros al proxy.

Solo toca los registros A/CNAME de los nombres que pongas en la configuración
(nunca CAA, MX ni TXT). Antes de escribir comprueba que todos existen; si falta
alguno no cambia nada. Cada pasada reconcilia el DNS con el modo guardado.

Uso:
    failover.py --config config.toml --check     # valida config y acceso a Cloudflare (solo lectura)
    failover.py --config config.toml --dry-run   # dice qué haría, sin escribir DNS ni estado
    failover.py --config config.toml             # pasada real (para cron)

Requisitos: Python 3.11+ sin dependencias externas. Licencia MIT.
"""

import argparse
import json
import os
import socket
import sys
import time
import tomllib
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from ipaddress import ip_address
from pathlib import Path

VERSION = "1.0.0"
CF_API = "https://api.cloudflare.com/client/v4"
SWITCHABLE_TYPES = ("A", "CNAME")
DEFAULT_CONFIG = "/etc/cloudflare-block-failover/config.toml"
DEFAULT_ISPS = ["movistar", "masmovil", "masorange", "orange", "vodafone", "digi"]


# ── Configuración ──────────────────────────────────────────────────────────

@dataclass
class Config:
    target_ip: str
    probe_host: str
    records: dict
    proxy_type: str
    proxy_content: str
    token: str = ""
    own_ip_prefixes: list = field(default_factory=list)
    state_file: Path = Path("/var/lib/cloudflare-block-failover/state.json")
    direct_ttl: int = 300
    watched_isps: set = field(default_factory=lambda: set(DEFAULT_ISPS))
    required_consecutive: int = 2
    max_blocklist_age_seconds: int = 900
    es_nodes_max: int = 4
    ecs_subnet: str = "80.58.0.0/16"  # rango público de Movistar, para ver lo que ve España
    blocklist_url: str = "https://hayahora.futbol/estado/data.json"
    checkhost_api: str = "https://check-host.net"

    def hostnames(self) -> list:
        return [fqdn_of(z, n) for z, names in self.records.items() for n in names]


def read_kv_file(path: Path) -> dict:
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_config(path: Path) -> Config:
    raw = tomllib.loads(path.read_text())
    token = os.environ.get("CF_API_TOKEN", "")
    if not token and raw.get("token_file"):
        token = read_kv_file(Path(raw["token_file"])).get("CF_API_TOKEN", "")
    proxy = raw.get("proxy_record") or {}
    det = raw.get("detection") or {}
    records = raw.get("records") or {}
    cfg = Config(
        target_ip=raw.get("target_ip", ""),
        probe_host=raw.get("probe_host", ""),
        records={z: list(n) for z, n in records.items()},
        proxy_type=proxy.get("type", "").upper(),
        proxy_content=proxy.get("content", ""),
        token=token,
        own_ip_prefixes=list(raw.get("own_ip_prefixes") or []),
        state_file=Path(raw.get("state_file", Config.state_file)),
        direct_ttl=int((raw.get("direct_record") or {}).get("ttl", 300)),
        watched_isps={s.lower() for s in det.get("watched_isps", DEFAULT_ISPS)},
        required_consecutive=int(det.get("required_consecutive", 2)),
        max_blocklist_age_seconds=int(det.get("max_blocklist_age_seconds", 900)),
        es_nodes_max=int(det.get("es_nodes_max", 4)),
        ecs_subnet=det.get("ecs_subnet", Config.ecs_subnet),
        blocklist_url=det.get("blocklist_url", Config.blocklist_url),
        checkhost_api=det.get("checkhost_api", Config.checkhost_api),
    )
    return cfg


def config_errors(cfg: Config) -> list:
    errs = []
    try:
        ip_address(cfg.target_ip)
    except ValueError:
        errs.append("target_ip no es una IP válida")
    if not cfg.probe_host:
        errs.append("falta probe_host")
    if not cfg.records or not any(cfg.records.values()):
        errs.append("[records] está vacío")
    if cfg.proxy_type not in SWITCHABLE_TYPES or not cfg.proxy_content:
        errs.append("[proxy_record] necesita type (A o CNAME) y content")
    if not cfg.token:
        errs.append("falta el token: variable CF_API_TOKEN o token_file con CF_API_TOKEN=...")
    return errs


# ── Utilidades ─────────────────────────────────────────────────────────────

def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S}Z] {msg}", flush=True)


def fqdn_of(zone: str, name: str) -> str:
    return zone if name == "@" else f"{name}.{zone}"


def load_state(cfg: Config) -> dict:
    if cfg.state_file.exists():
        try:
            return json.loads(cfg.state_file.read_text())
        except Exception:
            pass
    return {"mode": "proxy", "cf_ips": [], "blocked_streak": 0, "clear_streak": 0}


def save_state(cfg: Config, state: dict) -> None:
    cfg.state_file.parent.mkdir(parents=True, exist_ok=True)
    cfg.state_file.write_text(json.dumps(state, indent=2))


def get_json(url: str, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers={
        "User-Agent": f"cloudflare-block-failover/{VERSION}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def spanish_view_ips(cfg: Config) -> list:
    """IP que España recibe ahora mismo para probe_host (DoH con subred española)."""
    try:
        d = get_json(f"https://dns.google/resolve?name={cfg.probe_host}&type=A"
                     f"&edns_client_subnet={cfg.ecs_subnet}", timeout=20)
        ips = sorted({a["data"] for a in d.get("Answer", []) if a.get("type") == 1})
        if ips:
            return ips
    except Exception:
        pass
    return sorted({ai[4][0] for ai in socket.getaddrinfo(cfg.probe_host, 443, socket.AF_INET)})


# ── Sonda desde España (check-host.net) ────────────────────────────────────

def es_nodes(cfg: Config) -> list:
    d = get_json(f"{cfg.checkhost_api}/nodes/hosts")
    nodes = [k for k, v in (d.get("nodes") or {}).items()
             if (v.get("location") or [""])[0] == "es"]
    return nodes[:cfg.es_nodes_max]


def checkhost_spain_probe(cfg: Config, url: str):
    """HTTP-check desde nodos españoles. (ok, fail, detalle) o None si no hay datos."""
    nodes = es_nodes(cfg)
    if len(nodes) < 2:
        return None
    qs = "&".join(f"node={n}" for n in nodes)
    d = get_json(f"{cfg.checkhost_api}/check-http?host={url}&{qs}")
    rid = d.get("request_id")
    if not rid:
        return None
    result = {}
    for _ in range(10):  # ~40 s máx.
        time.sleep(4)
        result = get_json(f"{cfg.checkhost_api}/check-result/{rid}")
        if sum(1 for n in nodes if result.get(n)) >= 2:
            break
    return tally_checkhost(nodes, result)


def parse_checkhost_http(r):
    """Resultado de check-http de un nodo.

      éxito  → [[1, 0.16, "OK", "200", "<ip>"]]
      fallo  → [[0, 0.02, "No such device or address", None, None]]
      error  → [None, {"message": "Connect timeout"}]
      aún sin resultado → None / []
    Devuelve (True|False, texto) o None.
    """
    if not r:
        return None
    first = r[0]
    if isinstance(first, list) and first:
        if first[0] == 1:
            return True, f"OK {first[3] if len(first) > 3 else ''}".strip()
        msg = first[2] if len(first) > 2 else first[0]
        return False, str(msg)[:60]
    for extra in r[1:]:
        if isinstance(extra, dict) and extra.get("message"):
            return False, str(extra["message"])[:60]
    return False, "respuesta no reconocida"


def tally_checkhost(nodes: list, result: dict):
    ok = fail = 0
    detail = {}
    for n in nodes:
        parsed = parse_checkhost_http(result.get(n))
        if parsed is None:
            detail[n] = "sin resultado"
            continue
        good, text = parsed
        ok += good
        fail += (not good)
        detail[n] = text
    if ok + fail < 2:
        return None
    return ok, fail, detail


# ── Listado de bloqueos (hayahora.futbol) ──────────────────────────────────

def fetch_blocklist(cfg: Config) -> dict:
    return get_json(cfg.blocklist_url)


def is_cloudflare(entry: dict) -> bool:
    return "cloudflare" in (entry.get("description") or "").lower()


def blocked_cf_ips(cfg: Config, data: dict) -> list:
    """IP de Cloudflare bloqueadas AHORA en alguna operadora vigilada."""
    return sorted({e["ip"] for e in data.get("data", [])
                   if is_cloudflare(e)
                   and (e.get("stateChanges") or [{}])[-1].get("state") is True
                   and (e.get("isp") or "").lower() in cfg.watched_isps})


def spanish_dns_addresses(cfg: Config, host: str, nodes: list) -> set:
    qs = "&".join(f"node={node}" for node in nodes)
    try:
        response = get_json(f"{cfg.checkhost_api}/check-dns?host={host}&{qs}", timeout=6)
        request_id = response["request_id"]
        result = {}
        for _ in range(3):
            time.sleep(2)
            result = get_json(f"{cfg.checkhost_api}/check-result/{request_id}", timeout=6)
            if all(result.get(node) is not None for node in nodes):
                break
        return {ip_address(ip) for node in nodes for answer in result.get(node) or []
                if isinstance(answer, dict)
                for rtype in ("A", "AAAA") for ip in answer.get(rtype, [])}
    except (OSError, ValueError, TypeError, KeyError) as e:
        log(f"DNS desde España {host}: {e}")
        return set()


def listed_domain_blocks(cfg: Config, data: dict) -> dict:
    """{hostname: {ip bloqueada,…}} cruzando A/AAAA vistos desde España con el listado."""
    try:
        updated = datetime.strptime(data["lastUpdate"], "%Y-%m-%d %H:%M:%SZ")
    except (KeyError, TypeError, ValueError):
        return {}
    age = (datetime.now(timezone.utc) - updated.replace(tzinfo=timezone.utc)).total_seconds()
    if not 0 <= age <= cfg.max_blocklist_age_seconds:
        log(f"Listado de bloqueos fuera de vigencia ({age:.0f} s); no se usa.")
        return {}
    blocked = {ip_address(ip): ip for ip in blocked_cf_ips(cfg, data)}
    if not blocked:
        return {}
    nodes = es_nodes(cfg)
    if not nodes:
        return {}
    hosts = cfg.hostnames()
    found = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = pool.map(lambda h: spanish_dns_addresses(cfg, h, nodes), hosts)
        for host, addresses in zip(hosts, results):
            hits = addresses & blocked.keys()
            if hits:
                found.setdefault(host, set()).update(blocked[ip] for ip in hits)
    return found


def blocked_isps(cfg: Config, ips: list, data: dict) -> set:
    """Operadoras vigiladas donde alguna de `ips` sigue bloqueada.
    Con `ips` vacío se mira cualquier IP de Cloudflare."""
    hit = set()
    for entry in data.get("data", []):
        if ips:
            if entry.get("ip") not in ips:
                continue
        elif not is_cloudflare(entry):
            continue
        isp = (entry.get("isp") or "").lower()
        if isp not in cfg.watched_isps:
            continue
        changes = entry.get("stateChanges") or []
        if changes and changes[-1].get("state") is True:
            hit.add(isp)
    return hit


# ── API de Cloudflare ──────────────────────────────────────────────────────

class CF:
    def __init__(self, token: str):
        self.token = token
        self._zone_ids = {}

    def _req(self, method: str, path: str, body=None):
        req = urllib.request.Request(
            f"{CF_API}{path}", method=method,
            headers={"Authorization": f"Bearer {self.token}",
                     "Content-Type": "application/json"},
            data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(req, timeout=30) as r:
            payload = json.loads(r.read())
        if not payload.get("success"):
            raise RuntimeError(f"Error de la API de Cloudflare en {path}: {payload.get('errors')}")
        return payload.get("result")

    def zone_id(self, zone: str) -> str:
        if zone not in self._zone_ids:
            res = self._req("GET", f"/zones?name={zone}&status=active")
            if not res:
                raise RuntimeError(f"Zona no encontrada o sin acceso: {zone}")
            self._zone_ids[zone] = res[0]["id"]
        return self._zone_ids[zone]

    def find_record(self, zone: str, name: str):
        """El único registro A o CNAME del nombre (nunca CAA/MX/TXT). Más de uno → error."""
        fqdn = fqdn_of(zone, name)
        res = self._req("GET", f"/zones/{self.zone_id(zone)}/dns_records?name={fqdn}") or []
        cands = [r for r in res if r.get("type") in SWITCHABLE_TYPES]
        if len(cands) > 1:
            raise RuntimeError(f"{fqdn}: {len(cands)} registros A/CNAME; no se toca")
        return cands[0] if cands else None

    def put_record(self, zone: str, rec_id: str, body: dict) -> None:
        self._req("PUT", f"/zones/{self.zone_id(zone)}/dns_records/{rec_id}", body)


def desired_body(cfg: Config, mode: str, fqdn: str) -> dict:
    if mode == "direct":
        return {"type": "A", "name": fqdn, "content": cfg.target_ip,
                "proxied": False, "ttl": cfg.direct_ttl}
    return {"type": cfg.proxy_type, "name": fqdn, "content": cfg.proxy_content,
            "proxied": True, "ttl": 1}


def record_matches(rec: dict, body: dict) -> bool:
    return (rec.get("type") == body["type"]
            and rec.get("content") == body["content"]
            and bool(rec.get("proxied")) == body["proxied"])


def sync_records(cfg: Config, cf: CF, mode: str, dry_run: bool = False) -> dict:
    """Deja todos los registros como manda `mode`.

    1) Lee y valida TODOS; si alguno falla, error ANTES de escribir nada.
    2) Escribe solo los que no coinciden; un fallo no detiene el resto.
    """
    plan = []
    for zone, names in cfg.records.items():
        for name in names:
            fqdn = fqdn_of(zone, name)
            rec = cf.find_record(zone, name)
            if not rec:
                raise RuntimeError(f"Registro A/CNAME no encontrado: {fqdn}")
            plan.append((zone, fqdn, rec, desired_body(cfg, mode, fqdn)))

    out = {"changed": [], "failed": [], "ok": 0}
    for zone, fqdn, rec, body in plan:
        if record_matches(rec, body):
            out["ok"] += 1
            continue
        if dry_run:
            log(f"  [dry-run] {fqdn}: {rec['type']} {rec['content']} → "
                f"{body['type']} {body['content']} (proxied={body['proxied']})")
            out["changed"].append(fqdn)
            continue
        try:
            cf.put_record(zone, rec["id"], body)
            log(f"  {fqdn} → {body['type']} {body['content']} (proxied={body['proxied']})")
            out["changed"].append(fqdn)
        except Exception as e:  # sigue con el resto; la próxima pasada reintenta
            log(f"  {fqdn}: ERROR al escribir ({e})")
            out["failed"].append(fqdn)
    return out


def is_own_ip(cfg: Config, ip: str) -> bool:
    return ip == cfg.target_ip or any(ip.startswith(p) for p in cfg.own_ip_prefixes)


def snapshot_ips(cfg: Config, blocklist, fallback) -> list:
    """IP de Cloudflare que se vigilarán para volver: las bloqueadas según el
    listado o, si no hay, la vista DNS española sin tus IP propias."""
    snap = blocked_cf_ips(cfg, blocklist) if blocklist else []
    if snap:
        return snap
    try:
        view = fallback()
    except Exception:
        view = []
    return sorted(ip for ip in view if not is_own_ip(cfg, ip))


# ── Comandos ───────────────────────────────────────────────────────────────

def run_check(cfg: Config, cf: CF) -> int:
    """Solo lectura: valida la configuración y que cada registro existe y es conmutable."""
    errs = config_errors(cfg)
    if errs:
        for e in errs:
            log(f"CONFIG: {e}")
        return 2
    bad = 0
    for zone, names in cfg.records.items():
        for name in names:
            fqdn = fqdn_of(zone, name)
            try:
                rec = cf.find_record(zone, name)
            except Exception as e:
                log(f"  {fqdn}: {e}")
                bad += 1
                continue
            if not rec:
                log(f"  {fqdn}: no hay registro A ni CNAME")
                bad += 1
                continue
            mode = ("proxy" if record_matches(rec, desired_body(cfg, "proxy", fqdn)) else
                    "directo" if record_matches(rec, desired_body(cfg, "direct", fqdn)) else
                    "NI PROXY NI DIRECTO (revisa [proxy_record])")
            log(f"  {fqdn}: {rec['type']} {rec['content']} proxied={rec.get('proxied')} → {mode}")
    state = load_state(cfg)
    log(f"Estado guardado: modo={state.get('mode')}  ({cfg.state_file})")
    log("Todo correcto." if not bad else f"{bad} registro(s) con problemas.")
    return 0 if not bad else 1


def run_pass(cfg: Config, cf: CF, dry_run: bool = False) -> int:
    state = load_state(cfg)
    mode = state.get("mode", "proxy")
    if dry_run:
        log(f"[dry-run] estado actual: modo={mode} blocked={state.get('blocked_streak')} "
            f"clear={state.get('clear_streak')} cf_ips={len(state.get('cf_ips') or [])}")
    try:
        new_mode = mode
        if mode == "proxy":
            blocklist, found = None, {}
            try:
                blocklist = fetch_blocklist(cfg)
                found = listed_domain_blocks(cfg, blocklist)
            except (OSError, ValueError, TypeError, KeyError) as e:
                log(f"Listado de bloqueos no disponible ({e}); se usa la sonda HTTP.")

            if found:
                log(f"IP bloqueada en tus dominios: "
                    f"{ {h: sorted(ips) for h, ips in found.items()} }")
                new_mode = "direct"
            else:
                probe = checkhost_spain_probe(cfg, f"https://{cfg.probe_host}")
                if probe is None:
                    log("Sonda sin datos suficientes; sin cambio de modo.")
                else:
                    ok, fail, detail = probe
                    if fail > ok:
                        state["blocked_streak"] = state.get("blocked_streak", 0) + 1
                        state["clear_streak"] = 0
                        log(f"España NO llega a {cfg.probe_host} (ok={ok} fail={fail} {detail}) "
                            f"({state['blocked_streak']}/{cfg.required_consecutive})")
                        if state["blocked_streak"] >= cfg.required_consecutive:
                            new_mode = "direct"
                    else:
                        if state.get("blocked_streak"):
                            log(f"Sonda sana de nuevo (ok={ok} fail={fail}); contador a cero.")
                        state["blocked_streak"] = 0

            if new_mode == "direct":
                snap = (sorted(set().union(*found.values())) if found else
                        snapshot_ips(cfg, blocklist, lambda: spanish_view_ips(cfg)))
                log(f"CONMUTANDO A DIRECTO… (IP vigiladas para volver: "
                    f"{snap or 'ninguna: se esperará a cero IP de Cloudflare bloqueadas'})")
                state["pending_cf_ips"] = snap

        else:  # directo: la vuelta se decide con el listado sobre las IP guardadas
            ips = state.get("cf_ips") or []
            hit = blocked_isps(cfg, ips, fetch_blocklist(cfg))
            label = ips if ips else "cualquier IP de Cloudflare"
            if hit:
                state["clear_streak"] = 0
                log(f"Bloqueo sigue para {label} en {sorted(hit)}; directo continúa.")
            else:
                state["clear_streak"] = state.get("clear_streak", 0) + 1
                log(f"Bloqueo levantado para {label} "
                    f"({state['clear_streak']}/{cfg.required_consecutive} para volver al proxy)")
                if state["clear_streak"] >= cfg.required_consecutive:
                    log("VOLVIENDO AL PROXY DE CLOUDFLARE…")
                    new_mode = "proxy"

        res = sync_records(cfg, cf, new_mode, dry_run)
        if new_mode != mode:
            state["mode"] = new_mode
            state["blocked_streak"] = 0
            state["clear_streak"] = 0
            if new_mode == "direct":
                state["cf_ips"] = state.get("pending_cf_ips") or []
        state.pop("pending_cf_ips", None)
        if res["changed"] or res["failed"] or new_mode != mode:
            log(f"Registros en modo {new_mode}: {res['ok']} ya bien, "
                f"{len(res['changed'])} {'a cambiar' if dry_run else 'cambiados'}, "
                f"{len(res['failed'])} con error {res['failed'] or ''}".rstrip())

    except Exception as e:  # a prueba de fallos: ante la duda, no cambia de modo
        state.pop("pending_cf_ips", None)
        log(f"Error ({e}); sin cambio de modo.")

    if dry_run:
        log(f"[dry-run] estado que se guardaría: modo={state.get('mode')} "
            f"blocked={state.get('blocked_streak')} clear={state.get('clear_streak')} "
            f"cf_ips={state.get('cf_ips')}")
    else:
        save_state(cfg, state)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", default=os.environ.get("FAILOVER_CONFIG", DEFAULT_CONFIG))
    ap.add_argument("--check", action="store_true", help="valida config y registros (solo lectura)")
    ap.add_argument("--dry-run", action="store_true", help="dice qué haría sin escribir nada")
    ap.add_argument("--version", action="version", version=VERSION)
    args = ap.parse_args(argv)

    path = Path(args.config)
    if not path.exists():
        log(f"No existe la configuración {path}. Copia config.example.toml y edítala.")
        return 2
    cfg = load_config(path)
    cf = CF(cfg.token)
    if args.check:
        return run_check(cfg, cf)
    errs = config_errors(cfg)
    if errs:
        log("Desactivado, configuración incompleta: " + "; ".join(errs) + ". Sin cambios.")
        return 0
    return run_pass(cfg, cf, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
