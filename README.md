# Práctica Mininet: sedes RIOBAMBA ↔ QUITO sobre dos PCs

Dos computadoras Ubuntu (físicas o máquinas virtuales). Cada una emula con
**Mininet** la red de una sede y las dos sedes quedan unidas por un **túnel
VXLAN** de Open vSwitch, como si existiera un enlace WAN entre Riobamba y Quito.

El mismo repositorio se clona en las dos PCs. Lo único que cambia es **qué sede
levantas** y **la IP de la otra PC**.

---

## 1. Topología

```
          PC 1 · SEDE RIOBAMBA                                      PC 2 · SEDE QUITO
     LAN 172.16.10.0/24                                                LAN 172.16.20.0/24

 hr1 .10 ─┐                                                                    ┌─ hq1 .10
 hr2 .11 ─┼─ s-rio ── r-rio ── s-wan ═══════ túnel VXLAN ═══════ s-wan ── r-uio ── s-uio ─┼─ hq2 .11
 hr3 .12 ─┤      .1(eth0) (eth1).1     UDP 4789, VNI 1020     .2(eth1) (eth0).1      └─ hq3 .12
 srv-web ─┤ .100  (Flask :80)
 PC      ─┘ .254  gest0 → proxy socat → http://<IP_PC_Riobamba>:8080
                          │                      ║                      │
                          └── WAN 172.16.255.0/30 (100 Mbps, 5 ms por sentido) ──┘
                                                 ║
                       red real: LAN del laboratorio  o  VPN (NetBird/Tailscale/WireGuard)
```

| Elemento | Riobamba | Quito |
|---|---|---|
| LAN | 172.16.10.0/24 | 172.16.20.0/24 |
| Router (Linux, `ip_forward=1`) | `r-rio`: 172.16.10.1 / WAN 172.16.255.1 | `r-uio`: 172.16.20.1 / WAN 172.16.255.2 |
| Hosts | `hr1` .10, `hr2` .11, `hr3` .12 | `hq1` .10, `hq2` .11, `hq3` .12 |
| Switch LAN | `s-rio` | `s-uio` |
| Switch WAN | `s-wan` (+ puerto VXLAN `vx0`) | `s-wan` (+ puerto VXLAN `vx0`) |
| Ruta estática | 172.16.20.0/24 vía 172.16.255.2 | 172.16.10.0/24 vía 172.16.255.1 |
| Servidor iperf3 (automático) | `hr1` | `hq1` |
| Servidor web (interfaz gráfica) | `srv-web` 172.16.10.100 | — |

Todos los switches son Open vSwitch en modo **standalone** (aprenden MACs solos,
**no necesitan controlador**). Las direcciones, nombres, VNI, ancho de banda y
retardo están en **`config/sedes.yaml`**. Si cambias algo, cámbialo igual en
las dos PCs.

---

## 2. Requisitos

- 2 PCs o VMs con **Ubuntu 22.04 o 24.04**, con acceso `sudo` e Internet (para instalar).
- Que **cada PC pueda hacer ping a la otra**, de una de estas dos formas:
  - **(a) Misma red del laboratorio:** usa la IP de la LAN (por ejemplo `192.168.1.20`).
  - **(b) Redes distintas (casa, otra facultad...):** instala la misma VPN overlay en
    ambas PCs (NetBird, Tailscale o WireGuard) y usa como `--peer` la **IP de la VPN**
    (por ejemplo `100.x.y.z`). El MTU de la VPN (normalmente 1280) se detecta solo.
- **VirtualBox:** el adaptador de red de la VM debe estar en modo **"Adaptador puente"**
  (Bridged), **no en "NAT"**. En NAT las dos VMs tienen la misma IP 10.0.2.15 y no se ven.
- El puerto **4789/udp** no debe estar bloqueado entre las PCs, ni el **8080/tcp** de la PC de
  Riobamba (para la interfaz web). sede.sh revisa `ufw` y ofrece abrirlos.

