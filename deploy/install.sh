#!/bin/sh
# Instala el vigilante en un servidor Linux con Python 3.11+ (ejecutar como root).
# No toca DNS: deja la configuración de ejemplo y el cron. Después:
#   1) edita /etc/cloudflare-block-failover/config.toml y cloudflare.env
#   2) cloudflare-block-failover --check
#   3) cloudflare-block-failover --dry-run
set -eu

HERE=$(cd "$(dirname "$0")/.." && pwd)
ETC=/etc/cloudflare-block-failover
BIN=/usr/local/bin/cloudflare-block-failover

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
  || { echo "Hace falta Python 3.11 o superior" >&2; exit 1; }

install -m 755 "$HERE/failover.py" "$BIN"
install -d -m 700 "$ETC" /var/lib/cloudflare-block-failover

[ -e "$ETC/config.toml" ] || install -m 600 "$HERE/config.example.toml" "$ETC/config.toml"
if [ ! -e "$ETC/cloudflare.env" ]; then
  umask 077
  echo "CF_API_TOKEN=" > "$ETC/cloudflare.env"
fi

CRON=/etc/cron.d/cloudflare-block-failover
if [ ! -e "$CRON" ]; then
  cat > "$CRON" <<EOF
# Vigilante de bloqueos: una pasada cada 5 minutos.
*/5 * * * * root /usr/bin/flock -n /run/cloudflare-block-failover.lock $BIN --config $ETC/config.toml >> /var/log/cloudflare-block-failover.log 2>&1
EOF
fi

echo "Instalado. Mientras falten token o configuración, el vigilante no hace nada."
echo "Siguiente paso: edita $ETC/config.toml y $ETC/cloudflare.env y ejecuta:"
echo "  $BIN --check"
