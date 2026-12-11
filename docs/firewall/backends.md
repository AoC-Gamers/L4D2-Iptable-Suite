# Capacidades y convivencia

Los resultados citados son evidencia anterior, no una ejecución nueva de esta rama
documental. [Aprobación por commit](../security/approval.md) identifica la revisión
aceptada, las versiones y los límites de sus ensayos.

La capacidad implementada y la evidencia observada son cosas distintas. La
matriz siguiente se probó en VM QEMU/KVM con kernel propio `6.8.0-142-generic`,
nftables `1.0.9`, iptables `1.8.10` (frontends nft y legacy), OpenVPN `2.6.19`
y Docker Engine `29.8.2`. El daemon de prueba y su red son privados; el Docker y
firewall del anfitrión permanecieron intactos. Docker nftables es experimental
según su documentación oficial. Versiones y límites en [aprobación y evidencia](../security/approval.md).

| Capacidad | nftables nativo | iptables-nft | iptables-legacy |
|---|---|---|---|
| Host mínimo / SSH / web doble pila | Implementado; tráfico real | Implementado; tráfico real | Implementado; tráfico real en VM |
| Juego UDP, A2S, Steam Group, login, TV | IPv4; IPv6 de juego cerrado, resto del host puede seguir dual | IPv4; tráfico sintético real | IPv4; tráfico sintético real en VM |
| Host dual con juego IPv4 | Sí: `FAMILY_POLICY=dual` conserva web/SSH IPv6 | No: matcher u32 IPv4 | No: matcher u32 IPv4 |
| Bloqueo IPv6 de todo el host | `FAMILY_POLICY=ipv4-block-ipv6` opcional | Obligatorio con juego | Obligatorio con juego |
| SSH por origen / web por origen+puerto | Meter por familia, timeout, capacidad | Hashlimit por familia, timeout, capacidad | Hashlimit por familia; capacidad efectiva probada en VM |
| Logs acotados + descarte independiente | Límite escalar por regla | `limit` por regla | Mismo emisor |
| Reenvío nativo / VPN sin Docker | Grants v4/v6 probados con tráfico | Grants v4/v6 probados con tráfico | Grants v4/v6 probados con tráfico en VM |
| OpenVPN server NAT / DNAT | NAT con tráfico de integración; TLS/alias en VM | NAT con tráfico de integración; TLS/alias en VM | NAT con tráfico de integración; alias candidata kernel; TLS legacy no ensayado |
| OpenVPN S2S NAT / alias / SNAT | Ruta S2S/alias/TLS con tráfico; SNAT candidata kernel | Ruta S2S/alias/TLS con tráfico; SNAT candidata kernel | DNAT/SNAT candidata kernel; tráfico S2S/TLS legacy no ensayado |
| Ingreso publicado a contenedores (`CONTAINER_POLICY=ingress`) | Sólo nftables; grants explícitos por publicación | No soportado | No soportado |
| Paso S2S explícito a LAN (`OVPNS2S_ALLOW_LAN=true`) | Compartido selectivo vía DOCKER-USER de iptables-nft | La opción exige backend nftables | La opción exige backend nftables |
| NAT concede permiso de filtrado | Nunca | Nunca | Nunca |
| Puertos públicos frente a internos | Tuple original + DNAT + destino/interfaces + puerto interno | Igual, conntrack explícito | Igual; tráfico DNAT real en VM |
| SSH_DOCKER / TCP_DOCKER / UDP_DOCKER | Rechazo con migración a grants | Mismo rechazo | Mismo rechazo |
| GeoIP | Sólo IPv4; dual exige `GEO_IPV6_POLICY=deny` | Módulo no disponible, ID rechazado | Módulo no disponible, ID rechazado |
| Whitelist por DNS | Privilegio explícito + CIDRs esperados + fallo cerrado | Igual | Igual |
| Docker DNS/monitor egress heredado | Rechazado; migrar a grants direccionales | Igual | Igual |
| VPN log heredado / interfaz Docker del túnel | Rechazado explícitamente | Igual | Igual |
| Infraestructura setup/finalize/loopback | Núcleo obligatorio | Núcleo obligatorio | Núcleo obligatorio |

La política `ipv4-block-ipv6` conserva IPv6 habilitado y reglas ajenas; instala una
negación explícita de tráfico IPv6 de servicios/reenvío con excepciones ICMPv6/ND
necesarias para el host. No garantiza conectividad saliente IPv6: los retornos no
ICMPv6 también se bloquean. Requiere una decisión consciente del operador.