Para saber tu IP: `ip -4 -br addr` (la de la VPN aparece en `tailscale0`, `wt0` o `wg0`).

---

## 3. Paso a paso

### En las DOS PCs (una sola vez)

```bash
git clone <URL-del-repo> practica-sedes
cd practica-sedes
sudo ./install.sh
```

Al final debe decir **`INSTALACIÓN OK`**. Si nunca usaste Mininet, prueba primero el
modo demo (sección 5) en una sola PC.

### PC de RIOBAMBA

```bash
sudo ./sede.sh riobamba --peer <IP_PC_QUITO>
```

### PC de QUITO

```bash
sudo ./sede.sh quito --peer <IP_PC_RIOBAMBA>
# si la interfaz web está en otra IP (raro):  --web-server <IP_PC_RIOBAMBA>
```

Cada script hace primero un **preflight** (root, Open vSwitch, ping al peer, que el
peer no sea tu propia IP, que las redes no choquen con las de tu PC, firewall y restos
de corridas anteriores). Después levanta la sede y muestra un **resumen** con las IPs,
el peer, el MTU usado y comandos sugeridos. Queda abierto el **CLI de Mininet**:

```
mininet-riobamba>
```

No importa cuál PC arranque primero. El resumen te dice si el router de la otra sede
ya responde.

### Opciones de `sede.sh`

| Opción | Para qué |
|---|---|
| `--peer IP` | IP de la otra PC (obligatoria salvo en `demo`) |
| `--web-server IP` | (solo Quito) IP de la PC con la interfaz web. Por defecto, la de `--peer` |
| `--bw N` | ancho de banda WAN en Mbps (por defecto 100; `0` = sin límite) |
| `--delay Xms` | retardo WAN por sentido (por defecto 5ms; `0` = sin retardo) |
| `--mtu N` | fuerza el MTU de Mininet (por defecto el automático) |
| `--controller IP:PUERTO` | usa un controlador OpenFlow remoto (Ryu/ONOS). Sin esta opción no hay controlador |
| `--forzar` | continúa aunque el peer no responda al ping (redes que bloquean ICMP) |
| `--si` | responde "sí" a las preguntas (abrir ufw, limpiar restos) |

### Salir

Escribe `exit` (o pulsa **Ctrl+D**, o **Ctrl+C dos veces**). Se borra el puerto VXLAN,
se detiene iperf3 y se corre `mn -c`.

> Ojo: `mn -c` borra **todos** los bridges de Open vSwitch de la PC, también los que
> no sean de esta práctica.

---

## 4. Cómo probar

En el CLI de Mininet de **Riobamba**:

```
mininet-riobamba> hr1 ping -c 3 172.16.20.10       # debe responder (cruza el túnel)
mininet-riobamba> hr1 traceroute -n 172.16.20.10   # 172.16.10.1 -> 172.16.255.2 -> 172.16.20.10
mininet-riobamba> hr1 iperf3 -c 172.16.20.10 -t 10 # hq1 ya tiene iperf3 -s corriendo
mininet-riobamba> verificar                        # todas las pruebas con PASA/FALLA
```

En Quito es igual, pero con `hq1` y `172.16.10.10`.

Otros comandos útiles del CLI:

| Comando | Qué hace |
|---|---|
| `nodes`, `net`, `links` | listan nodos, conexiones y enlaces |
| `pingall` | ping entre todos los nodos **locales** (la otra sede no está en este Mininet) |
| `hr1 ip addr`, `r-rio ip route` | ejecuta comandos dentro de un nodo |
| `link r-rio s-wan down` / `up` | corta y restablece el enlace WAN |
| `wan delay 50ms bw 10` | cambia el enlace WAN de esta PC en caliente (`wan delay 0 bw 0` lo quita) |
| `web [host]` | ping + HTTP a `www.sedes-wan.com` desde el host (por defecto hr1/hq1) y abre la página en un Firefox que corre **dentro** de ese host |
| `estado` | vuelve a mostrar el resumen |
| `verificar` | pruebas automáticas hacia la otra sede |

