"""Pruebas lanzadas desde la interfaz web (ping, traceroute, HTTP, iperf3, cortar el WAN).

Flujo:  navegador --POST /api/acciones--> app Flask (cola por sede)
        Ejecutor (hilo en topologia.py de cada PC) --toma--> corre el comando en el
        nodo de Mininet con node.popen() --envía la salida--> app --> navegador.

La app no puede ejecutar nada en los hosts (corre dentro de srv-web y los de Quito
están en otra PC): por eso cada sede ejecuta sus propias órdenes.

Sin shell: cada orden se convierte en una lista de argumentos fija, y el destino
solo puede ser una IPv4, un nombre de nodo o un nombre de dominio.
"""

import ipaddress
import json
import re
import shlex
import subprocess
import threading
import time
import urllib.request

from lib.comun import SEDES, otra_sede

TIPOS = ('ping', 'traceroute', 'http', 'iperf', 'wan')
LIMITE_SALIDA = 20000          # bytes de salida que se guardan por orden
DURACION_MAX = 40              # s: se mata el comando si tarda más
_RE_NOMBRE = re.compile(r'[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*')


class OrdenInvalida(ValueError):
    pass


def nodos_config(cfg):
    """{nombre: {'sede', 'ip', 'tipo'}} de los nodos desde los que se puede lanzar una prueba."""
    nodos = {}
    for sede in SEDES:
        s = cfg['sedes'][sede]
        for h in s['hosts']:
            nodos[h['nombre']] = {'sede': sede, 'ip': h['ip'], 'tipo': 'host'}
        r = s['router']
        nodos[r['nombre']] = {'sede': sede, 'ip': r['ip_lan'], 'tipo': 'router',
                              'ip_wan': r['ip_wan']}
        if cfg['web']['sede'] == sede:
            nodos[cfg['web']['nodo']] = {'sede': sede, 'ip': cfg['web']['ip'], 'tipo': 'web'}
    return nodos


def _entero(valor, nombre, minimo, maximo, defecto):
    if valor in (None, ''):
        return defecto
    try:
        n = int(valor)
    except (TypeError, ValueError):
        raise OrdenInvalida(f'{nombre} debe ser un número') from None
    if not minimo <= n <= maximo:
        raise OrdenInvalida(f'{nombre} debe estar entre {minimo} y {maximo}')
    return n


def _destino(cfg, valor):
    """Nombre de nodo -> su IP; IPv4 o dominio tal cual. Nunca empieza con '-'."""
    d = str(valor or '').strip().lower()
    for prefijo in ('http://', 'https://'):
        d = d.removeprefix(prefijo)
    d = d.rstrip('/')
    if not d:
        raise OrdenInvalida('falta el destino')
    nodos = nodos_config(cfg)
    if d in nodos:
        return nodos[d]['ip']
    try:
        return str(ipaddress.IPv4Address(d))
    except ValueError:
        pass
    if len(d) <= 253 and _RE_NOMBRE.fullmatch(d):
        return d
    raise OrdenInvalida(f'destino no válido: {valor!r} (usa una IP, un nodo o un dominio)')


def validar(cfg, datos):
    """Valida lo que envía el navegador. Devuelve la orden normalizada (con 'sede')."""
    if not isinstance(datos, dict):
        raise OrdenInvalida('se esperaba un objeto JSON')
    tipo = datos.get('tipo')
    if tipo not in TIPOS:
        raise OrdenInvalida(f"tipo desconocido (válidos: {', '.join(TIPOS)})")
    if tipo == 'wan':
        sede = datos.get('sede')
        if sede not in SEDES:
            raise OrdenInvalida('sede desconocida')
        if datos.get('enlace') not in ('up', 'down'):
            raise OrdenInvalida("enlace debe ser 'up' o 'down'")
        return {'tipo': 'wan', 'sede': sede, 'enlace': datos['enlace'],
                'origen': cfg['sedes'][sede]['router']['nombre']}
    nodos = nodos_config(cfg)
    origen = datos.get('origen')
    if origen not in nodos:
        raise OrdenInvalida(f'origen desconocido: {origen!r}')
    destino = _destino(cfg, datos.get('destino'))
    escrito = str(datos.get('destino')).strip().lower()
    orden = {'tipo': tipo, 'origen': origen, 'sede': nodos[origen]['sede'], 'destino': destino,
             'destino_nombre': escrito if escrito in nodos else None}
    if tipo == 'ping':
        orden['cantidad'] = _entero(datos.get('cantidad'), 'cantidad', 1, 20, 4)
        orden['tamano'] = _entero(datos.get('tamano'), 'tamaño', 0, 9000, None)
        orden['df'] = bool(datos.get('df'))
    elif tipo == 'iperf':
        orden['segundos'] = _entero(datos.get('segundos'), 'segundos', 1, 15, 5)
    return orden


def comando(orden):
    """Lista de argumentos (sin shell) para una orden ya validada."""
    d, t = orden['destino'], orden['tipo']
    if not (d[:1].isalnum()):
        raise OrdenInvalida('destino no válido')
    if t == 'ping':
        cmd = ['ping', '-c', str(orden['cantidad']), '-i', '0.5', '-W', '1']
        if orden.get('tamano') is not None:
            cmd += ['-s', str(orden['tamano'])]
        if orden.get('df'):
            cmd += ['-M', 'do']
        return cmd + [d]
    if t == 'traceroute':
        return ['traceroute', '-n', '-w', '1', '-q', '1', '-m', '12', d]
    if t == 'http':
        return ['curl', '-sS', '-m', '5', '-o', '/dev/null', '-w',
                'HTTP %{http_code} · %{size_download} bytes en %{time_total} s'
                ' · servidor %{remote_ip}:%{remote_port}\\n', f'http://{d}/']
    if t == 'iperf':
        return ['iperf3', '-c', d, '-t', str(orden['segundos']), '-f', 'm', '--forceflush']
    raise OrdenInvalida(t)


