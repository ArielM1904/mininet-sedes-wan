# Guía de práctica: enlace WAN Riobamba ↔ Quito

## Objetivos

1. Construir dos redes LAN enrutadas en sedes distintas y unirlas por un enlace WAN emulado.
2. Comprender el encapsulamiento VXLAN (overlay) sobre una red real (underlay) y su efecto en el MTU.
3. Medir latencia y throughput entre sedes, y observar el efecto del retardo y el ancho de banda.
4. Observar qué ocurre cuando cae el enlace WAN.

Preparación: sigue el README hasta tener `mininet-riobamba>` y `mininet-quito>` en las dos PCs.
(Sin segunda PC: `sudo ./sede.sh demo`.)

## Actividades

**A1. Conectividad.** Desde Riobamba:
```
hr1 ping -c 5 172.16.10.1      # gateway local
hr1 ping -c 5 172.16.255.2     # router remoto (cruza el túnel)
hr1 ping -c 5 172.16.20.10     # host remoto
```
Anota el RTT de cada caso. Repite desde Quito hacia `172.16.10.10`.

**A2. Ruta.** `hr1 traceroute -n 172.16.20.10`. Identifica cada salto (r-rio → r-uio → hq1).
Revisa las tablas: `r-rio ip route` y `r-uio ip route` (en la otra PC).

**A3. Encapsulamiento.** En otra terminal de la PC de Riobamba:
`sudo ./diagnostico.sh` y, mientras haces ping desde el CLI,
`sudo tcpdump -n -i <interfaz_física> udp port 4789 -c 5 -v`.
Identifica las IPs externas (PCs) e internas (hosts de Mininet) y el VNI.

**A4. MTU.** `hr1 ping -c 2 -M do -s 1422 172.16.20.10` (1422 + 28 = 1450). Luego prueba
con `-s 1423`. Explica el resultado. Mira el MTU con `hr1 ip link`.

**A5. Throughput con el enlace por defecto (100 Mbps, 5 ms).**
`hr1 iperf3 -c 172.16.20.10 -t 10` (el servidor ya corre en hq1). Anota el resultado.

**A6. Sin retardo y con más retardo.** En **ambas** PCs:
```
wan delay 0          # sin retardo
hr1 iperf3 -c 172.16.20.10 -t 10
hr1 ping -c 5 172.16.20.10
wan delay 50ms       # 50 ms por sentido
hr1 iperf3 -c 172.16.20.10 -t 10
hr1 ping -c 5 172.16.20.10
wan delay 5ms bw 10  # 10 Mbps
hr1 iperf3 -c 172.16.20.10 -t 10
```
(Alternativa: salir y relanzar con `sudo ./sede.sh riobamba --peer ... --delay 50ms`.)

**A7. Caída del enlace WAN.** El CLI ejecuta un comando a la vez, así que deja un
ping de 30 s corriendo en segundo plano y luego corta el enlace:
```
hr1 ping -c 150 -i 0.2 172.16.20.10 > /tmp/ping_wan.txt 2>&1 &
link r-rio s-wan down      # espera unos 10 s
link r-rio s-wan up
verificar                  # ¿se recupera todo?
hr1 tail -4 /tmp/ping_wan.txt   # cuando hayan pasado los 30 s
```
Anota cuántos paquetes se perdieron y si la conectividad volvió sola. Repite cortando
el enlace en la otra sede (`link r-uio s-wan down` en Quito).

**A8. Interfaz web.** Abre `http://<IP_PC_Riobamba>:8080` en las dos PCs. Repite A5 y A7
mirando la página: ¿cuánto tráfico marca el enlace WAN durante iperf3? ¿Qué le pasa al RTT
mientras corre iperf3? ¿Cuánto tarda en ponerse rojo el enlace? Cierra la sede de Quito y
observa el aviso "Quito desconectada". Desde Quito: `hq1 curl -s http://172.16.10.100`.

**A9. Verificación final.** `verificar` en ambas sedes. Adjunta la salida al informe.

## Preguntas para el informe

1. Dibuja la topología completa con todas las IPs, incluyendo las IPs reales de las PCs.
2. ¿Por qué cada sede necesita una ruta estática? ¿Qué pasaría si `r-uio` no tuviera la
   ruta hacia 172.16.10.0/24?
3. ¿Por qué el traceroute muestra 172.16.255.2 y no la IP de la PC de Quito?
4. ¿Qué cabeceras agrega VXLAN y por qué eso obliga a bajar el MTU a 1450 (o 1230 sobre
   una VPN)? ¿Por qué un ping pequeño funciona aunque el MTU esté mal, pero iperf3 se cuelga?
5. Compara el RTT medido con el retardo configurado. ¿Por qué el RTT es ≈ 2 × delay?
6. ¿Cómo cambió el throughput de iperf3 con 0 ms, 5 ms y 50 ms de retardo? Relaciónalo
   con el producto ancho de banda × retardo y la ventana de TCP.
7. ¿Qué observaste al tumbar el enlace WAN? ¿Hay algún mecanismo que reencamine el tráfico?
   Propón cómo dar redundancia (segundo enlace, enrutamiento dinámico como OSPF).
8. ¿Por qué se eligió VXLAN (UDP) y no GRE para unir las dos PCs? ¿Qué cambia si las PCs
   están detrás de NAT?
9. ¿Por qué el RTT entre r-rio y r-uio sube tanto mientras corre iperf3 (ver la interfaz web)?
   Investiga el término *bufferbloat*.
10. La interfaz web se publica con una IP de gestión (172.16.10.254) y un proxy en el puerto 8080.
   ¿Por qué no basta con abrir http://172.16.10.100 desde el navegador de la PC?
11. ¿Qué hace un switch OVS en modo *standalone*? ¿Qué cambiaría al conectar un
   controlador SDN con `--controller`?