Desde **otra terminal** (con la sede levantada):

```bash
sudo ./verificar.sh       # mismas pruebas que "verificar", con código de salida
sudo ./diagnostico.sh     # OVS, puerto VXLAN, rutas, MTU y tcpdump de udp/4789
```

---

## 5. Interfaz web (diagrama en vivo)

En la PC de **Riobamba** se levanta sola. Ábrela desde el navegador de **cualquiera de las dos PCs**:

```
http://<IP_PC_Riobamba>:8080        (en la PC de Riobamba también: http://localhost:8080)
```

El banner de `sede.sh` muestra la URL exacta.

**Por dominio, desde los hosts de Mininet.** Mientras corre la sede, `www.sedes-wan.com`
(y `sedes-wan.com`) apunta a srv-web (172.16.10.100) en `/etc/hosts`; la línea lleva la marca
`# SEDES-WAN` y se borra al salir. El dominio se cambia en `web.dominio` de `config/sedes.yaml`.
En el CLI:

```
mininet-riobamba> web            # desde hr1: ping + HTTP y abre http://www.sedes-wan.com
mininet-quito> web hq2           # desde hq2: la página llega por el túnel VXLAN
```

El navegador corre en el namespace de red del host (`nsenter --net`), con un perfil temporal
propio, así que la página viaja por la topología igual que un `curl` desde ese host. Si no se
puede abrir (sin escritorio, por SSH), `web` lo dice y muestra la URL para abrirla a mano.
En la PC de Riobamba, `http://www.sedes-wan.com` también se abre desde el navegador normal.

La página muestra:
- el diagrama de las dos sedes: hosts, switches, routers, `srv-web`, enlace WAN y túnel VXLAN.
  Verde = arriba, rojo = caído, gris = sin datos;
- el estado en vivo, que se refresca cada 2 s: el RTT entre r-rio y r-uio, el tráfico
  del enlace WAN en bit/s (lanza un `iperf3` y míralo subir), el puerto `vx0` y la hora
  del último reporte de cada sede. Si una sede deja de reportar aparece **"Quito desconectada"**;
- con `link r-rio s-wan down` el enlace WAN se pone en rojo en menos de 5 s.

Cómo funciona: `srv-web` (172.16.10.100) es un host más de Mininet y corre una app Flask
(`web/app.py`) en el puerto 80. Cada sede tiene un hilo que recoge su estado y lo envía con
`POST /api/estado/<sede>` cada 2 s: Riobamba directo a 172.16.10.100 y Quito a
`http://<IP_PC_Riobamba>:8080` por la red física. Para que la página se vea fuera de Mininet,
la PC de Riobamba se conecta a `s-rio` con la IP de gestión **172.16.10.254** (puerto interno
`gest0`). Además, `socat` publica `srv-web:80` en el **puerto 8080** de la PC. El gateway de los
hosts sigue siendo `r-rio`. Todo se borra al salir.

**Pruebas desde la página.** Debajo del diagrama hay un panel para lanzar, desde cualquier
host o router de las dos sedes:
- **ping**, con número de paquetes, tamaño y *no fragmentar* (prueba `1500` con *no fragmentar*:
  `message too long, mtu=1450` muestra el MTU del túnel);
- **traceroute**, **HTTP** (curl a una IP o a `www.sedes-wan.com`) e **iperf3** (los servidores
  son `hr1` y `hq1`; mientras corre, el tráfico sube en el enlace WAN del diagrama);
- **Cortar WAN / Restablecer WAN**, con los botones de la tarjeta de cada sede (como
  `link r-rio s-wan down|up`; al restablecer se vuelve a poner la ruta estática).

Clic en un nodo del diagrama lo elige como origen; clic derecho, como destino. La salida aparece en
vivo. Cómo funciona: la página deja la orden en la app (`POST /api/acciones`) y el ejecutor de la
sede del **origen** (un hilo de `topologia.py`, en esa PC) la toma cada 0,5 s, la corre en el nodo
y devuelve la salida (`lib/acciones.py`). Por eso, para lanzar algo desde `hq1`, la sede de Quito
tiene que estar levantada (si no, en 8 s la orden sale con error). Las órdenes son fijas: el
destino solo puede ser una IP, un nodo o un dominio, y nunca pasa por una shell.

