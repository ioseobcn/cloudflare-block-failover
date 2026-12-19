# Marco legal, propósito y uso aceptable

Este documento explica qué hace y qué no hace la herramienta, en qué se apoya y con qué límites se publica. Describe hechos técnicos y cita normas y resoluciones públicas. **No es asesoramiento jurídico**, y cada persona u organización que la despliegue responde de su propio uso.

## 1. Qué hace, exactamente

La herramienta realiza una sola acción sobre el mundo exterior: **cambia registros DNS de dominios de quien la despliega, en su propia cuenta de Cloudflare, usando su propio token**. Durante un bloqueo, esos registros apuntan a una IP del propio servidor del titular. Cuando el bloqueo termina, vuelven a su estado anterior.

Para decidir cuándo hacerlo solo **lee** información pública:
- el listado de bloqueos activos que publica hayahora.futbol;
- resoluciones DNS y comprobaciones HTTP de los propios dominios del titular, hechas desde nodos de check-host.net.

## 2. Qué no hace

- **No accede a las IP bloqueadas** ni enruta tráfico a través de ellas.
- **No modifica la conexión de ningún usuario**, ni sus DNS, ni su operadora, ni su dispositivo. No es una VPN ni un proxy de salida.
- **No interviene en la red de ninguna operadora** ni interfiere en la aplicación de ninguna medida.
- **No sirve, enlaza, indexa ni facilita acceso a contenidos de terceros.** Solo cambia por dónde se llega a las webs del propio titular.
- **No oculta a nadie.** Al contrario: lleva la web a una IP propia, dedicada y asignada a un cliente identificable de un proveedor identificable.

## 3. Por qué no elude ningún bloqueo

Las medidas de bloqueo se dirigen contra las IP y los dominios **desde los que se emiten contenidos sin autorización**. Las operadoras las aplican en virtud de la sentencia 310/2024 del Juzgado de lo Mercantil n.º 6 de Barcelona y del deber de colaboración de los prestadores de intermediación (art. 11 de la [Ley 34/2002, LSSI](https://www.boe.es/buscar/act.php?id=BOE-A-2002-13758#a11)).

Esta herramienta **no altera esas medidas ni su efecto sobre su objetivo**: la IP bloqueada sigue bloqueada y lo que se emite desde ella sigue inaccesible. Lo único que cambia es que una web **legítima, que no es objeto de la medida**, deja de compartir esa dirección mientras dura el bloqueo. Es la misma decisión que cualquier titular de dominio puede tomar en cualquier momento desde su panel de DNS, pero automatizada.

Es más: el diseño **reduce el alcance práctico del bloqueo a quien va dirigido**. Saca de la IP bloqueada a los afectados colaterales y deja dentro solo al destinatario de la medida.

## 4. No es una herramienta de elusión de medidas tecnológicas

El art. 196 del [Texto Refundido de la Ley de Propiedad Intelectual](https://www.boe.es/buscar/act.php?id=BOE-A-1996-8930#a1-30) define la medida tecnológica como la destinada a impedir o restringir actos «referidos a obras o prestaciones protegidas» no autorizados por sus titulares: cifrado, control de acceso, control de copia… Sus apartados sobre dispositivos se refieren a los concebidos para eludir esas medidas.

Esta herramienta:
- **no actúa sobre ninguna obra ni prestación protegida**, ni sobre ningún control de acceso, cifrado o mecanismo anticopia;
- **no tiene como finalidad, ni principal ni secundaria, acceder a contenido protegido.** Su única función es que las webs propias del titular sigan siendo accesibles para sus visitantes;
- **no se promociona** para eludir protección alguna. Este documento y el README dejan explícito su propósito y lo que no hace.

## 5. Uso aceptable

Este proyecto existe para que **webs y servicios legítimos** no queden inaccesibles por compartir infraestructura con terceros. Los autores **no apoyan** su uso para:
- servir, retransmitir o facilitar el acceso a contenidos que infrinjan derechos de propiedad intelectual u otros derechos de terceros;
- eludir medidas dirigidas contra el propio servicio que la despliega;
- cualquier actividad ilícita.

La licencia MIT no permite restringir legalmente el uso del código. Esta sección expresa el propósito del proyecto y la posición de sus autores. Quien despliega la herramienta es el único responsable de su uso y de cumplir la normativa y las resoluciones que le afecten.

## 6. Marcas y no afiliación

LaLiga, Cloudflare, Movistar, Vodafone, MasOrange, DIGI, Caddy y los demás nombres citados son marcas de sus respectivos titulares. Se mencionan solo para describir el problema técnico y la compatibilidad (uso nominativo). Este proyecto **no está afiliado, patrocinado ni respaldado** por ninguno de ellos, ni por hayahora.futbol ni por check-host.net.

## 7. Datos y servicios de terceros

- Los datos de bloqueos proceden de hayahora.futbol y las comprobaciones, de check-host.net. Ambos son servicios externos, gratuitos y sin garantía. Su disponibilidad, exactitud y condiciones de uso dependen de sus responsables.
- La herramienta consulta sus interfaces públicas con baja frecuencia (por defecto, una pasada cada 5 minutos). Quien la despliega debe respetar sus condiciones de uso.
- La herramienta **no recoge ni envía datos personales**. Solo consulta nombres de dominio propios e IP públicas de infraestructura.

## 8. Neutralidad

El proyecto no hace valoraciones sobre las partes ni sobre los procedimientos judiciales en curso. Describe un efecto técnico documentado públicamente y ofrece una forma de mitigarlo dentro de lo que cada titular puede hacer con su propia infraestructura.

## 9. Sin garantía

El software se distribuye «tal cual», sin garantía de ningún tipo, según la [licencia MIT](LICENSE). Los autores no responden de interrupciones, errores de configuración, costes ni daños derivados de su uso. Pruébalo primero con `--check`, `--dry-run` y un único nombre de prueba.

## 10. Contacto

Si eres titular de derechos y crees que algo de este repositorio vulnera los tuyos, abre una *issue* explicando el motivo. Se revisará de buena fe.

---

*Normas y resoluciones citadas, consultadas el 19-12-2026: Ley 34/2002 (LSSI), art. 11; TRLPI (RDL 1/1996), art. 196; sentencia 310/2024 del Juzgado de lo Mercantil n.º 6 de Barcelona, según la información pública enlazada en el README.*
