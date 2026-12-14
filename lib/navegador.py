"""Dominio de la interfaz web en /etc/hosts y navegador abierto DESDE un host de Mininet.

El navegador corre en el namespace de red del host (nsenter --net), así que la
página viaja por la topología (LAN, router y, desde Quito, el túnel VXLAN), y el
nombre se resuelve con /etc/hosts, que los hosts de Mininet comparten con la PC.
"""

import glob
import os
import pwd
import shutil
import subprocess
import time

from lib.comun import DIR_ESTADO

HOSTS_FILE = '/etc/hosts'
MARCA = '# SEDES-WAN'
ETIQUETA = 'sedes_wan_nav_'   # prefijo de los perfiles (y para matar los navegadores)

# Perfil de Firefox: sin asistentes, sin DNS sobre HTTPS (respeta /etc/hosts) y sin forzar https
FF_PREFS = '''user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.startup.homepage_override.mstone", "ignore");
user_pref("trailhead.firstrun.didSeeAboutWelcome", true);
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);
user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);
user_pref("network.trr.mode", 5);
user_pref("network.proxy.type", 0);
user_pref("dom.security.https_first", false);
user_pref("dom.security.https_only_mode", false);
'''
NAVEGADORES = [('firefox', 'ff'), ('google-chrome', 'cr'), ('chromium', 'cr'),
               ('chromium-browser', 'cr')]
_procesos, _contador = [], [0]


# ----------------------------------------------------------------------
# /etc/hosts
# ----------------------------------------------------------------------
def nombres_web(cfg):
    dom = cfg['web']['dominio']
    alias = dom[4:] if dom.startswith('www.') else None
    return [dom] + ([alias] if alias else [])


def hosts_quitar():
    try:
        with open(HOSTS_FILE) as f:
            lineas = f.readlines()
        nuevas = [linea for linea in lineas if MARCA not in linea]
        if len(nuevas) != len(lineas):
            with open(HOSTS_FILE, 'w') as f:
                f.writelines(nuevas)
    except OSError as e:
        print(f'Aviso: no pude limpiar {HOSTS_FILE}: {e}')


def hosts_poner(cfg):
    """dominio -> IP de srv-web. Vale para los hosts de Mininet de las dos sedes
    y, en la PC de Riobamba, también para la PC (llega por gest0)."""
    hosts_quitar()
    with open(HOSTS_FILE) as f:
        contenido = f.read()
    with open(HOSTS_FILE, 'a') as f:
        if contenido and not contenido.endswith('\n'):
            f.write('\n')
        f.write(f"{cfg['web']['ip']}\t{' '.join(nombres_web(cfg))}\t{MARCA}\n")


# ----------------------------------------------------------------------
# Navegador
# ----------------------------------------------------------------------
def _usuario():
    u = os.environ.get('SUDO_USER')
    return None if u in (None, '', 'root') else u


def _es_snap(binario):
    """En Ubuntu /usr/bin/firefox y /usr/bin/chromium-browser solo lanzan el snap."""
    if binario not in ('firefox', 'chromium', 'chromium-browser'):
        return False
    app = 'firefox' if binario == 'firefox' else 'chromium'
    return os.path.exists(f'/snap/bin/{app}')


def _base_perfiles(modo, usuario, binario):
    """Snap solo deja al navegador escribir en ~/snap/<app>/common (o /root/snap/...)."""
    app = 'firefox' if binario == 'firefox' else 'chromium'
    home = pwd.getpwnam(usuario).pw_dir if modo == 'usuario' else '/root'
    if _es_snap(binario):
        return os.path.join(home, 'snap', app, 'common')
    return os.path.join(home, '.cache', 'sedes-wan-nav')


def _perfil(modo, usuario, binario, tipo, host):
    _contador[0] += 1
    base = _base_perfiles(modo, usuario, binario)
    perfil = os.path.join(base, f'{ETIQUETA}{host}_{os.getpid()}_{_contador[0]}')
    os.makedirs(perfil, exist_ok=True)
    if tipo == 'ff':
        with open(os.path.join(perfil, 'user.js'), 'w') as f:
            f.write(FF_PREFS)
    if modo == 'usuario':
        pw = pwd.getpwnam(usuario)
        d = perfil
        while d.startswith(pw.pw_dir + '/'):   # que el usuario sea dueño de lo que se creó
            os.chown(d, pw.pw_uid, pw.pw_gid)
            d = os.path.dirname(d)
        if tipo == 'ff':
            os.chown(os.path.join(perfil, 'user.js'), pw.pw_uid, pw.pw_gid)
    return perfil