API JSON: `GET /api/estado` (las dos sedes, el grafo y un resumen), `POST /api/estado/<sede>`,
`GET /api/nodos`, `POST /api/acciones` y `GET /api/acciones/<id>`.
La librería del diagrama (Cytoscape.js, MIT) está incluida en `web/static/vendor/`, así que
funciona **sin internet**.

> ⚠️ **Sin autenticación.** Cualquiera que llegue al puerto 8080 de la PC de Riobamba puede ver
> el estado, enviar reportes falsos, lanzar pruebas y **cortar el enlace WAN**. Es para la red del laboratorio. No la expongas a
> Internet y cierra el puerto al terminar (`sudo ufw delete allow 8080/tcp`).

Pruebas (también las hace `verificar`):

```bash
curl -s http://<IP_PC_Riobamba>:8080/api/estado     # desde AMBAS PCs: JSON con las dos sedes
mininet-quito> hq1 curl -s http://172.16.10.100      # responde srv-web a través del túnel
sudo ./verificar.sh --caida   # tumba el WAN unos segundos y mide cuánto tarda la web (<= 5 s)
```

---

## 6. Modo demo (una sola PC)

```bash
sudo ./sede.sh demo
```

Levanta **las dos sedes en un mismo Mininet**. Los dos routers se conectan al mismo
`s-wan` por un enlace directo, sin VXLAN. Las IPs, los nombres y el modelado del enlace
WAN son los mismos que en el modo real, así que sirve para practicar todos los comandos
(`pingall` sí incluye las dos sedes). La interfaz web también funciona en
`http://localhost:8080` y muestra las dos sedes.

---

## 7. Problemas comunes

| Síntoma | Causa probable | Solución |
|---|---|---|
| El preflight dice que el peer no responde | IP equivocada, la otra PC está apagada o la VM está en NAT | Revisa `ip -4 -br addr` en la otra PC. En VirtualBox pon el adaptador en **Puente** (Configuración → Red) |
| La VM tiene IP `10.0.2.15` | Adaptador **NAT** de VirtualBox | Cámbialo a **Adaptador puente**, o usa una VPN overlay y su IP |
| El banner dice "aún no responde" y `verificar` falla en el router remoto | La otra sede no está levantada, o **4789/udp está bloqueado** | Levanta la otra sede. `sudo ufw allow 4789/udp` en **ambas** PCs. Usa `sudo ./diagnostico.sh`: si hay paquetes "salientes" pero no "entrantes", el bloqueo está en el camino o en la otra PC |
| `ping` funciona, pero `iperf3`, HTTP o `scp` se cuelgan | **MTU**: los paquetes grandes no caben en el túnel | `sede.sh` ya fija el MTU automáticamente (underlay − 50). Comprueba que el banner de las **dos** PCs muestre el mismo MTU. Si hay una VPN en medio, fuerza uno menor: `--mtu 1230` |
| `verificar` falla solo en "ping de N bytes sin fragmentar" | El MTU real del camino es menor que el de la interfaz | Usa `--mtu` con un valor más bajo (por ejemplo 1400 o 1230) en ambas PCs |
| "es una IP de ESTA PC" | Pusiste tu propia IP en `--peer` | `--peer` lleva la IP de la **otra** PC |
| Banner: **¡CONFLICTO!** con la IP WAN | Las **dos PCs levantaron la misma sede** | Una PC debe correr `riobamba` y la otra `quito` |
| `RTNETLINK answers: File exists`, "restos de una corrida anterior", nodos que no arrancan | Basura de una corrida anterior que se cerró mal | `sudo mn -c` (o acepta cuando el preflight lo ofrece) |
| "Ya hay una sede corriendo en esta PC" | Hay otra sesión de `sede.sh` abierta | Ciérrala con `exit` |
| "se solapa con ..." en el preflight | Tu PC ya usa una red 172.16.x (VPN, Docker, etc.) | Cambia las redes en `config/sedes.yaml` en **las dos PCs** |
| Otra interfaz VXLAN usa el puerto 4789 | Docker Swarm u otra práctica | Bórrala (`sudo ip link del <nombre>`) o detén ese servicio |
| `hr1 ping hq1` dice "unknown host" | En modo de dos PCs, `hq1` no existe en tu Mininet | Usa la IP: `hr1 ping 172.16.20.10` |
| La web dice **"Quito desconectada"** | La sede de Quito no está corriendo, o no llega al puerto 8080/tcp de la PC de Riobamba | En Quito: `curl http://<IP_PC_Riobamba>:8080/api/estado`. En Riobamba: `sudo ufw allow 8080/tcp`. El preflight de Quito avisa si no responde |
| "El puerto 8080/tcp ya está en uso" | Otro programa (Docker, otro servidor) usa el 8080 | Detenlo, o cambia `web.puerto_publico` en `config/sedes.yaml` en **las dos PCs** |
| La página no carga en la otra PC | Firewall de la PC de Riobamba | `sudo ufw allow 8080/tcp` (sede.sh lo ofrece) |
| Con VPN el túnel no levanta | El peer no es la IP de la VPN, o la VPN está caída | Usa la IP `100.x` (Tailscale/NetBird) y confirma `ping <IP_VPN>` fuera de Mininet |

