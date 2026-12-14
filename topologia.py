#!/usr/bin/env python3
"""Topología de la práctica Riobamba <-> Quito con Mininet.

Normalmente no se llama directo: usa sede.sh, que hace el preflight y
la limpieza. Uso directo (como root):

    python3 topologia.py --sede riobamba --peer <IP_PC_QUITO>
    python3 topologia.py --sede quito    --peer <IP_PC_RIOBAMBA>
    python3 topologia.py --sede demo     # las dos sedes en esta PC

Cada sede:  hosts -- switch LAN -- router Linux -- switch WAN (s-wan)
En modo distribuido el s-wan de cada PC lleva un puerto VXLAN hacia la
otra PC; en modo demo los dos routers comparten un único s-wan.
"""

import argparse
import functools
import ipaddress
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request

sys.dont_write_bytecode = True
RAIZ_REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, RAIZ_REPO)
from lib import navegador, verificacion  # noqa: E402
from lib.acciones import Ejecutor  # noqa: E402
from lib.recolector import Recolector  # noqa: E402
from lib.comun import (DIR_ESTADO, SEDES, ErrorConfig, borrar_estado,  # noqa: E402
                       cargar_config, detectar_underlay, guardar_estado,
                       normalizar_delay, otra_sede, prefijo)

from mininet.cli import CLI  # noqa: E402
from mininet.link import TCLink  # noqa: E402
from mininet.log import lg, output, setLogLevel  # noqa: E402
from mininet.net import Mininet  # noqa: E402
from mininet.node import Node, OVSBridge, OVSSwitch, RemoteController  # noqa: E402
from mininet.util import quietRun  # noqa: E402


TTY = sys.stdout.isatty()


def c(codigo):
    return codigo if TTY else ''


def paso(msg):
    print(c('\033[36m') + '==>' + c('\033[0m') + ' ' + msg, flush=True)


class SinAvisoHtb(logging.Filter):
    """Oculta el aviso inofensivo 'quantum of class ... is big' de tc/htb."""

    def filter(self, record):
        return 'quantum of class' not in record.getMessage()


class RouterLinux(Node):
    """Host de Mininet que reenvía paquetes (router IPv4 estático)."""

    def config(self, **params):
        super().config(**params)
        self.cmd('sysctl -qw net.ipv4.ip_forward=1')


# ----------------------------------------------------------------------
# Construcción
# ----------------------------------------------------------------------
def intf_wan(cfg, sede):
    return f"{cfg['sedes'][sede]['router']['nombre']}-eth1"


def agregar_sede(net, cfg, sede, sw_wan, shaping):
    s = cfg['sedes'][sede]
    plen = prefijo(s['lan'])
    rt = s['router']
    router = net.addHost(rt['nombre'], cls=RouterLinux, ip=None)
    sw = net.addSwitch(s['switch']['nombre'], dpid=s['switch']['dpid'])
    # eth0 = LAN, eth1 = WAN (nombres fijos para que los scripts los encuentren)
    net.addLink(router, sw, intfName1=f"{rt['nombre']}-eth0",
                params1={'ip': f"{rt['ip_lan']}/{plen}"})
    for h in s['hosts']:
        host = net.addHost(h['nombre'], ip=f"{h['ip']}/{plen}",
                           defaultRoute=f"via {rt['ip_lan']}")
        net.addLink(host, sw)
    web = cfg['web']
    if web['sede'] == sede:
        srv = net.addHost(web['nodo'], ip=f"{web['ip']}/{plen}",
                          defaultRoute=f"via {rt['ip_lan']}")
        net.addLink(srv, sw)
    # Enlace WAN con TCLink: el modelado (bw/delay) se aplica a la salida del
    # router, así cada sentido tiene exactamente `delay` y `bw` (RTT = 2*delay),
    # igual en modo demo que en modo distribuido.
    net.addLink(router, sw_wan, cls=TCLink, intfName1=intf_wan(cfg, sede),
                params1=dict(ip=f"{rt['ip_wan']}/{prefijo(cfg['wan']['red'])}", **shaping))
    return router


def rutas_estaticas(net, cfg, sede):
    remota = cfg['sedes'][otra_sede(sede)]
    router = net.get(cfg['sedes'][sede]['router']['nombre'])
    salida = router.cmd(f"ip route replace {remota['lan']} via {remota['router']['ip_wan']}")
    if salida.strip():
        raise RuntimeError(f'no pude agregar la ruta en {router}: {salida.strip()}')