def describir(orden):
    destino = orden.get('destino')
    if orden.get('destino_nombre'):
        destino = f"{orden['destino_nombre']} ({destino})"
    if orden['tipo'] == 'wan':
        return f"{'cortar' if orden['enlace'] == 'down' else 'restablecer'} WAN de {orden['origen']}"
    if orden['tipo'] == 'ping':
        extra = ''
        if orden.get('tamano') is not None:
            extra += f", {orden['tamano']} B"
        if orden.get('df'):
            extra += ', sin fragmentar'
        return f"{orden['origen']} → {destino} · ping ×{orden['cantidad']}{extra}"
    nombre = {'traceroute': 'traceroute', 'http': 'HTTP', 'iperf': 'iperf3'}[orden['tipo']]
    if orden['tipo'] == 'iperf':
        nombre += f" {orden['segundos']} s"
    return f"{orden['origen']} → {destino} · {nombre}"


# ----------------------------------------------------------------------
# Ejecutor (corre en topologia.py, con acceso a los nodos de Mininet)
# ----------------------------------------------------------------------
class Ejecutor(threading.Thread):
    def __init__(self, net, cfg, sedes, url_base, intervalo=0.5):
        super().__init__(daemon=True, name='ejecutor-web')
        self.net, self.cfg, self.sedes = net, cfg, sedes
        self.url_base = url_base.rstrip('/')
        self.intervalo = intervalo
        self.parar = threading.Event()

    def detener(self):
        self.parar.set()
        self.join(timeout=3)

    def run(self):
        while not self.parar.is_set():
            for sede in self.sedes:
                try:
                    for orden in self._post(f'/api/acciones/tomar/{sede}', {}).get('acciones', []):
                        threading.Thread(target=self._ejecutar, args=(orden,), daemon=True).start()
                except Exception:  # noqa: BLE001 (servidor caído: se reintenta)
                    pass
            self.parar.wait(self.intervalo)

    def _post(self, ruta, datos):
        req = urllib.request.Request(self.url_base + ruta, data=json.dumps(datos).encode(),
                                     headers={'Content-Type': 'application/json'}, method='POST')
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read() or b'{}')

    def _informar(self, orden, salida, terminado=False, codigo=None):
        try:
            self._post(f"/api/acciones/{orden['id']}/salida",
                       {'salida': salida[-LIMITE_SALIDA:], 'terminado': terminado,
                        'codigo': codigo})
        except Exception:  # noqa: BLE001
            pass

    def _ejecutar(self, orden):
        try:
            if orden['sede'] not in self.sedes or orden['origen'] not in self.net:
                raise OrdenInvalida(f"{orden['origen']} no corre en esta PC")
            if orden['tipo'] == 'wan':
                salida, codigo = self._wan(orden)
                self._informar(orden, salida, True, codigo)
            else:
                self._correr(orden, comando(orden))
        except Exception as e:  # noqa: BLE001
            self._informar(orden, f'Error: {e}\n', True, -1)

    def _correr(self, orden, cmd):
        nodo = self.net.get(orden['origen'])
        p = nodo.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        salida, ultimo, inicio = '$ ' + shlex.join(cmd) + '\n', 0.0, time.time()
        # Si se pasa de tiempo, se mata y readline() termina
        reloj = threading.Timer(DURACION_MAX, p.kill)
        reloj.start()
        try:
            for linea in iter(p.stdout.readline, b''):
                salida += linea.decode(errors='replace')
                if time.time() - ultimo > 0.4:
                    self._informar(orden, salida)
                    ultimo = time.time()
            codigo = p.wait()
        finally:
            reloj.cancel()
        if time.time() - inicio >= DURACION_MAX:
            salida += f'(cortado: pasó de {DURACION_MAX} s)\n'
        self._informar(orden, salida, True, codigo)

    def _wan(self, orden):
        """Igual que 'link <router> s-wan up|down' del CLI, sin usar la shell del nodo."""
        sede, estado = orden['sede'], orden['enlace']
        s = self.cfg['sedes'][sede]
        router = self.net.get(s['router']['nombre'])
        sw = self.net.get(self.cfg['wan']['switch'])
        enlaces = self.net.linksBetween(router, sw)
        if not enlaces:
            raise OrdenInvalida(f'no encontré el enlace {router.name} – {sw.name}')
        salida, codigo = '', 0

        def correr(nodo, cmd):
            nonlocal salida, codigo
            if nodo is router:
                p = router.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                out, rc = p.communicate(timeout=5)[0].decode(errors='replace'), p.returncode
            else:   # las interfaces de los switches OVS están en el namespace raíz
                r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                out, rc = r.stdout, r.returncode
            salida += f'$ {nodo.name}: {shlex.join(cmd)}\n{out}'
            codigo = codigo or rc

        for intf in (enlaces[0].intf1, enlaces[0].intf2):
            correr(intf.node, ['ip', 'link', 'set', 'dev', intf.name, estado])
        if estado == 'up':
            # Linux borró la ruta estática al caer la interfaz: se vuelve a poner
            rem = self.cfg['sedes'][otra_sede(sede)]
            correr(router, ['ip', 'route', 'replace', rem['lan'], 'via', rem['router']['ip_wan']])
        if codigo == 0:
            salida += (f"Enlace WAN de {s['titulo']} "
                       f"{'restablecido' if estado == 'up' else 'CORTADO'}. "
                       'El diagrama cambia en unos segundos.\n')
        return salida, codigo