---

## 8. Detalles técnicos

- **VXLAN y no GRE:** VXLAN viaja sobre UDP (4789), así que atraviesa firewalls, NAT y
  VPNs overlay. GRE es el protocolo IP 47 y muchos equipos lo descartan.
  `sede.sh` ejecuta:
  `ovs-vsctl add-port s-wan vx0 -- set interface vx0 type=vxlan options:remote_ip=<peer> options:key=1020`.
- **MTU:** VXLAN agrega 50 bytes (14 Ethernet + 20 IP + 8 UDP + 8 VXLAN). Con
  `ip route get <peer>` se detecta la interfaz por la que se llega al peer (también la
  de una VPN, porque respeta el policy routing). Todas las interfaces de Mininet quedan
  con `MTU = MTU_underlay − 50`: 1500 → 1450 en LAN y 1280 → 1230 en NetBird/Tailscale.
- **Enlace WAN (TCLink):** `bw` y `delay` se aplican en la salida de cada router hacia
  `s-wan`. Así cada sentido tiene exactamente `delay` y el **RTT entre sedes es 2 × delay**
  (10 ms por defecto), igual en demo que entre dos PCs. Con `wan ...` en el CLI cambias
  solo el sentido de salida de **tu** PC. Para cambiar los dos sentidos, hazlo en ambas.
- **Controlador:** sin `--controller` los switches son `OVSBridge` (standalone). Con
  `--controller IP:PUERTO` se usan `OVSSwitch` conectados al controlador remoto
  (OpenFlow 1.0/1.3) con `fail-mode standalone`. Cada switch tiene un `dpid` distinto
  en las dos sedes (`config/sedes.yaml`), para que un controlador único no los confunda.
- **Archivos:**

| Archivo | Función |
|---|---|
| `install.sh` | instala dependencias y hace el self-test |
| `sede.sh` | preflight + levantar sede + limpieza |
| `topologia.py` | topología con la API de Python de Mininet, CLI con comandos extra |
| `verificar.sh` | pruebas automáticas (ping, MTU, traceroute, iperf3) |
| `diagnostico.sh` | información para depurar |
| `web/` | interfaz gráfica: `app.py` (Flask) y `static/` (HTML, JS, Cytoscape) |
| `lib/recolector.py` | hilo que envía el estado de cada sede a la interfaz web |
| `config/sedes.yaml` | toda la configuración |
| `lib/` | código compartido |
| `GUIA_PRACTICA.md` | actividades y preguntas para el informe |