La negación IPv6 en `INPUT` se evalúa antes de la aceptación general de conexiones
establecidas; por eso puede cortar respuestas de conexiones IPv6 iniciadas por el
host, además de SSH/web IPv6 entrante. En `FORWARD` bloquea el tráfico IPv6 de
contenedores y rutas/VPN que atraviesen esta política. No modifica `OUTPUT` ni
deshabilita IPv6 en el kernel: las direcciones, rutas, `::1` y la configuración
local siguen existiendo. El núcleo acepta antes los errores ICMPv6 necesarios,
Neighbor Discovery y loopback dirigidos al host, pero no preserva el reenvío IPv6.
Con nftables y `FAMILY_POLICY=dual`, el cierre específico de juego afecta sólo
los puertos UDP de GameServer/SourceTV y los puertos TCP de juego configurados;
cualquier otro servicio IPv6 que comparta esos puertos también quedaría cerrado.

Los grants de routing soportan ambas familias. NAT VPN requiere que los prefijos
de origen/destino de una adaptación tengan la misma familia; una lista NAT mixta
se rechaza al generar, no se expande silenciosamente. Alias de router sólo IPv4.
SSH/web usan origen+puerto como clave; UDP establecido usa origen+puerto origen+
puerto destino; A2S usa origen+destino puerto y login añade IP destino. Límites
globales adicionales de UDP NEW son explícitos y separados del presupuesto por
origen. Los datagramas de juego con cabecera `0xFFFFFFFF` comparten además un
presupuesto por puerto antes de la clasificación. No hay límite SSH global adicional oculto.

`HOST_SERVICES`, `CONTAINER_POLICY` y `ROUTED_POLICY` son independientes. Por defecto
el reenvío se descarta. Un host web junto a Docker debe declarar grants de contenedores
y egreso que necesita, o elegir explícitamente `ROUTED_POLICY=unmanaged` y delegar
las otras rutas en otro administrador. `unmanaged` no inserta ACCEPT global; retorna
a las demás reglas. No confundir ese modo con protección del reenvío por la suite.

`CONTAINER_POLICY=ingress` es una modalidad exclusiva del backend nftables y exige
grants de contenedor y `ROUTED_POLICY=unmanaged`. Aplica permisos de entrada
publicada a las interfaces/puentes declarados, conserva el egreso delegado y no
crea un permiso general de forwarding. La política `restrict` sigue disponible;
iptables rechaza `ingress`.

`OVPNS2S_ALLOW_LAN=true` es una decisión explícita y separada para una instancia
`openvpn_sitetosite`: requiere nftables, `ROUTED_POLICY=unmanaged`, Docker con
backend iptables y frontend efectivo nft (`iptables-nft`), y los objetos existentes
`DOCKER-USER` para cada familia utilizada. Inserta permisos acotados por prefijos
remoto/local e interfaces S2S; el retorno admite solo tráfico establecido/de
respuesta. No crea ni repara cadenas Docker, no da acceso a otras redes y no añade
un ACCEPT general. Es independiente de `OVPNS2S_ENABLE_NAT`; el permiso no deduce
ni concede por sí mismo NAT.

La implementación S2S actual añade una condición nativa `ct direction reply ct state`
dentro de `DOCKER-USER` administrada por `iptables-nft`. En el frontend
1.8.10 comprobado, `iptables-nft-save` deja de exportar toda la tabla `filter` y
`iptables-nft -S DOCKER-USER` falla, aunque `nft` y el kernel conservan las reglas.
`diagnose` informa la incompatibilidad y comprueba la topología por `nft`; esa
comprobación no restablece la interoperabilidad. No elimines la condición de
conntrack ni la regla compartida en el host para hacer pasar el diagnóstico:
debilitaría el permiso de retorno S2S. Una migración debe conservar la condición,
propiedad exacta, orden y rollback y probar Docker real antes de aplicarse.

## Docker

