#!/usr/bin/env python3
"""Barrera contra fugas: falla si algo del repo parece un dato real.

Dos capas:
  1. Allowlist (siempre): cualquier dominio, IP, correo o UUID que no sea de
     documentación (RFC 2606 / RFC 5737) ni de un servicio público conocido.
  2. Denylist privada (opcional): un fichero FUERA del repo con tus términos
     reales (dominios, IP, nombres…), uno por línea. Ruta en PRIVATE_TERMS_FILE
     o ~/.config/cloudflare-block-failover/private-terms.txt.

Revisa los ficheros que git va a publicar (o todos si aún no hay git) y, con
--history, también todos los commits.

    python3 scripts/check-no-private.py [--history]
"""

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SELF = Path(__file__).resolve()

ALLOWED_DOMAINS = {
    "example.com", "example.org", "example.net", "example",
    "hayahora.futbol", "check-host.net", "api.cloudflare.com", "cloudflare.com",
    "dns.google", "github.com", "letsencrypt.org", "cfargotunnel.com",
    "claude.com", "anthropic.com",
    "theconversation.com", "iusport.com", "boe.es", "w3.org",
}
ALLOWED_IP_PREFIXES = (
    "203.0.113.", "198.51.100.", "192.0.2.",      # documentación (RFC 5737)
    "127.0.0.1", "0.0.0.0",
    "188.114.96.", "188.114.97.", "104.21.",      # anycast pública de Cloudflare (ejemplos)
    "80.58.0.0",                                   # subred ECS pública de Movistar
    "2a06:98c1:",                                  # IPv6 pública de Cloudflare (pruebas)
)
ALLOWED_UUID = "00000000-0000-0000-0000-000000000000"
# Líneas de autoría pública: fichero → prefijo de la única línea permitida.
PUBLIC_IDENTITY_LINES = {"LICENSE": "Copyright (c)", "README.md": "Creado por "}

DOMAIN_RE = re.compile(r"\b((?:[a-z0-9-]+\.)+(?:com|net|org|io|es|tech|ovh|cat|eu|dev|app|ai|futbol|google|me|co))\b", re.I)
IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
EMAIL_RE = re.compile(r"\b[\w.+-]+@([\w-]+(?:\.[\w-]+)+)\b")
UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
SECRET_RE = re.compile(r"(?:CF_API_TOKEN|api_key|token|secret|password)\s*[=:]\s*['\"]?([A-Za-z0-9_\-]{20,})", re.I)
TAILNET_RE = re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")
HOME_PATH_RE = re.compile(r"/(?:Users|home|Volumes)/[\w.-]+")


def domain_ok(d: str) -> bool:
    d = d.lower().rstrip(".")
    return any(d == a or d.endswith("." + a) for a in ALLOWED_DOMAINS)


def private_terms() -> list:
    path = Path(os.environ.get("PRIVATE_TERMS_FILE",
                               Path.home() / ".config/cloudflare-block-failover/private-terms.txt"))
    if not path.exists():
        return []
    try:
        path.resolve().relative_to(ROOT)
        sys.exit(f"ERROR: la denylist privada está dentro del repo ({path}). Sácala.")
    except ValueError:
        pass
    return [t.strip().lower() for t in path.read_text().splitlines()
            if t.strip() and not t.startswith("#")]


def scan_text(name: str, text: str, terms: list) -> list:
    hits = []
    # La autoría es pública a propósito: solo estas líneas exactas quedan fuera del escaneo.
    for fname, prefix in PUBLIC_IDENTITY_LINES.items():
        if name == fname or name.endswith(":" + fname):
            text = "\n".join(l for l in text.splitlines() if not l.startswith(prefix))
    low = text.lower()
    for t in terms:
        if t in low:
            hits.append(f"{name}: término privado (denylist) «{t[:3]}…»")
    for m in DOMAIN_RE.finditer(text):
        if not domain_ok(m.group(1)):
            hits.append(f"{name}: dominio no permitido {m.group(1)}")
    for m in EMAIL_RE.finditer(text):
        if not domain_ok(m.group(1)):
            hits.append(f"{name}: correo no permitido {m.group(0)}")
    for m in IPV4_RE.finditer(text):
        if not m.group(0).startswith(ALLOWED_IP_PREFIXES):
            hits.append(f"{name}: IP no permitida {m.group(0)}")
    for m in TAILNET_RE.finditer(text):
        hits.append(f"{name}: IP de tailnet {m.group(0)}")
    for m in UUID_RE.finditer(text):
        if m.group(0) != ALLOWED_UUID:
            hits.append(f"{name}: UUID real {m.group(0)}")
    for m in SECRET_RE.finditer(text):
        hits.append(f"{name}: posible secreto en «{m.group(0)[:16]}…»")
    for m in HOME_PATH_RE.finditer(text):
        hits.append(f"{name}: ruta local {m.group(0)}")
    return hits


def tracked_files() -> list:
    try:
        out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout
        return [ROOT / f for f in out.splitlines() if f]
    except (OSError, subprocess.CalledProcessError):
        return [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts]


def history_blobs():
    revs = subprocess.run(["git", "rev-list", "--all"], cwd=ROOT,
                          capture_output=True, text=True).stdout.split()
    for rev in revs:
        meta = subprocess.run(["git", "log", "-1", "--format=%ae%n%ce%n%B", rev], cwd=ROOT,
                              capture_output=True, text=True).stdout
        # El nombre del autor es público a propósito; los correos y el mensaje sí se revisan.
        yield f"commit {rev[:8]} (correos y mensaje)", meta
        files = subprocess.run(["git", "ls-tree", "-r", "--name-only", rev], cwd=ROOT,
                               capture_output=True, text=True).stdout.split("\n")
        for f in filter(None, files):
            blob = subprocess.run(["git", "show", f"{rev}:{f}"], cwd=ROOT,
                                  capture_output=True).stdout
            yield f"{rev[:8]}:{f}", blob.decode("utf-8", "replace")


def main() -> int:
    terms = private_terms()
    hits = []
    for p in tracked_files():
        if p.resolve() == SELF:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            hits.append(f"{p.relative_to(ROOT)}: fichero binario, revísalo a mano")
            continue
        hits += scan_text(str(p.relative_to(ROOT)), text, terms)
        hits += scan_text(f"(nombre) {p.relative_to(ROOT)}", str(p.relative_to(ROOT)), terms)
    if "--history" in sys.argv:
        for name, text in history_blobs():
            if name.endswith("scripts/check-no-private.py"):
                continue
            hits += scan_text(name, text, terms)

    print(f"Denylist privada: {len(terms)} términos" if terms else
          "AVISO: sin denylist privada; solo se aplica la allowlist.")
    if hits:
        print("\n".join(sorted(set(hits))))
        print(f"\nFALLA: {len(set(hits))} posible(s) fuga(s).")
        return 1
    print("OK: nada sospechoso.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
