#!/usr/bin/env python3
"""Interfaz gráfica de la práctica Riobamba <-> Quito.

Corre dentro del host srv-web de Mininet (172.16.10.100:80). Las sedes le
envían su estado con POST /api/estado/<sede> cada ~2 s; el navegador lee
GET /api/estado y dibuja la topología (Cytoscape.js incluido en static/).

Sin autenticación: es para uso de laboratorio.
"""

import argparse
import logging
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.dont_write_bytecode = True
from flask import Flask, jsonify, request, send_from_directory  # noqa: E402

from lib.comun import SEDES, cargar_config  # noqa: E402

ESTATICOS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
app = Flask(__name__, static_folder=ESTATICOS, static_url_path='/static')
CFG = None
REPORTES = {}            # sede -> {'recibido': epoch, 'datos': {...}}
CANDADO = threading.Lock()


# ----------------------------------------------------------------------
# Rutas
# ----------------------------------------------------------------------
@app.get('/')
def inicio():
    return send_from_directory(ESTATICOS, 'index.html')


@app.post('/api/estado/<sede>')
def recibir(sede):
    if sede not in SEDES:
        return jsonify(error=f'sede desconocida: {sede}'), 404
    datos = request.get_json(silent=True)
    if not isinstance(datos, dict):
        return jsonify(error='se esperaba un objeto JSON'), 400
    datos['sede'] = sede
    with CANDADO:
        REPORTES[sede] = {'recibido': time.time(), 'origen': request.remote_addr,
                          'datos': datos}
    return jsonify(ok=True)


@app.get('/api/estado')
def estado():
    return jsonify(construir_estado())


# ----------------------------------------------------------------------
# Estado y grafo
# ----------------------------------------------------------------------
def construir_estado():
    ahora = time.time()
    limite = float(CFG['web'].get('desconectada_s', 7))
    with CANDADO:
        reportes = {k: dict(v) for k, v in REPORTES.items()}

    sedes, frescos = {}, {}
    for sede in SEDES:
        r = reportes.get(sede)
        info = {'titulo': CFG['sedes'][sede]['titulo'], 'lan': CFG['sedes'][sede]['lan'],
                'conectada': False, 'edad_s': None, 'ultimo_reporte': None,
                'origen': None, 'reporte': None}
        if r:
            edad = ahora - r['recibido']
            info.update(conectada=edad <= limite, edad_s=round(edad, 1),
                        ultimo_reporte=time.strftime('%H:%M:%S', time.localtime(r['recibido'])),
                        origen=r['origen'], reporte=r['datos'])
            if edad <= limite:
                frescos[sede] = r['datos']
        sedes[sede] = info

    modo = 'desconocido'
    if reportes:
        modo = max(reportes.values(), key=lambda r: r['recibido'])['datos'].get('modo', modo)

    elementos, resumen = construir_grafo(frescos, modo)
    return {'generado': time.strftime('%H:%M:%S'), 'modo': modo, 'sedes': sedes,
            'resumen': resumen, 'grafo': elementos,
            'wan': {'bw_mbps': CFG['wan']['bw_mbps'], 'delay': CFG['wan']['delay']},
            'refresco_s': 2}


def _estado(valor):
    return 'sin-datos' if valor is None else ('arriba' if valor else 'abajo')


