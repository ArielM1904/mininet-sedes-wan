"""Pruebas de extremo a extremo entre sedes (ping, MTU, traceroute, iperf3).

Se usa de dos formas:
  * desde el CLI de Mininet:   verificar
  * desde otra terminal:       sudo ./verificar.sh
En ambos casos los comandos se ejecutan dentro del namespace de red de cada
nodo de Mininet (con nsenter), usando los PIDs de los nodos.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lib.comun import cargar_config, leer_estado, otra_sede  # noqa: E402

VERDE, ROJO, AMARILLO, NEGRITA, FIN = ('\033[32m', '\033[31m', '\033[33m',
                                       '\033[1m', '\033[0m')


def _color(txt, c):
    return f'{c}{txt}{FIN}' if sys.stdout.isatty() else txt


def ejecutar(pid, cmd, timeout=30):
    """Ejecuta cmd dentro del namespace de red del proceso pid."""
    try:
        p = subprocess.run(['nsenter', '-t', str(pid), '-n', '--', 'sh', '-c', cmd],
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired:
        return 124, f'(tiempo agotado tras {timeout}s)'


def _rtt(salida):
    m = re.search(r'= [\d.]+/([\d.]+)/', salida)
    return f'{float(m.group(1)):.1f} ms' if m else 'sin respuesta'


def _perdida(salida):
    m = re.search(r'(\d+(?:\.\d+)?)% packet loss', salida)
    return float(m.group(1)) if m else 100.0


class Reporte:
    def __init__(self, imprimir):
        self.imprimir = imprimir
        self.resultados = []

    def registrar(self, nombre, ok, detalle=''):
        self.resultados.append((nombre, ok))
        marca = _color('[PASA] ', VERDE) if ok else _color('[FALLA]', ROJO)
        self.imprimir(f'  {marca} {nombre}' + (f' — {detalle}' if detalle else ''))
        return ok

    def pista(self, texto):
        self.imprimir(_color(f'          ↳ {texto}', AMARILLO))


def verificar(cfg, pids, desde, mtu, imprimir=print, segundos_iperf=5):
    """Corre todas las pruebas desde la sede `desde` hacia la otra.

    Devuelve True si todo pasó.
    """
    hacia = otra_sede(desde)
    L, R = cfg['sedes'][desde], cfg['sedes'][hacia]
    cliente = L['hosts'][0]['nombre']
    ip_srv = next(h['ip'] for h in R['hosts'] if h['nombre'] == R['servidor_iperf'])
    pid = pids[cliente]
    rep = Reporte(imprimir)
    retardo = cfg['wan'].get('delay')

    imprimir(_color(f'\n=== Verificación {L["titulo"]} -> {R["titulo"]} '
                    f'(cliente {cliente}, MTU {mtu}) ===', NEGRITA))

    # 1. Gateway local
    rc, out = ejecutar(pid, f'ping -c 2 -W 1 {L["router"]["ip_lan"]}')
    rep.registrar(f'{cliente} -> gateway local {L["router"]["nombre"]} '
                  f'({L["router"]["ip_lan"]})', rc == 0)

    # 2. Router remoto por la WAN (cruza el túnel VXLAN)
    rc, out = ejecutar(pid, f'ping -c 3 -W 2 {R["router"]["ip_wan"]}')
    ok_wan = rep.registrar(f'{cliente} -> router remoto {R["router"]["nombre"]} '
                           f'({R["router"]["ip_wan"]})', rc == 0,
                           f'RTT medio {_rtt(out)}' if rc == 0 else
                           f'{_perdida(out):.0f}% de pérdida')
    if not ok_wan:
        rep.pista(f'¿La otra PC tiene levantada la sede {R["titulo"]}? '
                  'Revisa 4789/udp en ambos firewalls y corre sudo ./diagnostico.sh')

    # 3. Todos los hosts remotos
    ok_hosts = True
    for h in R['hosts']:
        rc, out = ejecutar(pid, f'ping -c 3 -W 2 {h["ip"]}')
        ok_hosts = rep.registrar(f'{cliente} -> {h["nombre"]} ({h["ip"]})', rc == 0,
                                 f'RTT medio {_rtt(out)}, {_perdida(out):.0f}% pérdida'
                                 ) and ok_hosts
    if ok_wan and not ok_hosts:
        rep.pista(f'El router remoto responde pero su LAN no: revisa las rutas '
                  f'({L["router"]["nombre"]} ip route / {R["router"]["nombre"]} ip route).')

    # 4. Paquete del tamaño exacto del MTU con DF (detecta problemas de MTU)
    tam = mtu - 28
    rc, out = ejecutar(pid, f'ping -c 2 -W 2 -M do -s {tam} {ip_srv}')
    if not rep.registrar(f'ping de {mtu} bytes sin fragmentar (DF) a {ip_srv}', rc == 0):
        if ok_hosts:
            rep.pista('Los pings chicos pasan pero los grandes no: problema de MTU. '
                      'Las dos PCs deben usar el mismo MTU (mira el banner) '
                      'o fuerza uno menor con --mtu.')

    # 5. Traceroute: r-local -> r-remoto -> host
    esperado = [L['router']['ip_lan'], R['router']['ip_wan'], ip_srv]
    rc, out = ejecutar(pid, f'traceroute -n -q 1 -w 2 -m 6 {ip_srv}', timeout=40)
    saltos = re.findall(r'^\s*\d+\s+(\S+)', out, re.M)
    rep.registrar(f'traceroute a {ip_srv}', saltos == esperado,
                  ' -> '.join(saltos) + ('' if saltos == esperado
                                         else f'  (esperado: {" -> ".join(esperado)})'))

    # 6. iperf3 (el servidor lo deja corriendo la otra sede al arrancar)
    datos, out = None, ''
    for _ in range(3):
        rc, out = ejecutar(pid, f'iperf3 -c {ip_srv} -t {segundos_iperf} -J',
                           timeout=segundos_iperf + 20)
        try:
            datos = json.loads(out[out.find('{'):]) if '{' in out else None
        except json.JSONDecodeError:
            datos = None
        if datos and 'error' not in datos:
            break
        time.sleep(2)  # servidor ocupado: reintentar
    mbps = None
    if datos and 'error' not in datos:
        mbps = datos['end']['sum_received']['bits_per_second'] / 1e6
    detalle = (f'{mbps:.1f} Mbps (configurado {cfg["wan"]["bw_mbps"]} Mbps)' if mbps
               else (datos or {}).get('error', out.strip()[-150:]))
    if not rep.registrar(f'iperf3 {cliente} -> {R["servidor_iperf"]} ({segundos_iperf}s)',
                         bool(mbps and mbps > 1), detalle):
        if ok_hosts:
            rep.pista('Si el ping pasa pero iperf3 se cuelga casi siempre es MTU. '
                      f'¿Está corriendo "iperf3 -s" en {R["servidor_iperf"]}?')

    total, buenos = len(rep.resultados), sum(ok for _, ok in rep.resultados)
    resumen = f'RESULTADO {L["titulo"]} -> {R["titulo"]}: {buenos}/{total} pruebas pasaron'
    if retardo:
        resumen += f'  (RTT esperado ≈ 2 × {retardo} en la WAN)'
    imprimir(_color(resumen, VERDE if buenos == total else ROJO))
    return buenos == total


def main():
    ap = argparse.ArgumentParser(description='Verifica la conectividad entre sedes.')
    ap.add_argument('--desde', choices=['riobamba', 'quito'],
                    help='sede de origen (por defecto la sede local; en demo, ambas)')
    ap.add_argument('--segundos', type=int, default=5, help='duración de iperf3')
    args = ap.parse_args()

    estado = leer_estado()
    if not estado:
        print('No hay ninguna sede corriendo. Primero: sudo ./sede.sh <sede> --peer <IP>',
              file=sys.stderr)
        return 2
    cfg = cargar_config(estado['config'])
    pids = estado['nodos']
    origenes = [args.desde] if args.desde else estado['sedes_locales']
    ok = True
    for desde in origenes:
        if desde not in estado['sedes_locales']:
            print(f'La sede {desde} no corre en esta PC.', file=sys.stderr)
            return 2
        ok = verificar(cfg, pids, desde, estado['mtu'], segundos_iperf=args.segundos) and ok
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
