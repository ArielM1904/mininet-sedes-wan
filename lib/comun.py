"""Utilidades compartidas: configuración, underlay/MTU y archivo de estado."""

import ipaddress
import json
import os
import re
import subprocess

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_POR_DEFECTO = os.path.join(RAIZ, 'config', 'sedes.yaml')
DIR_ESTADO = '/run/sedes-wan'
ARCHIVO_ESTADO = os.path.join(DIR_ESTADO, 'estado.json')
SEDES = ('riobamba', 'quito')


class ErrorConfig(Exception):
    pass


def otra_sede(sede):
    return 'quito' if sede == 'riobamba' else 'riobamba'


# ----------------------------------------------------------------------
# Configuración
# ----------------------------------------------------------------------
def cargar_config(ruta=None):
    import yaml  # python3-yaml
    ruta = ruta or CONFIG_POR_DEFECTO
    with open(ruta, encoding='utf-8') as f:
        cfg = yaml.safe_load(f)
    _validar(cfg)
    cfg['_ruta'] = ruta
    return cfg


def _validar(cfg):
    try:
        wan_red = ipaddress.ip_network(cfg['wan']['red'])
        nombres = set()
        for sede in SEDES:
            s = cfg['sedes'][sede]
            lan = ipaddress.ip_network(s['lan'])
            r = s['router']
            if ipaddress.ip_address(r['ip_lan']) not in lan:
                raise ErrorConfig(f"{sede}: ip_lan {r['ip_lan']} no está en {lan}")
            if ipaddress.ip_address(r['ip_wan']) not in wan_red:
                raise ErrorConfig(f"{sede}: ip_wan {r['ip_wan']} no está en {wan_red}")
            for h in s['hosts']:
                if ipaddress.ip_address(h['ip']) not in lan:
                    raise ErrorConfig(f"{sede}: {h['nombre']} {h['ip']} no está en {lan}")
            locales = [r['nombre'], s['switch']['nombre']] + [h['nombre'] for h in s['hosts']]
            for n in locales:
                # nombre-ethN debe caber en 15 caracteres (límite de Linux)
                if len(n) > 10 or not re.fullmatch(r'[a-z][a-z0-9-]*', n):
                    raise ErrorConfig(f"nombre inválido '{n}' (minúsculas, <=10 caracteres)")
                if n in nombres:
                    raise ErrorConfig(f"nombre repetido '{n}': deben ser únicos por sede")
                nombres.add(n)
            if s['servidor_iperf'] not in [h['nombre'] for h in s['hosts']]:
                raise ErrorConfig(f"{sede}: servidor_iperf no es uno de sus hosts")
        w = cfg['web']
        if w['sede'] not in SEDES:
            raise ErrorConfig('web.sede debe ser riobamba o quito')
        lan_web = ipaddress.ip_network(cfg['sedes'][w['sede']]['lan'])
        for k in ('ip', 'ip_gestion'):
            if ipaddress.ip_address(w[k]) not in lan_web:
                raise ErrorConfig(f'web.{k} {w[k]} no está en {lan_web}')
        ocupadas = {h['ip'] for h in cfg['sedes'][w['sede']]['hosts']}
        ocupadas.add(cfg['sedes'][w['sede']]['router']['ip_lan'])
        if w['ip'] in ocupadas or w['ip_gestion'] in ocupadas or w['ip'] == w['ip_gestion']:
            raise ErrorConfig('web.ip / web.ip_gestion chocan con otra IP de la sede')
        w.setdefault('dominio', 'www.sedes-wan.com')
        w['dominio'] = str(w['dominio']).lower()
        if not re.fullmatch(r'[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+',
                            w['dominio']):
            raise ErrorConfig(f"web.dominio '{w['dominio']}' no es un nombre de dominio válido")
        if w['nodo'] in nombres or len(w['nodo']) > 10:
            raise ErrorConfig(f"web.nodo '{w['nodo']}' repetido o muy largo")
        if cfg['wan']['switch'] in nombres:
            raise ErrorConfig('el switch WAN no puede llamarse igual que otro nodo')
        a, b = (ipaddress.ip_network(cfg['sedes'][x]['lan']) for x in SEDES)
        if a.overlaps(b) or a.overlaps(wan_red) or b.overlaps(wan_red):
            raise ErrorConfig('las LAN y la WAN no pueden solaparse')
        int(cfg['vxlan']['vni'])
    except KeyError as e:
        raise ErrorConfig(f'falta la clave {e} en la configuración') from e


def prefijo(red):
    return ipaddress.ip_network(red).prefixlen


def redes_config(cfg):
    """Todas las subredes que usa Mininet (para el chequeo de solapamiento)."""
    return [cfg['sedes'][s]['lan'] for s in SEDES] + [cfg['wan']['red']]