def construir_grafo(frescos, modo):
    """Elementos de Cytoscape con posiciones fijas y estado de cada uno."""
    demo = modo == 'demo'
    sw_wan = CFG['wan']['switch']
    web = CFG['web']
    el, nodos_estado = [], {}

    def id_nodo(sede, nombre):
        if nombre == sw_wan:
            return f'{sw_wan}@riobamba' if demo else f'{sw_wan}@{sede}'
        return nombre

    # Posiciones: Riobamba a la izquierda, Quito espejado a la derecha
    def x(sede, col):
        return col if sede == 'riobamba' else 1100 - col

    for sede in SEDES:
        s = CFG['sedes'][sede]
        rep = frescos.get(sede)
        estado_nodos = (rep or {}).get('nodos', {})
        el.append({'data': {'id': f'sede:{sede}', 'label': f"{s['titulo']}  {s['lan']}",
                            'tipo': 'sede'}, 'classes': 'sede'})
        lista = [(h['nombre'], h['ip'], 'host', 0, 40 + i * 90) for i, h in enumerate(s['hosts'])]
        if web['sede'] == sede:
            lista.append((web['nodo'], web['ip'], 'web', 0, 40 + len(s['hosts']) * 90))
        lista += [(s['switch']['nombre'], '', 'switch', 160, 150),
                  (s['router']['nombre'], f"{s['router']['ip_lan']} | {s['router']['ip_wan']}",
                   'router', 320, 150)]
        for nombre, ip, tipo, col, y in lista:
            st = _estado(estado_nodos.get(nombre)) if rep else 'sin-datos'
            nodos_estado[nombre] = st
            el.append({'data': {'id': nombre, 'label': f'{nombre}\n{ip}'.strip(), 'tipo': tipo,
                                'parent': f'sede:{sede}', 'estado': st},
                       'position': {'x': x(sede, col), 'y': y}, 'classes': f'{tipo} {st}'})
        # switch WAN (en demo uno solo, al centro)
        if not demo or sede == 'riobamba':
            st = _estado(estado_nodos.get(sw_wan)) if rep else 'sin-datos'
            el.append({'data': {'id': id_nodo(sede, sw_wan), 'label': sw_wan, 'tipo': 'switch',
                                'estado': st},
                       'position': {'x': 550 if demo else x(sede, 460), 'y': 150},
                       'classes': f'switch wan {st}'})

    resumen_wan, rtts = [], []
    for sede in SEDES:
        s = CFG['sedes'][sede]
        rep = frescos.get(sede)
        enl = (rep or {}).get('enlaces', {})
        router, sw = s['router']['nombre'], s['switch']['nombre']
        pares = [(h['nombre'], sw) for h in s['hosts']] + [(sw, router)]
        if web['sede'] == sede:
            pares.append((web['nodo'], sw))
        for a, b in pares:
            clave = '|'.join(sorted((a, b)))
            st = _estado(enl.get(clave)) if rep else 'sin-datos'
            el.append({'data': {'id': f'e:{clave}', 'source': a, 'target': b, 'estado': st,
                                'label': ''}, 'classes': f'lan {st}'})
        # enlace router -- s-wan (TCLink)
        clave = '|'.join(sorted((router, sw_wan)))
        st = _estado(enl.get(clave)) if rep else 'sin-datos'
        resumen_wan.append(st)
        wan = (rep or {}).get('wan') or {}
        etiqueta = ''
        if wan.get('tx_bps') is not None:
            etiqueta = f"↑ {_bps(wan['tx_bps'])}  ↓ {_bps(wan['rx_bps'])}"
        el.append({'data': {'id': f'e:{sede}:{clave}', 'source': router,
                            'target': id_nodo(sede, sw_wan), 'estado': st, 'label': etiqueta},
                   'classes': f'wan {st}'})
        if rep and rep.get('rtt_ms') is not None:
            rtts.append(rep['rtt_ms'])

    # Túnel VXLAN entre los dos s-wan (solo en modo distribuido)
    tunel = None
    if not demo:
        if not frescos:
            tunel = 'sin-datos'
        elif rtts:
            tunel = 'arriba'
        else:
            tunel = 'abajo'
        vx = {s: (frescos.get(s) or {}).get('vxlan') for s in SEDES}
        partes = [f"{CFG['vxlan']['puerto_ovs']} VXLAN VNI {CFG['vxlan']['vni']}"]
        if rtts:
            partes.append(f'RTT {min(rtts):.1f} ms')
        el.append({'data': {'id': 'e:tunel', 'source': f'{sw_wan}@riobamba',
                            'target': f'{sw_wan}@quito', 'estado': tunel,
                            'label': ' · '.join(partes), 'vxlan': vx},
                   'classes': f'tunel {tunel}'})

    # Resumen del WAN: caído si algún tramo conocido está abajo
    tramos = [t for t in resumen_wan + ([tunel] if tunel else []) if t != 'sin-datos']
    if frescos and not rtts:
        tramos.append('abajo')
    if any(t == 'abajo' for t in tramos):
        wan_global = 'caido'
    elif tramos and rtts:
        wan_global = 'arriba'
    else:
        wan_global = 'desconocido'
    resumen = {'wan': wan_global, 'tunel': tunel,
               'rtt_ms': round(min(rtts), 2) if rtts else None,
               'nodos': nodos_estado}
    return el, resumen


def _bps(v):
    if v is None:
        return '—'
    for unidad, f in (('Gbit/s', 1e9), ('Mbit/s', 1e6), ('kbit/s', 1e3)):
        if v >= f:
            return f'{v / f:.1f} {unidad}'
    return f'{v:.0f} bit/s'


def main():
    global CFG
    ap = argparse.ArgumentParser()
    ap.add_argument('--config')
    ap.add_argument('--host', default='0.0.0.0')
    ap.add_argument('--puerto', type=int, default=80)
    args = ap.parse_args()
    CFG = cargar_config(args.config)
    logging.getLogger('werkzeug').setLevel(logging.WARNING)   # sin log por petición
    app.run(host=args.host, port=args.puerto, threaded=True, debug=False)


if __name__ == '__main__':
    main()
