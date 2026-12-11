# Política de clasificación y bypass para consultas Source

Esta página describe únicamente el tratamiento que implementa el compilador actual. No establece una especificación oficial de Valve para cada byte ni certifica la compatibilidad con todos los clientes.

## Flujo

Con `ENABLE_UDP_NEW_FFFFFFFF_BYPASS=true` (default), el clasificador base UDP puede dejar pasar el límite NEW genérico solo si hay un clasificador posterior habilitado para ese paquete:

- `0xFFFFFFFF54`, `55` y `56`: clasificadores A2S INFO, PLAYERS y RULES cuando `l4d2_a2s_filters` está activo.
- `0xFFFFFFFF71`: subclasificador corto `connect`/`reserve`, únicamente en puertos GameServer.
- Bytes listados en `STEAM_GROUP_SIGNATURES`: clasificador Steam Group de la suite cuando `ENABLE_STEAM_GROUP_FILTER=true`.

El bypass significa “llega al control específico siguiente”; no significa `ACCEPT` incondicional ni omitir todos los límites. Lo que no coincide continúa bajo el limitador NEW genérico. SourceTV no recibe el subfiltro 71 de GameServer y conserva ese tráfico bajo el límite genérico. El grupo UDP de juego requiere los módulos `l4d2_udp_base`, `l4d2_packet_validation` y `l4d2_a2s_filters` juntos.

Antes de los clasificadores por tipo, todo paquete UDP con cabecera `0xFFFFFFFF`, al menos un byte de tipo y destino GameServer/SourceTV atraviesa un límite agregado por puerto de destino. `L4D2_OOB_GLOBAL_RATE/BURST` heredan `UDP_NEW_GLOBAL_RATE/BURST` si no se fijan explícitamente (`240` paquetes/s y `960` de ráfaga por defecto). SourceTV usa su propio `SOURCETV_OOB_GLOBAL_RATE/BURST`, que hereda `SOURCETV_UDP_NEW_GLOBAL_RATE/BURST`; sus puertos no comparten el presupuesto de GameServer. Así, una instalación que ya aumentó los límites UDP NEW conserva esos presupuestos al incorporar el control nuevo. La aceptación solo devuelve al clasificador: siguen vigentes los límites A2S, Steam Group, login y los controles de NEW/establecido que correspondan. Se incluyen los tipos no reconocidos para que tampoco eviten el presupuesto agregado cuando conntrack los considera establecidos. El tráfico UDP de juego sin esa cabecera no consume este presupuesto. En contenedores con grant de juego, el presupuesto se limita al contexto de ese grant; no es una cuota compartida entre todos los contenedores.

En el binario decompilado de [engine_srv.so](https://binaries.l4d2node.org/b/engine_srv.so/f/0x0010c7b0), `ProcessConnectionlessPacket` llama a `CheckConnectionLessRateLimits`; [esa función](https://binaries.l4d2node.org/b/engine_srv.so/f/0x001f5cc0) consulta `CIPRateLimit::CheckIP`. Ese control del motor no demuestra un techo agregado entre orígenes. La fuente de [2014](https://github.com/3kh0/left-4-dead-2/blob/main/engine/baseserver.cpp) sirve para comparar el recorrido, pero no sustituye una captura ni una prueba con el binario instalado.

## Valores y compatibilidad

El default actual es `ENABLE_STEAM_GROUP_FILTER=true` y `STEAM_GROUP_SIGNATURES=69`. El nombre heredado del clasificador no describe exclusivamente Steam Group: el [motor decompilado actual](https://binaries.l4d2node.org/b/engine_srv.so/f/0x0010c7b0) trata `0x69` como ping `A2A_PING` y responde con `0x6a`. Se conserva 69 como valor de compatibilidad de la suite. Otros bytes pueden configurarse explícitamente, por ejemplo `STEAM_GROUP_SIGNATURES="69,00"`, pero la modificación se aplica en los puertos de juego configurados y debe seguirse con prueba de tráfico propia.

Los documentos públicos de Valve describen protocolos de consulta y APIs relacionadas, pero no fundamentan una firma exclusiva de Steam Group a nivel de byte ni validan la interpretación interna de cada payload. En particular, no se deduce de esas fuentes que `00` sea un formato universal. Véanse [Server queries](https://developer.valvesoftware.com/wiki/Server_queries), [Master Server Query Protocol](https://developer.valvesoftware.com/wiki/Master_Server_Query_Protocol) e [ISteamMatchmaking](https://partner.steamgames.com/doc/api/ISteamMatchmaking).

## Ajustes y límites

1. Observe `UDP_NEW_LIMIT` y capture payloads del servidor afectado antes de variar firmas o tasas.
2. Añada un byte solo si las capturas repetidas justifican que esos paquetes deben alcanzar el clasificador específico. Compruebe después tasa, contadores y comportamiento de A2S/login/SourceTV.
3. Quite valores experimentales si no se necesitan. No relaje globalmente el límite NEW para corregir un solo tipo de consulta.

La evidencia publicada usa paquetes sintéticos A2S/login/TV y no demuestra una sesión real de jugador, descubrimiento completo de Steam Group, ni una firma de cliente oficial. Consulte los límites de [aprobación](../security/approval.md) y el comportamiento de [`l4d2_udp_base`](../architecture/modules.md#l4d2-udp-base) / [`l4d2_a2s_filters`](../architecture/modules.md#l4d2-a2s-filters).