def normalizar_delay(valor):
    """'5ms', '5', 5 -> '5ms'; '0'/'0ms' -> None (sin retardo)."""
    if valor is None:
        return None
    txt = str(valor).strip().lower()
    m = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(us|ms|s)?', txt)
    if not m:
        raise ValueError(f"retardo inválido '{valor}' (ejemplo: 5ms)")
    if float(m.group(1)) == 0:
        return None
    return m.group(1) + (m.group(2) or 'ms')


# ----------------------------------------------------------------------
# Underlay y MTU
# ----------------------------------------------------------------------
def detectar_underlay(peer):
    """Devuelve dict(dev, src, mtu) de la ruta real hacia el peer.

    Usa 'ip route get', que respeta las reglas de policy routing que
    instalan Tailscale/NetBird/WireGuard, así que en una VPN overlay
    detecta la interfaz del túnel (MTU típico 1280).
    """
    salida = subprocess.run(['ip', '-o', '-4', 'route', 'get', peer],
                            capture_output=True, text=True)
    if salida.returncode != 0:
        raise RuntimeError(f'no hay ruta hacia {peer}: {salida.stderr.strip()}')
    texto = salida.stdout
    dev = re.search(r'\bdev (\S+)', texto)
    if not dev:
        raise RuntimeError(f'no pude determinar la interfaz hacia {peer}')
    dev = dev.group(1)
    src = re.search(r'\bsrc (\S+)', texto)
    with open(f'/sys/class/net/{dev}/mtu') as f:
        mtu = int(f.read().strip())
    m = re.search(r'\bmtu (\d+)', texto)  # MTU de la ruta o PMTU cacheado
    if m:
        mtu = min(mtu, int(m.group(1)))
    return {'dev': dev, 'src': src.group(1) if src else None, 'mtu': mtu,
            'local': texto.startswith('local ') or dev == 'lo'}


# ----------------------------------------------------------------------
# Estado en ejecución (lo leen verificar.sh y diagnostico.sh)
# ----------------------------------------------------------------------
def guardar_estado(estado):
    os.makedirs(DIR_ESTADO, exist_ok=True)
    tmp = ARCHIVO_ESTADO + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(estado, f, indent=2)
    os.replace(tmp, ARCHIVO_ESTADO)


def leer_estado():
    try:
        with open(ARCHIVO_ESTADO) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def borrar_estado():
    try:
        os.remove(ARCHIVO_ESTADO)
    except FileNotFoundError:
        pass


# ----------------------------------------------------------------------
# Ayudas para los scripts bash:  python3 lib/comun.py <valores|solapes>
# ----------------------------------------------------------------------
def solapes_con_la_pc(cfg):
    """Lista de textos 'red-mininet se solapa con red-real (dev)'."""
    propias = []
    for linea in subprocess.run(['ip', '-4', '-o', 'addr', 'show'], capture_output=True,
                                text=True).stdout.splitlines():
        c = linea.split()
        propias.append((c[1], ipaddress.ip_interface(c[3]).network))
    for linea in subprocess.run(['ip', '-4', 'route', 'show', 'table', 'all'],
                                capture_output=True, text=True).stdout.splitlines():
        c = linea.split()
        if not c or c[0] in ('default', 'local', 'broadcast', 'unreachable',
                             'blackhole', 'throw', 'prohibit', 'multicast'):
            continue
        try:
            red = ipaddress.ip_network(c[0], strict=False)
        except ValueError:
            continue
        if red.prefixlen >= 8 and 'dev' in c:
            propias.append((c[c.index('dev') + 1], red))
    res = []
    for r in redes_config(cfg):
        for dev, red in propias:
            txt = f'{r} se solapa con {red} ({dev})'
            if ipaddress.ip_network(r).overlaps(red) and txt not in res:
                res.append(txt)
    return res


if __name__ == '__main__':
    import shlex
    import sys
    cfg = cargar_config(sys.argv[2] if len(sys.argv) > 2 else None)
    if sys.argv[1] == 'valores':
        switches = [cfg['wan']['switch']] + [cfg['sedes'][s]['switch']['nombre'] for s in SEDES]
        for k, v in {'SW_WAN': cfg['wan']['switch'], 'PUERTO_VX': cfg['vxlan']['puerto_ovs'],
                     'PUERTO_WEB': cfg['web']['puerto_publico'], 'SEDE_WEB': cfg['web']['sede'],
                     'GEST_IF': cfg['web']['interfaz_gestion'],
                     'PUERTO_UDP': cfg['vxlan']['puerto_udp'],
                     'OVERHEAD': cfg['vxlan']['overhead_bytes'],
                     'SWITCHES': ' '.join(switches)}.items():
            print(f'{k}={shlex.quote(str(v))}')
    elif sys.argv[1] == 'solapes':
        print('\n'.join(solapes_con_la_pc(cfg)))