def fijar_mtu(net, mtu):
    for nodo in net.hosts + net.switches:
        for intf in nodo.intfList():
            if intf.name != 'lo':
                nodo.cmd(f'ip link set dev {intf.name} mtu {mtu}')


def agregar_vxlan(cfg, peer):
    v = cfg['vxlan']
    sw, puerto = cfg['wan']['switch'], v['puerto_ovs']
    cmd = ['ovs-vsctl', '--if-exists', 'del-port', sw, puerto,
           '--', 'add-port', sw, puerto,
           '--', 'set', 'interface', puerto, 'type=vxlan',
           f'options:remote_ip={peer}', f"options:key={v['vni']}",
           f"options:dst_port={v['puerto_udp']}"]
    subprocess.run(cmd, check=True)
    time.sleep(0.5)
    ofport = subprocess.run(['ovs-vsctl', 'get', 'interface', puerto, 'ofport'],
                            capture_output=True, text=True).stdout.strip()
    err = subprocess.run(['ovs-vsctl', 'get', 'interface', puerto, 'error'],
                         capture_output=True, text=True).stdout.strip()
    if ofport in ('', '-1', '[]'):
        raise RuntimeError(f'OVS no pudo crear el puerto VXLAN {puerto}: {err}')


def quitar_vxlan(cfg):
    subprocess.run(['ovs-vsctl', '--if-exists', 'del-port', cfg['wan']['switch'],
                    cfg['vxlan']['puerto_ovs']], capture_output=True)


def iniciar_iperf(net, cfg, sedes):
    for sede in sedes:
        nombre = cfg['sedes'][sede]['servidor_iperf']
        net.get(nombre).cmd(f'iperf3 -s -D --pidfile {DIR_ESTADO}/iperf-{nombre}.pid')