def _entorno(modo, usuario):
    """Variables de la sesión gráfica (X11/Wayland/D-Bus). Los sockets de Wayland,
    D-Bus y /tmp/.X11-unix son archivos: sirven desde otro namespace de red."""
    disp = os.environ.get('DISPLAY') or ':0'
    env = [f'DISPLAY={disp}']
    xa = os.environ.get('XAUTHORITY')
    pw = pwd.getpwnam(usuario) if usuario else None
    if pw:
        run = f'/run/user/{pw.pw_uid}'
        if not xa:
            cands = sorted(glob.glob(run + '/.mutter-Xwaylandauth.*')) + \
                [os.path.join(pw.pw_dir, '.Xauthority')]
            xa = next((x for x in cands if os.path.exists(x)), None)
        if modo == 'usuario' and os.path.isdir(run):
            env.append(f'XDG_RUNTIME_DIR={run}')
            if os.path.exists(run + '/bus'):
                env.append(f'DBUS_SESSION_BUS_ADDRESS=unix:path={run}/bus')
            for w in ('wayland-0', 'wayland-1'):
                if os.path.exists(os.path.join(run, w)):
                    env.append(f'WAYLAND_DISPLAY={w}')
                    break
    if xa:
        env.append(f'XAUTHORITY={xa}')
    env.append('HOME=' + (pw.pw_dir if modo == 'usuario' else '/root'))
    env.append('PATH=/usr/local/bin:/usr/bin:/bin:/snap/bin')
    return env


def _comando(ruta, binario, tipo, modo, usuario, host, url):
    perfil = _perfil(modo, usuario, binario, tipo, host)
    if tipo == 'ff':
        # --no-remote/--new-instance: si no, la URL se la pasa al Firefox que ya está
        # abierto en la PC (otro namespace de red) y no viaja por la topología.
        args = [ruta, '--no-remote', '--new-instance', '--profile', perfil, url]
    else:
        args = [ruta, f'--user-data-dir={perfil}', '--no-first-run',
                '--no-default-browser-check', '--no-proxy-server', '--new-window', url]
        if modo == 'root':
            args[1:1] = ['--no-sandbox', '--test-type']
    env = ['env', '-i'] + _entorno(modo, usuario)
    if modo == 'usuario':
        return ['runuser', '-u', usuario, '--'] + env + args
    return env + args


def _motivo(ruta_log):
    try:
        with open(ruta_log, 'rb') as f:
            lineas = [x.strip() for x in f.read().decode('utf-8', 'replace').splitlines()
                      if x.strip()]
        return ' | '.join(lineas[-2:])[:220] or 'terminó sin mensaje'
    except OSError:
        return '?'


def abrir(host, url):
    """Abre url en un navegador que corre en el namespace de red de host.
    Devuelve (descripción, None) si arrancó o (None, motivo) si no."""
    if not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY') \
            and not glob.glob('/tmp/.X11-unix/X*'):
        return None, 'no hay entorno gráfico (¿estás por SSH sin -X?)'
    usuario = _usuario()
    modos = (['usuario'] if usuario else []) + ['root']
    if usuario and shutil.which('xhost'):   # por si toca abrirlo como root
        subprocess.call(['runuser', '-u', usuario, '--', 'env', '-i'] + _entorno('usuario', usuario)
                        + ['xhost', '+si:localuser:root'],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fallos = []
    for binario, tipo in NAVEGADORES:
        ruta = shutil.which(binario)
        if not ruta:
            continue
        for modo in modos:
            quien = usuario if modo == 'usuario' else 'root'
            ruta_log = os.path.join(DIR_ESTADO, f'nav_{host.name}_{binario}_{modo}.log')
            cmd = _comando(ruta, binario, tipo, modo, usuario, host.name, url)
            with open(ruta_log, 'wb') as log:
                # Solo el namespace de RED del host: el navegador snap necesita ver
                # el /sys y los cgroups normales del sistema.
                p = subprocess.Popen(['nsenter', f'--net=/proc/{host.pid}/ns/net', '--'] + cmd,
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     start_new_session=True)
            for _ in range(20):          # 5 s: si muere antes, se prueba el siguiente
                time.sleep(0.25)
                if p.poll() is not None:
                    break
            else:
                _procesos.append(p)
                return f'{binario} (como {quien})', None
            fallos.append(f'    - {binario} como {quien}: {_motivo(ruta_log)}')
    if not fallos:
        return None, 'no hay navegador instalado (instala firefox o google-chrome)'
    return None, 'no arrancó ningún navegador:\n' + '\n'.join(fallos)


def cerrar_todo():
    """Cierra los navegadores abiertos con 'web' y borra sus perfiles temporales."""
    subprocess.call(['pkill', '-f', ETIQUETA], stderr=subprocess.DEVNULL)
    for p in _procesos:
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()
    _procesos.clear()
    homes = ['/root']
    if _usuario():
        homes.append(pwd.getpwnam(_usuario()).pw_dir)
    for home in homes:
        for base in (os.path.join(home, 'snap', 'firefox', 'common'),
                     os.path.join(home, 'snap', 'chromium', 'common'),
                     os.path.join(home, '.cache', 'sedes-wan-nav')):
            for d in glob.glob(os.path.join(base, ETIQUETA + '*')):
                shutil.rmtree(d, ignore_errors=True)