| Suite / Docker | Integración y estado |
|---|---|
| iptables / Docker iptables en el mismo frontend | Hook propio en DOCKER-USER. Se exige por familia un salto incondicional único y primero de FORWARD a DOCKER-USER, y el hook propio único y primero allí. Daemon Docker 29.8.2 real: DNAT/retorno TCP IPv4/IPv6, UDP independiente, egreso explícito y conservación; frontends nft y legacy. |
| nftables / Docker iptables | Tabla propia, forward prioridad -5; DROP previo a Docker. Daemon Docker 29.8.2 real (frontend nft y legacy): DNAT/retorno TCP IPv4/IPv6 y UDP independiente; permisos deben corresponder a publicaciones que Docker permita. Grants nativos de reenvío se rechazan por posible FORWARD DROP de Docker. |
| nftables / Docker nftables | Tabla propia antes de las cadenas de Docker. Daemon Docker 29.8.2 real: DNAT/retorno TCP IPv4/IPv6, UDP independiente, egreso explícito y conservación. No se modifica docker-bridges. |
| iptables / Docker nftables | Rechazado explícitamente. Migrar motor o elegir nftables. |
| Tablas Docker nft + DOCKER-USER residual | Diagnóstico ambiguo y rechazo con grants de contenedores; migración explícita. |
| Docker en otro frontend legacy/nft distinto al elegido | No se presume integración. Si no aparecen los objetos requeridos en el frontend seleccionado, falla antes de aplicar. Usar doctor y revisar alternativas/daemon manualmente. |

`IPTABLES_FRONTEND=auto|nft|legacy` selecciona binarios, sin cambiar alternativas del
sistema. El registro conserva versiones: un cambio de frontend se rechaza. Solo
iptables/ip6tables 1.8.10 está evaluado; diferencias de proveedor dentro de esa
identidad se admiten. Otras versiones requieren `--accept-version-change`
explícito durante check/apply/load de mantenimiento. `doctor` informa los binarios efectivos y objetos detectados.
La aplicación resuelve `auto` y conserva el frontend concreto en el journal, la
política y la persistencia; rollback no vuelve a resolver alternativas del sistema.
IPv4/IPv6 con frontends distintos se rechazan para la suite iptables.
Para diagnosticar otro frontend: `ipp.sh doctor --set IPTABLES_FRONTEND=legacy`.
`DOCKER_BACKEND=auto|iptables|nftables|none` restringe el diagnóstico; los nombres de
objetos en el kernel son evidencia operativa, no una certificación de configuración
del daemon. Nombres no estándar o restos de migraciones requieren revisión humana.

Un ACCEPT en una cadena base nftables termina esa cadena, pero otras cadenas base
pueden descartar después. La suite no usa marks para sobrepasar políticas de Docker
ni autoriza acceso directo a redes internas por coincidir un puerto. Cada grant de
contenedor comprueba origen, dirección, interfaces, destino interno, protocolo,
estado DNAT, IP pública original y puertos públicos/internos. TCP/443 no autoriza
UDP/443; QUIC requiere grant independiente (`service=allowlist_ports` y módulo
seleccionado). Para juego se requiere `role=gameserver|sourcetv` y el grupo de tres
módulos de juego; cada publicación usa sus puertos internos para controles.
La aplicación ordinaria no reinicia ni repara redes Docker. La integración de
arranque opt-in utiliza la [barrera y readiness H3](../boot/README.md); requiere
instalación explícita de unidades/drop-ins y pruebas en la topología destino.
Las pruebas Docker de esta tabla cubren permisos en régimen normal; la
[guía de arranque](../boot/README.md) delimita por separado reinicios y arranque. La
[matriz aceptada H1–H3](../security/approval.md) prueba guard/restore/reinicio
con suite nftables + Docker iptables/frontend nft; los otros escenarios de
esta tabla solo tienen la evidencia Docker general indicada.

## Fuentes oficiales consultadas

- [Netfilter: sustitución atómica](https://wiki.nftables.org/wiki-nftables/index.php/Atomic_rule_replacement).
- [Manual nftables: check, hooks, límites y sets](https://netfilter.org/projects/nftables/manpage.html).
- [Manual iptables-restore](https://man7.org/linux/man-pages/man8/iptables-restore.8.html)
  y manpage instalada de iptables 1.8.10: `--noflush` conserva tablas compartidas,
  pero las cadenas de usuario declaradas se reconstruyen; `--test` no hace commit.
- [Docker con iptables: DOCKER-USER y DNAT](https://docs.docker.com/engine/network/firewall-iptables/).
- [Docker con nftables: ausencia de DOCKER-USER y prioridades](https://docs.docker.com/engine/network/firewall-nftables/).

Las pruebas con daemon real y tráfico publicado IPv4/IPv6 se detallan en
[vm-docker.md](../testing/docker.md). Se verifican también hooks/reglas ajenas completos;
la mera existencia de una tabla no se usa como prueba de conservación.

Estas referencias explican la semántica; las versiones efectivamente comprobadas
se registran en [evidencia por commit](../security/approval.md). No sustituyen pruebas sobre el kernel/Docker de destino.
