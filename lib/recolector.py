"""Hilo que recoge el estado de la(s) sede(s) local(es) y lo envía por POST
al servidor web de la práctica (srv-web).

Usa node.popen() (procesos aparte dentro del namespace de cada nodo) y no
node.cmd(), para no chocar con el CLI de Mininet que usa la shell del nodo.
"""

import json
import re
import subprocess
import threading
import time
import urllib.request

from lib.comun import otra_sede


def _clave_enlace(a, b):
    return '|'.join(sorted((a, b)))


def _parse_ip_link(texto):
    """Salida de 'ip -o link' -> {intf: True si está UP y con portadora}."""
    estado = {}
    for linea in texto.splitlines():
        m = re.match(r'\d+:\s+([^:@]+)(?:@\S+)?:\s+<([^>]*)>', linea)
        if m:
            flags = m.group(2).split(',')
            estado[m.group(1)] = 'UP' in flags and 'LOWER_UP' in flags
    return estado


class Recolector(threading.Thread):
    def __init__(self, net, cfg, sedes, modo, url_base, peer=None, mtu=None,
                 proceso_web=None, ip_pc=None):
        super().__init__(daemon=True, name='recolector')
        self.net, self.cfg, self.sedes, self.modo = net, cfg, sedes, modo
        self.url_base = url_base.rstrip('/')
        self.peer, self.mtu, self.ip_pc = peer, mtu, ip_pc
        self.proceso_web = proceso_web      # Popen de Flask (solo en la sede web)
        self.intervalo = float(cfg['web'].get('intervalo_s', 2))
        self.parar = threading.Event()
        self.previo = {}                    # sede -> (t, rx_bytes, tx_bytes)
        self.ultimo_error = None
        self.envios_ok = 0

    # ------------------------------------------------------------------
    def detener(self):
        self.parar.set()
        self.join(timeout=5)

    def run(self):
        while not self.parar.is_set():
            t0 = time.time()
            for sede in self.sedes:
                try:
                    self._enviar(sede, self.recoger(sede))
                    self.envios_ok += 1
                    self.ultimo_error = None
                except Exception as e:  # noqa: BLE001 (nunca debe morir el hilo)
                    self.ultimo_error = f'{type(e).__name__}: {e}'
            self.parar.wait(max(0.2, self.intervalo - (time.time() - t0)))

    # ------------------------------------------------------------------
    def _nodos_de(self, sede):
        """Nombres de nodos de Mininet que pertenecen a la sede."""
        s = self.cfg['sedes'][sede]
        nombres = [s['router']['nombre'], s['switch']['nombre']]
        nombres += [h['nombre'] for h in s['hosts']]
        if self.cfg['web']['sede'] == sede:
            nombres.append(self.cfg['web']['nodo'])
        # en demo hay un único switch WAN; lo reporta la primera sede
        if self.modo != 'demo' or sede == self.sedes[0]:
            nombres.append(self.cfg['wan']['switch'])
        return [n for n in nombres if n in self.net]

    def _popen_salida(self, nodo, cmd, timeout=3):
        p = nodo.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            out, _ = p.communicate()
        return out.decode(errors='replace') if isinstance(out, bytes) else out

    def recoger(self, sede):
        cfg, net = self.cfg, self.net
        s = cfg['sedes'][sede]
        remota = cfg['sedes'][otra_sede(sede)]
        router = net.get(s['router']['nombre'])
        wan_if = f"{s['router']['nombre']}-eth1"

        # RTT r-local -> r-remoto (se lanza primero y se recoge al final)
        ping = router.popen(['ping', '-c', '1', '-W', '1', remota['router']['ip_wan']],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        propios = self._nodos_de(sede)
        bridges = set(subprocess.run(['ovs-vsctl', '--timeout=2', 'list-br'],
                                     capture_output=True, text=True).stdout.split())
        raiz = _parse_ip_link(subprocess.run(['ip', '-o', 'link'], capture_output=True,
                                             text=True).stdout)
        # Las interfaces de los switches viven en el namespace raíz: se leen todas
        # (en demo el s-wan lo "posee" Riobamba pero Quito también tiene un puerto ahí)
        intfs, nodos = dict(raiz), {}
        for nombre in propios:
            nodo = net.get(nombre)
            if nombre in [sw.name for sw in net.switches]:
                nodos[nombre] = nombre in bridges
            else:
                vivo = nodo.shell is not None and nodo.shell.poll() is None
                estado = _parse_ip_link(self._popen_salida(nodo, ['ip', '-o', 'link'])) if vivo else {}
                intfs.update(estado)
                arriba = vivo and any(v for k, v in estado.items() if k != 'lo')
                if nombre == cfg['web']['nodo'] and self.proceso_web is not None:
                    arriba = arriba and self.proceso_web.poll() is None
                nodos[nombre] = arriba

        enlaces = {}
        for link in net.links:
            a, b = link.intf1.node.name, link.intf2.node.name
            if a in propios or b in propios:
                dueño = a if a != cfg['wan']['switch'] else b
                if dueño in propios:
                    enlaces[_clave_enlace(a, b)] = bool(intfs.get(link.intf1.name)
                                                        and intfs.get(link.intf2.name))

        # Tráfico del enlace WAN (bytes del lado del router)
        wan = {'rx_bps': None, 'tx_bps': None}
        try:
            datos = json.loads(self._popen_salida(router, ['ip', '-s', '-j', 'link', 'show',
                                                           'dev', wan_if]))[0]
            st = datos.get('stats64') or datos.get('stats')
            rx, tx, ahora = st['rx']['bytes'], st['tx']['bytes'], time.time()
            if sede in self.previo:
                t0, rx0, tx0 = self.previo[sede]
                dt = max(ahora - t0, 1e-3)
                wan = {'rx_bps': max(0, (rx - rx0) * 8 / dt), 'tx_bps': max(0, (tx - tx0) * 8 / dt)}
            self.previo[sede] = (ahora, rx, tx)
        except (ValueError, KeyError, IndexError):
            pass

        vxlan = None
        if self.modo != 'demo':
            puerto = cfg['vxlan']['puerto_ovs']
            r = subprocess.run(['ovs-vsctl', '--timeout=2', 'get', 'interface', puerto,
                                'link_state', 'ofport', 'error'], capture_output=True, text=True)
            if r.returncode == 0:
                lineas = (r.stdout.splitlines() + ['', '', ''])[:3]
                vxlan = {'existe': True, 'link_state': lineas[0].strip('"'),
                         'ofport': lineas[1], 'error': lineas[2].strip('"[]'),
                         'remote_ip': self.peer}
            else:
                vxlan = {'existe': False, 'link_state': 'ausente', 'remote_ip': self.peer}

        try:
            out, _ = ping.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            ping.kill()
            out, _ = ping.communicate()
        m = re.search(r'time=([\d.]+)', out.decode(errors='replace') if isinstance(out, bytes) else out)
        rtt = float(m.group(1)) if m else None

        return {'sede': sede, 'modo': self.modo, 'ts': time.time(),
                'nodos': nodos, 'enlaces': enlaces, 'vxlan': vxlan,
                'rtt_ms': rtt, 'wan': wan, 'wan_intf': wan_if,
                'mtu': self.mtu, 'peer': self.peer, 'pc': self.ip_pc}

    def _enviar(self, sede, datos):
        req = urllib.request.Request(f'{self.url_base}/api/estado/{sede}',
                                     data=json.dumps(datos).encode(),
                                     headers={'Content-Type': 'application/json'},
                                     method='POST')
        with urllib.request.urlopen(req, timeout=2) as r:
            r.read()