# ----------------------------------------------------------------------
# Servidor web (srv-web) + acceso desde la red física
# ----------------------------------------------------------------------
def iniciar_web(net, cfg, mtu):
    """Arranca Flask en srv-web, conecta la PC a la LAN con una IP de gestión
    y publica srv-web en <puerto_publico> de la PC con socat.
    Devuelve (proceso_flask, proceso_socat)."""
    w = cfg['web']
    s = cfg['sedes'][w['sede']]
    sw = s['switch']['nombre']
    srv = net.get(w['nodo'])
    log = open(os.path.join(DIR_ESTADO, 'web.log'), 'w')
    flask = srv.popen(['python3', os.path.join(RAIZ_REPO, 'web', 'app.py'),
                       '--config', cfg['_ruta'], '--puerto', '80'],
                      stdout=log, stderr=subprocess.STDOUT)

    # Namespace raíz <-> s-rio: puerto interno de OVS con IP de gestión.
    # Solo agrega la ruta conectada de la LAN: el gateway de los hosts sigue siendo el router.
    gest = w['interfaz_gestion']
    subprocess.run(['ovs-vsctl', '--may-exist', 'add-port', sw, gest, '--', 'set',
                    'interface', gest, 'type=internal'], check=True)
    for cmd in (['ip', 'addr', 'replace', f"{w['ip_gestion']}/{prefijo(s['lan'])}", 'dev', gest],
                ['ip', 'link', 'set', gest, 'mtu', str(mtu), 'up']):
        subprocess.run(cmd, check=True)

    socat = subprocess.Popen(['socat', f"TCP-LISTEN:{w['puerto_publico']},fork,reuseaddr",
                              f"TCP:{w['ip']}:80"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # Esperar a que Flask responda a través del proxy
    for _ in range(40):
        if flask.poll() is not None:
            raise RuntimeError('la app web terminó al arrancar; mira /run/sedes-wan/web.log')
        if socat.poll() is not None:
            raise RuntimeError(f"socat no pudo abrir el puerto {w['puerto_publico']} "
                               '(¿ya está en uso?)')
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{w['puerto_publico']}/api/estado", timeout=1) as r:
                if r.status == 200:
                    return flask, socat
        except OSError:
            pass
        time.sleep(0.25)
    raise RuntimeError('la interfaz web no respondió en 10 s; mira /run/sedes-wan/web.log')


def detener_web(cfg, procesos):
    for p in procesos:
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
    subprocess.run(['ovs-vsctl', '--if-exists', 'del-port',
                    cfg['web']['interfaz_gestion']], capture_output=True)


def ip_principal():
    """IP de la PC hacia afuera (para mostrar la URL de la interfaz)."""
    try:
        return detectar_underlay('1.1.1.1')['src']
    except RuntimeError:
        return None


def detener_iperf():
    if not os.path.isdir(DIR_ESTADO):
        return
    for f in os.listdir(DIR_ESTADO):
        if f.startswith('iperf-') and f.endswith('.pid'):
            ruta = os.path.join(DIR_ESTADO, f)
            try:
                with open(ruta) as fh:
                    os.kill(int(fh.read().strip()), signal.SIGTERM)
            except (OSError, ValueError):
                pass
            try:
                os.remove(ruta)
            except OSError:
                pass


# ----------------------------------------------------------------------
# Banner
# ----------------------------------------------------------------------
def texto_wan(ctx):
    bw = f"{ctx['bw']:g} Mbps" if ctx['bw'] else 'ancho de banda sin límite'
    return f"{bw}, {ctx['delay'] or '0ms'} de retardo por sentido"


def banner(ctx):
    cfg, B, F = ctx['cfg'], c('\033[1m'), c('\033[0m')
    titulo = ('DEMO: RIOBAMBA + QUITO en una sola PC' if ctx['demo']
              else f"SEDE {cfg['sedes'][ctx['sedes'][0]]['titulo']}")
    L = ['', f'{B}' + '=' * 70, f'  {titulo}', '=' * 70 + F]
    if ctx['demo']:
        L.append('  Modo:        demo (enlace directo, sin VXLAN)')
    else:
        u = ctx['underlay']
        remota = cfg['sedes'][otra_sede(ctx['sedes'][0])]['titulo']
        L.append(f"  Esta PC:     {u['src']} (interfaz {u['dev']}, MTU {u['mtu']})")
        L.append(f"  Peer:        {ctx['peer']} (PC de {remota}) — VXLAN VNI "
                 f"{cfg['vxlan']['vni']}, UDP {cfg['vxlan']['puerto_udp']}")
    origen = ('fijado con --mtu' if ctx['mtu_manual'] else
              'demo' if ctx['demo'] else f"{ctx['underlay']['mtu']} − {cfg['vxlan']['overhead_bytes']} de VXLAN")
    L.append(f"  MTU Mininet: {ctx['mtu']} ({origen})")
    L.append(f"  Enlace WAN:  {texto_wan(ctx)}")
    L.append(f"  Controlador: {ctx['controller'] or 'ninguno (switches OVS standalone)'}")
    for sede in ctx['sedes']:
        s = cfg['sedes'][sede]
        r = s['router']
        rem = cfg['sedes'][otra_sede(sede)]
        L.append(f"  {B}{s['titulo']}{F}: LAN {s['lan']} switch {s['switch']['nombre']}")
        L.append(f"    router {r['nombre']}: LAN {r['ip_lan']}  WAN {r['ip_wan']}  "
                 f"ruta {rem['lan']} via {rem['router']['ip_wan']}")
        hosts = [f"{h['nombre']} {h['ip']}" for h in s['hosts']]
        if cfg['web']['sede'] == sede:
            hosts.append(f"{cfg['web']['nodo']} {cfg['web']['ip']} (web)")
        L.append('    hosts: ' + ', '.join(hosts))
    if ctx.get('estado_remoto'):
        L.append(f"  Sede remota: {ctx['estado_remoto']}")
    web = cfg['web']
    L.append('')
    if ctx['web_local']:
        L.append(f"  {B}Interfaz web:{F} {'  o  '.join(ctx['urls_web'])}")
        L.append('    (sin contraseña; ábrela también desde la otra PC con la IP de esta)')
    else:
        L.append(f"  {B}Interfaz web:{F} {ctx['urls_web'][0]}   (servidor en la PC de "
                 f"{cfg['sedes'][web['sede']]['titulo']}; esta sede le envía su estado)")
    L.append(f"    Dominio: http://{web['dominio']} -> {web['ip']} (en /etc/hosts; desde los hosts "
             f"de Mininet{' y desde esta PC' if ctx['web_local'] else ''}). En el CLI: web [host]")
    s = cfg['sedes'][ctx['sedes'][0]]
    rem = cfg['sedes'][otra_sede(ctx['sedes'][0])]
    h, hr = s['hosts'][0]['nombre'], rem['hosts'][0]['ip']
    L += ['', f'{B}  Comandos sugeridos en el CLI:{F}',
          f"    {h} curl -s http://{web['ip']} | head -5",
          f'    {h} ping -c 3 {hr}',
          f'    {h} traceroute -n {hr}',
          f'    {h} iperf3 -c {hr} -t 10',
          '    verificar [caida]          pruebas automáticas (caida: tumba el WAN y mide la web)',
          '    wan delay 50ms bw 10       cambia el enlace WAN de esta PC en caliente',
          f"    link {s['router']['nombre']} {cfg['wan']['switch']} down   (y luego up)",
          f"    web [host]                 abre http://{web['dominio']} en un navegador desde {h}",
          '    estado                     vuelve a mostrar este resumen',
          '    exit  (o Ctrl+C dos veces) sale y limpia todo', '']
    return '\n'.join(L)


# ----------------------------------------------------------------------
# CLI propio
# ----------------------------------------------------------------------
class CLISede(CLI):
    # El CLI original corta el nombre del nodo en el primer '-' (r-rio -> r).
    identchars = CLI.identchars + '-'

    def __init__(self, net, ctx, **kwargs):
        self.ctx = ctx
        self.prompt = ctx['prompt']
        self._ultimo_ctrl_c = 0.0
        super().__init__(net, **kwargs)

    def run(self):
        while True:
            try:
                for node in self.mn.values():
                    while node.waiting:
                        node.sendInt()
                        node.waitOutput()
                if self.isatty():
                    quietRun('stty echo sane intr ^C')
                self.cmdloop()
                break
            except KeyboardInterrupt:
                ahora = time.time()
                if ahora - self._ultimo_ctrl_c < 3:
                    output('\nSaliendo...\n')
                    break
                self._ultimo_ctrl_c = ahora
                output("\nCtrl+C: escribe 'exit' o pulsa Ctrl+C otra vez para salir y limpiar.\n")

    def do_link(self, line):
        """Sube o baja un enlace.  Uso: link <nodo1> <nodo2> <up|down>
           Al subir, re-aplica las rutas estáticas: Linux las borra cuando
           cae la interfaz (un router real las restaura solo)."""
        super().do_link(line)
        if line.split()[-1:] == ['up']:
            for sede in self.ctx['sedes']:
                rutas_estaticas(self.mn, self.ctx['cfg'], sede)

    def do_estado(self, _line):
        "Muestra el resumen de la sede (IPs, peer, MTU, enlace WAN)."
        output(banner(self.ctx) + '\n')

    def do_web(self, line):
        """Prueba ping + HTTP hacia la interfaz web por su dominio y la abre en un
           navegador que corre DENTRO de un host de Mininet (la página viaja por la topología).
           Uso: web [host] [dominio]     ej.: web hr1 www.sedes-wan.com  |  web hq2
           Por defecto: el primer host de esta sede y el dominio de config/sedes.yaml."""
        cfg = self.ctx['cfg']
        tok = line.split()
        nombres = navegador.nombres_web(cfg)
        limpio = [t.lower().removeprefix('http://').rstrip('/') for t in tok]
        dom = next((t for t in limpio if t in nombres), nombres[0])
        resto = [t for t, x in zip(tok, limpio) if x not in nombres]
        if len(resto) > 1:
            output('Uso: web [host] [dominio]\n')
            return
        nombre = resto[0] if resto else cfg['sedes'][self.ctx['sedes'][0]]['hosts'][0]['nombre']
        if nombre not in self.mn:
            output(f'No existe el host {nombre} en esta PC (dominios válidos: '
                   f"{', '.join(nombres)}).\n")
            return
        h = self.mn.get(nombre)
        url = f'http://{dom}/'
        output(f"[{h.name}] -> {dom} ({cfg['web']['ip']}, {cfg['web']['nodo']})\n")
        out = h.cmd(f'ping -c 3 -i 0.3 -W 1 {dom}')
        m = re.search(r'(\d+) received', out)
        rx = int(m.group(1)) if m else 0
        rtt = re.search(r'= [\d.]+/([\d.]+)/', out)
        output(f"  Ping    : {'OK' if rx else 'FALLA'} ({rx}/3"
               f"{', rtt ' + rtt.group(1) + ' ms' if rtt else ''})\n")
        codigo = h.cmd(f"curl -s -m 5 -o /dev/null -w '%{{http_code}}' {url}").strip()
        if codigo != '200':
            output(f'  HTTP    : sin respuesta ({codigo or "?"}). No se abre el navegador.\n')
            if not self.ctx['web_local']:
                output('  (¿está levantada la sede de Riobamba, que aloja srv-web?)\n')
            return
        output('  HTTP    : 200 OK\n')
        nav, err = navegador.abrir(h, url)
        if nav:
            output(f'  Página  : {url} abierta en {nav}, desde {h.name}\n')
        else:
            output(f'  Página  : {err}\n')
            output(f"  Ábrela a mano en la PC: {self.ctx['urls_web'][0]}\n")

    def do_verificar(self, line):
        """Pruebas automáticas hacia la otra sede (incluye la interfaz web).
           Uso: verificar [riobamba|quito] [caida]
           'caida' además tumba el enlace WAN unos segundos y mide cuánto tarda
           la interfaz web en marcarlo caído."""
        tok = line.split()
        caida = 'caida' in tok
        origenes = [t for t in tok if t != 'caida'] or self.ctx['sedes']
        pids = {h.name: h.pid for h in self.mn.hosts}
        for desde in origenes:
            if desde not in self.ctx['sedes']:
                output(f'La sede {desde} no corre en esta PC.\n')
                continue
            verificacion.verificar(self.ctx['cfg'], pids, desde, self.ctx['mtu'],
                                   imprimir=lambda s: output(s + '\n'),
                                   url_web=self.ctx['url_api'], probar_caida=caida)

    def do_wan(self, line):
        """Cambia el enlace WAN de esta PC en caliente.
           Uso: wan [bw <Mbps|0>] [delay <Xms|0>]   (0 = sin límite / sin retardo)
           En modo distribuido cada PC modela su sentido de salida: cambia en las dos."""
        tok = line.replace('=', ' ').split()
        if len(tok) % 2:
            output('Uso: wan [bw <Mbps>] [delay <Xms>]\n')
            return
        try:
            for clave, valor in zip(tok[::2], tok[1::2]):
                if clave == 'bw':
                    self.ctx['bw'] = float(valor) or None
                elif clave == 'delay':
                    self.ctx['delay'] = normalizar_delay(valor)
                else:
                    raise ValueError(f'parámetro desconocido {clave}')
        except ValueError as e:
            output(f'Error: {e}\n')
            return
        for sede in self.ctx['sedes']:
            intf = self.mn.get(self.ctx['cfg']['sedes'][sede]['router']['nombre']).intf(
                intf_wan(self.ctx['cfg'], sede))
            if self.ctx['bw'] is None and self.ctx['delay'] is None:
                intf.tc('%s qdisc del dev %s root')
            else:
                intf.config(bw=self.ctx['bw'], delay=self.ctx['delay'])
        output(f"Enlace WAN: {texto_wan(self.ctx)}\n")


# ----------------------------------------------------------------------
# Principal
# ----------------------------------------------------------------------
def parse_args():
    ap = argparse.ArgumentParser(description='Topología Riobamba <-> Quito')
    ap.add_argument('--sede', required=True, choices=list(SEDES) + ['demo'])
    ap.add_argument('--peer', help='IP de la otra PC (obligatoria salvo en demo)')
    ap.add_argument('--web-server', metavar='IP',
                    help='(quito) IP de la PC con la interfaz web; por defecto --peer')
    ap.add_argument('--controller', metavar='IP:PUERTO',
                    help='controlador OpenFlow remoto (Ryu/ONOS); por defecto ninguno')
    ap.add_argument('--bw', type=float, help='Mbps del enlace WAN (0 = sin límite)')
    ap.add_argument('--delay', help='retardo por sentido, ej. 5ms (0 = sin retardo)')
    ap.add_argument('--mtu', type=int, help='forzar MTU de Mininet (por defecto automático)')
    ap.add_argument('--config', help='archivo de configuración (config/sedes.yaml)')
    ap.add_argument('--autoprueba', action='store_true',
                    help='en vez de abrir el CLI: pingall + verificar (+caída WAN) y salir')
    ap.add_argument('--verbose', action='store_true', help='log detallado de Mininet')
    return ap.parse_args()


def main():
    args = parse_args()
    if os.geteuid() != 0:
        sys.exit('Error: ejecuta como root (sudo).')
    try:
        cfg = cargar_config(args.config)
    except (ErrorConfig, OSError) as e:
        sys.exit(f'Error en la configuración: {e}')

    demo = args.sede == 'demo'
    sedes = list(SEDES) if demo else [args.sede]
    bw = cfg['wan']['bw_mbps'] if args.bw is None else args.bw
    bw = bw or None
    try:
        delay = normalizar_delay(cfg['wan']['delay'] if args.delay is None else args.delay)
    except ValueError as e:
        sys.exit(f'Error: {e}')

    underlay = None
    if not demo:
        if not args.peer:
            sys.exit('Error: falta --peer <IP de la otra PC>.')
        try:
            if ipaddress.ip_address(args.peer).version != 4:
                raise ValueError
        except ValueError:
            sys.exit(f'Error: --peer debe ser una IPv4 ({args.peer}).')
        try:
            underlay = detectar_underlay(args.peer)
        except RuntimeError as e:
            sys.exit(f'Error: {e}')
        if underlay['local']:
            sys.exit(f'Error: {args.peer} es una IP de ESTA PC; usa la IP de la otra PC.')

    if args.mtu:
        mtu = args.mtu
    elif demo:
        mtu = cfg['wan']['mtu_demo']
    else:
        mtu = underlay['mtu'] - cfg['vxlan']['overhead_bytes']
    if not 576 <= mtu <= 9000:
        sys.exit(f'Error: MTU calculado {mtu} fuera de rango.')

    controlador = None
    if args.controller:
        ip, _, puerto = args.controller.partition(':')
        controlador = RemoteController('c0', ip=ip, port=int(puerto or 6653))
        cls_switch = functools.partial(OVSSwitch, failMode='standalone',
                                       protocols='OpenFlow10,OpenFlow13')
    else:
        cls_switch = OVSBridge

    # 'output' es el nivel en que Mininet imprime la salida de los comandos del CLI
    setLogLevel('info' if args.verbose else 'output')
    lg.addFilter(SinAvisoHtb())
    os.makedirs(DIR_ESTADO, exist_ok=True)
    shaping = {'bw': bw, 'delay': delay}
    w = cfg['web']
    web_local = w['sede'] in sedes
    if web_local:
        # La sede local aloja srv-web: el recolector le habla directo por la LAN
        ip_pc = underlay['src'] if underlay else ip_principal()
        urls_web = [f"http://{ip}:{w['puerto_publico']}" for ip in (ip_pc, 'localhost') if ip]
        url_api = f"http://127.0.0.1:{w['puerto_publico']}"
        url_recolector = f"http://{w['ip']}"
    else:
        servidor = args.web_server or args.peer
        urls_web = [f"http://{servidor}:{w['puerto_publico']}"]
        url_api = url_recolector = urls_web[0]
    ctx = dict(cfg=cfg, demo=demo, sedes=sedes, peer=args.peer, underlay=underlay,
               mtu=mtu, mtu_manual=bool(args.mtu), bw=bw, delay=delay,
               controller=args.controller, web_local=web_local, urls_web=urls_web,
               url_api=url_api,
               prompt=f"mininet-{'demo' if demo else args.sede}> ")

    net = Mininet(topo=None, build=False, switch=cls_switch, controller=None,
                  autoSetMacs=False)
    vxlan_creado = False
    procesos_web, recolector, ejecutor = [], None, None
    codigo = 0
    try:
        paso('Construyendo la topología' + (' (demo)' if demo else f' de {args.sede}'))
        if controlador:
            net.addController(controlador)
        dpid_wan = cfg['sedes'][sedes[0]]['dpid_switch_wan']
        sw_wan = net.addSwitch(cfg['wan']['switch'], dpid=dpid_wan)
        for sede in sedes:
            agregar_sede(net, cfg, sede, sw_wan, shaping)
        net.build()
        net.start()
        navegador.hosts_poner(cfg)

        paso(f'MTU {mtu} en todas las interfaces de Mininet')
        fijar_mtu(net, mtu)
        for sede in sedes:
            rutas_estaticas(net, cfg, sede)

        if not demo:
            paso(f"Túnel VXLAN {cfg['wan']['switch']}:{cfg['vxlan']['puerto_ovs']} -> "
                 f"{args.peer} (VNI {cfg['vxlan']['vni']})")
            agregar_vxlan(cfg, args.peer)
            vxlan_creado = True

        iniciar_iperf(net, cfg, sedes)
        if web_local:
            paso(f"Interfaz web en {w['nodo']} ({w['ip']}) publicada en el puerto "
                 f"{w['puerto_publico']} de esta PC")
            procesos_web = list(iniciar_web(net, cfg, mtu))
        recolector = Recolector(net, cfg, sedes, 'demo' if demo else 'distribuido',
                                url_recolector, peer=args.peer, mtu=mtu,
                                proceso_web=procesos_web[0] if procesos_web else None,
                                ip_pc=underlay['src'] if underlay else ip_principal())
        recolector.start()
        # Pruebas pedidas desde la página (ping, traceroute...): las corre esta PC
        ejecutor = Ejecutor(net, cfg, sedes, url_recolector)
        ejecutor.start()
        guardar_estado({
            'modo': 'demo' if demo else 'distribuido', 'sedes_locales': sedes,
            'peer': args.peer, 'underlay': underlay, 'mtu': mtu, 'bw': bw,
            'delay': delay, 'config': cfg['_ruta'], 'pid': os.getpid(),
            'switch_wan': cfg['wan']['switch'], 'puerto_vxlan': cfg['vxlan']['puerto_ovs'],
            'vni': cfg['vxlan']['vni'], 'puerto_udp': cfg['vxlan']['puerto_udp'],
            'nodos': {h.name: h.pid for h in net.hosts},
            'routers': {s: cfg['sedes'][s]['router']['nombre'] for s in sedes},
            'web_url': url_api, 'web_urls': urls_web, 'web_local': web_local,
        })

        if not demo:
            ctx['estado_remoto'] = comprobar_remoto(net, cfg, args.sede)

        print(banner(ctx), flush=True)

        if args.autoprueba:
            perdida = net.pingAll()
            ok = perdida == 0
            print(f"pingall: {'PASA' if ok else 'FALLA'} ({perdida}% de pérdida)")
            pids = {h.name: h.pid for h in net.hosts}
            time.sleep(cfg['web'].get('intervalo_s', 2) + 1)   # primer reporte de cada sede
            for sede in sedes:
                ok = verificacion.verificar(cfg, pids, sede, mtu, url_web=url_api,
                                            probar_caida=(sede == sedes[0])) and ok
            codigo = 0 if ok else 1
        else:
            CLISede(net, ctx)
    except KeyboardInterrupt:
        print('\nInterrumpido.')
        codigo = 130
    except Exception as e:  # noqa: BLE001
        print(f'Error: {e}', file=sys.stderr)
        codigo = 1
    finally:
        paso('Limpiando (interfaz web, iperf3, puerto VXLAN, Mininet)')
        if ejecutor:
            ejecutor.detener()
        if recolector:
            recolector.detener()
        navegador.cerrar_todo()
        navegador.hosts_quitar()
        detener_web(cfg, procesos_web)
        detener_iperf()
        if vxlan_creado or not demo:
            quitar_vxlan(cfg)
        try:
            net.stop()
        except Exception:  # noqa: BLE001
            pass
        borrar_estado()
    return codigo


def comprobar_remoto(net, cfg, sede):
    """Detecta IP WAN duplicada (misma sede en ambas PCs) y si el otro router responde."""
    local = cfg['sedes'][sede]
    remota = cfg['sedes'][otra_sede(sede)]
    router = net.get(local['router']['nombre'])
    if shutil.which('arping'):
        out = router.cmd(f"arping -D -q -c 2 -w 3 -I {intf_wan(cfg, sede)} "
                         f"{local['router']['ip_wan']}; echo rc=$?")
        if 'rc=1' in out:
            return (c('\033[31m') + '¡CONFLICTO! Otro equipo ya usa '
                    f"{local['router']['ip_wan']}: ¿la otra PC también levantó "
                    f"{local['titulo']}? Debe levantar {remota['titulo']}." + c('\033[0m'))
    out = router.cmd(f"ping -c 3 -W 1 {remota['router']['ip_wan']} >/dev/null; echo rc=$?")
    if 'rc=0' in out:
        return (c('\033[32m') + f"{remota['router']['nombre']} responde por el túnel ✔"
                + c('\033[0m'))
    return (f"{remota['router']['nombre']} aún no responde (normal si todavía no "
            f"levantaste {remota['titulo']} en la otra PC; luego usa 'verificar')")


if __name__ == '__main__':
    sys.exit(main())
