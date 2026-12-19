# cloudflare-block-failover

**Mantén tu web accesible desde España cuando, durante un partido, bloquean la IP de Cloudflare que compartes con otros.**

Un pequeño vigilante en Python que, solo mientras dura el bloqueo, pasa tus registros DNS de Cloudflare a una IP propia y los devuelve al proxy cuando termina. Sin dependencias, sin VPN, sin tocar la red de nadie: solo el DNS de tus propios dominios.

Creado por [Jairo Cortés](https://github.com/ioseobcn), consultor SEO, analítica e IA en Barcelona ([innovaorigen.tech](https://innovaorigen.tech)).

[Cómo funciona](#cómo-funciona) · [Instalación](#instalación-en-5-pasos) · [Límites](#lo-que-debes-saber) · [Preguntas frecuentes](#preguntas-frecuentes) · [Marco legal](LEGAL.md) · [English](#english-summary)

---

## El problema

<p align="center"><img src="docs/img/problema.svg" alt="Una operadora bloquea una IP compartida de Cloudflare; las webs legítimas que la comparten tampoco cargan" width="820"></p>

Desde la temporada 2024/25, una sentencia permite ordenar a las operadoras españolas que bloqueen durante los partidos las IP desde las que se emite fútbol sin autorización. Muchas de esas IP son **direcciones anycast de Cloudflare**, compartidas por cientos de webs. Cuando se bloquea una, **caen todas las que la comparten**, aunque no tengan nada que ver: tiendas, SaaS, medios, webs de empresa y APIs.

Si tu negocio está detrás de Cloudflare, lo habrás visto: clientes que no pueden entrar los fines de semana, integraciones que fallan y reportes de «la web no va» que desaparecen al acabar el partido. Cambiar de CDN no sirve, porque los bloqueos también alcanzan a otros proveedores.

## Cómo funciona

La clave es sencilla: **una IP propia de tu servidor no la comparte nadie**, así que un bloqueo dirigido a otro no la alcanza. El método tiene dos piezas.

<p align="center"><img src="docs/img/metodo.svg" alt="Modo normal a través de Cloudflare y modo directo a una IP dedicada servida por Caddy" width="820"></p>

1. **Un origen directo siempre preparado.** Caddy escucha en una IP dedicada de tu servidor, con los certificados TLS ya emitidos por DNS-01. Mientras no hace falta no recibe tráfico.
2. **Un vigilante** (`failover.py`, cron cada 5 minutos) que decide cuándo usarlo:

<p align="center"><img src="docs/img/ciclo.svg" alt="Ciclo del vigilante entre modo proxy y modo directo" width="820"></p>

- **Detecta con datos, no con suposiciones.** Resuelve tus dominios desde nodos españoles ([check-host.net](https://check-host.net)) y cruza las IP que recibe España con el listado público de bloqueos activos de [hayahora.futbol](https://hayahora.futbol). Solo actúa si **tus** dominios están afectados.
- **Conmuta solo lo tuyo.** Pasa tus registros a `A <tu IP>` sin proxy (nube gris). España llega directa a tu servidor.
- **Vuelve solo.** Cuando las IP afectadas llevan dos lecturas seguidas libres, devuelve los registros a Cloudflare.
- **Falla de forma segura:**
  - toca solo los registros A y CNAME que tú indiques; los CAA, MX y TXT no los toca;
  - antes de escribir comprueba que existen todos, y si falta alguno no cambia nada;
  - en cada pasada vuelve a dejar el DNS como dice el estado guardado;
  - ante cualquier error, no cambia de modo.

## Qué necesitas

| | |
|---|---|
| **Dominios en Cloudflare** | con el proxy activado, mediante un túnel (`cloudflared`) o un registro A |
| **Un servidor con IP propia** | mejor una IP **dedicada** solo a esto; la mayoría de proveedores venden IP adicionales |
| **Python 3.11+** | nada más: sin dependencias externas |
| **Token de Cloudflare** | permisos *Zone › DNS › Edit* y *Zone › Zone › Read*, limitado a tus zonas |
| **Un servidor web en esa IP** | el ejemplo usa Caddy en Docker; vale cualquiera que sirva tus hostnames con TLS válido |

## Instalación en 5 pasos

```bash
git clone https://github.com/<usuario>/cloudflare-block-failover.git
cd cloudflare-block-failover
sudo sh deploy/install.sh
```

El instalador copia el script y crea el cron. **No toca tu DNS**, y mientras falten el token o la configuración el vigilante no hace nada.

**1. Configura.** Edita `/etc/cloudflare-block-failover/config.toml`. El [ejemplo](config.example.toml) está comentado línea a línea. Lo esencial:

```toml
target_ip = "203.0.113.10"           # tu IP dedicada
probe_host = "www.example.com"       # un hostname tuyo detrás de Cloudflare

[proxy_record]                       # cómo están hoy tus registros
type = "CNAME"                       # con túnel: CNAME <uuid>.cfargotunnel.com
content = "<uuid>.cfargotunnel.com"  # con origen por IP: type = "A", content = "<IP origen>"

[records]                            # qué nombres se conmutan ("@" = apex)
"example.com" = ["@", "www"]
"example.org" = ["app", "api"]
```

Pon el token en `/etc/cloudflare-block-failover/cloudflare.env` (`CF_API_TOKEN=…`, permisos 600).

**2. Comprueba**, sin tocar nada:

```bash
cloudflare-block-failover --check
```

Cada nombre debe aparecer como `→ proxy`.

**3. Levanta el origen directo.** Copia la carpeta [`caddy/`](caddy/) y pon:
- tus hostnames en el `Caddyfile` (parte de [`Caddyfile.example`](caddy/Caddyfile.example));
- tu IP en `docker-compose.yml`.

Arranca con `docker compose up -d`. Comprueba que responde con certificado válido, forzando la resolución sin tocar el DNS:

```bash
curl -I --resolve www.example.com:443:203.0.113.10 https://www.example.com
```

**4. Ensayo en seco**: dice qué haría sin escribir ni el DNS ni el estado.

```bash
cloudflare-block-failover --dry-run
```

**5. Listo.** El cron hace el resto. La traza queda en `/var/log/cloudflare-block-failover.log`.

> **Prueba controlada (recomendada).** Deja un solo nombre de prueba en `[records]` y escribe `{"mode": "direct"}` en el fichero de estado. En la siguiente pasada ese nombre pasará a directo. Comprueba que carga y borra el estado: volverá al proxy.

## Lo que debes saber

- **En modo directo pierdes lo que hacía Cloudflare**: WAF, caché, compresión y protección DDoS. El `Caddyfile` de ejemplo añade compresión, cabeceras de seguridad y un límite básico a `wp-login.php`. Valora sumar CrowdSec u otra defensa.
- **Tu IP de origen queda visible** mientras dura el bloqueo. Por eso se recomienda una IP dedicada y no la principal del servidor.
- **TTL de 300 s**: la vuelta puede tardar hasta ese tiempo en llegar a todos los usuarios.
- **IPv6**: solo se conmutan registros A y CNAME. Si tienes AAAA con proxy por separado, revísalos.
- **Túnel de Cloudflare**: el CNAME `<uuid>.cfargotunnel.com` no resuelve fuera del proxy. Por eso el vigilante cambia el tipo y el contenido del registro, no solo la nube.
- **Servicios de terceros**: depende de hayahora.futbol y de check-host.net, proyectos externos y gratuitos, sin garantía. Respeta sus condiciones y no bajes de 5 minutos entre pasadas.

## Preguntas frecuentes

**¿Es legal?**
La herramienta solo cambia el DNS de **tus propios dominios** para que apunten a **tu propio servidor**. Es lo mismo que puedes hacer a mano desde el panel de Cloudflare, pero automatizado. No se conecta a las IP bloqueadas, no enruta tráfico por ellas y no modifica la conexión de nadie. El análisis completo está en [LEGAL.md](LEGAL.md).

**¿Podría usarlo una web pirata para esquivar el bloqueo?**
No le serviría. Lo que hace es llevar la web a una IP **propia, dedicada y asignada a un cliente concreto de un proveedor concreto**. Esa IP es más fácil de identificar y se puede bloquear sin afectar a nadie más. El proyecto existe para lo contrario: que el bloqueo afecte solo a quien se dirige. Usarlo con contenido que infrinja derechos de terceros está fuera de su propósito ([LEGAL.md](LEGAL.md#5-uso-aceptable)).

**¿Por qué no una VPN o cambiar de DNS?**
Eso lo tendría que hacer cada visitante. Este método lo resuelve en tu lado, una vez, para todos tus usuarios.

**¿Y si no uso el túnel de Cloudflare?**
Funciona igual. En `[proxy_record]` pon `type = "A"` y la IP de tu origen.

**¿Hace falta Docker?**
No. Docker solo se usa para el Caddy de ejemplo. Cualquier servidor web en tu IP dedicada, con TLS válido para tus hostnames, sirve.

## Contexto y fuentes

- Sentencia 310/2024 del Juzgado de lo Mercantil n.º 6 de Barcelona, que permite ordenar el bloqueo de nuevas IP y dominios durante los partidos. Resumen en [The Conversation](https://theconversation.com/cuando-el-futbol-apaga-internet-el-impacto-de-los-bloqueos-indiscriminados-de-ip-292390), 14-10-2026.
- Inadmisión por el Tribunal Constitucional del recurso de amparo de RootedCON, por falta de especial trascendencia constitucional y sin pronunciarse sobre el fondo. [Iusport](https://iusport.com/art/152809/el-constitucional-inadmite-el-recurso-contra-los-bloqueos-de-direcciones-ip-de-laliga), 03-12-2026.
- Estado de los bloqueos en tiempo real: [hayahora.futbol](https://hayahora.futbol).

## Contribuir

Las mejoras son bienvenidas por *pull request*. Antes del primer commit, activa la comprobación local:

```bash
git config core.hooksPath .githooks
```

En cada commit pasa las pruebas y [un escáner](scripts/check-no-private.py) que bloquea dominios, IP, correos, UUID y rutas reales. Así, quien contribuya con su propia configuración no la publica por error. Ejecuta las pruebas con `python3 -m unittest -v`; simulan Cloudflare, check-host y el listado, sin red.

## Licencia

[MIT](LICENSE). Usa, copia, modifica y comparte libremente. Se distribuye tal cual, sin garantía; consulta también el [marco legal](LEGAL.md).

---

## English summary

During Spanish football matches, Spanish ISPs block shared Cloudflare anycast IPs under a court order, taking unrelated sites that share those IPs offline. This tool watches the public blocklist at hayahora.futbol (plus a fallback HTTP probe from Spanish check-host.net nodes) and, **only when your own hostnames are affected**, flips your Cloudflare DNS records to a grey-cloud `A` record pointing at a dedicated IP of your own (served by Caddy with DNS-01 certificates). Once the block clears for two consecutive reads, it flips them back. It only touches the A/CNAME records you list, validates all of them before writing, reconciles on every run and never changes mode on error. It does not route traffic through blocked IPs or alter anyone's connection. Python 3.11+, no dependencies, MIT licensed. See [LEGAL.md](LEGAL.md) (in Spanish) for the legal analysis.
