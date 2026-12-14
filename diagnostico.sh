#!/usr/bin/env bash
# Muestra lo necesario para depurar la conexión entre sedes.
# Córrelo en otra terminal con la sede levantada (o con --peer si no lo está).
#
#   sudo ./diagnostico.sh                 # usa los datos de la sede en ejecución
#   sudo ./diagnostico.sh --peer <IP>     # sin sede levantada: solo underlay
#   sudo ./diagnostico.sh --segundos 10   # duración del tcpdump (por defecto 6)
set -euo pipefail

DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/comun.sh
source "$DIR/lib/comun.sh"
requiere_root "$@"

PEER=""; SEGUNDOS=6
while [[ $# -gt 0 ]]; do
  case "$1" in
    --peer) PEER="${2:-}"; shift 2 ;;
    --segundos) SEGUNDOS="${2:-6}"; shift 2 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) morir "opción desconocida: $1" ;;
  esac
done

eval "$(python3 "$DIR/lib/comun.py" valores)"
ESTADO=/run/sedes-wan/estado.json
campo() { python3 -c "import json,sys;d=json.load(open('$ESTADO'));v=d$1;print('' if v is None else (' '.join(v) if isinstance(v,list) else v))"; }

titulo() { printf '\n%s===== %s =====%s\n' "$C_B" "$*" "$C_0"; }

if [[ -f $ESTADO ]]; then
  MODO="$(campo "['modo']")"
  [[ -n $PEER ]] || PEER="$(campo "['peer']")"
  titulo "Sede en ejecución"
  echo "  modo: $MODO   sedes: $(campo "['sedes_locales']")   peer: ${PEER:-—}"
  echo "  MTU Mininet: $(campo "['mtu']")   WAN: $(campo "['bw']") Mbps, $(campo "['delay']") por sentido"
else
  MODO=""
  aviso "No hay ninguna sede corriendo (no existe $ESTADO)."
fi

titulo "Open vSwitch (ovs-vsctl show)"
ovs-vsctl show || falla "OVS no responde"

if [[ $MODO != demo ]]; then
  titulo "Puerto VXLAN $PUERTO_VX en $SW_WAN"
  if ovs-vsctl list-ports "$SW_WAN" 2>/dev/null | grep -qx "$PUERTO_VX"; then
    for col in type options ofport link_state error; do
      printf '  %-11s %s\n' "$col:" "$(ovs-vsctl get interface "$PUERTO_VX" "$col" 2>/dev/null)"
    done
    echo "  Contadores OpenFlow de $SW_WAN (rx/tx por puerto):"
    ovs-ofctl dump-ports "$SW_WAN" 2>/dev/null | sed 's/^/    /' | grep -E 'port|rx|tx' || true
  else
    falla "No existe el puerto $PUERTO_VX en $SW_WAN"
  fi
  ip -d link show "vxlan_sys_$PUERTO_UDP" 2>/dev/null | sed 's/^/  /' | head -3 || true
fi

if [[ -f $ESTADO ]]; then
  titulo "Rutas y MTU de los routers"
  python3 - "$ESTADO" <<'PY'
import json, subprocess, sys
d = json.load(open(sys.argv[1]))
for sede, r in d['routers'].items():
    pid = str(d['nodos'][r])
    ns = ['nsenter', '-t', pid, '-n', '--']
    print(f'  [{r}] ({sede})')
    print('    ip_forward =', subprocess.run(ns + ['sysctl', '-n', 'net.ipv4.ip_forward'],
                                            capture_output=True, text=True).stdout.strip())
    for l in subprocess.run(ns + ['ip', '-4', 'route'], capture_output=True,
                            text=True).stdout.splitlines():
        print('    ruta:', l)
    for l in subprocess.run(ns + ['ip', '-o', 'link'], capture_output=True,
                            text=True).stdout.splitlines():
        c = l.split()
        if c[1].rstrip(':') != 'lo':
            print(f"    {c[1].split('@')[0].rstrip(':'):<12} mtu {c[c.index('mtu') + 1]}"
                  f"  {'UP' if 'state UP' in l else 'DOWN'}")
    tc = subprocess.run(ns + ['tc', 'qdisc', 'show'], capture_output=True, text=True).stdout
    for l in tc.splitlines():
        if 'netem' in l or 'htb' in l:
            print('    tc:', l.strip())
PY
fi

if [[ -n $PEER ]]; then
  titulo "Underlay hacia el peer $PEER"
  RUTA="$(ip -o -4 route get "$PEER" 2>/dev/null || true)"
  echo "  $RUTA"
  DEV="$(sed -n 's/.* dev \([^ ]*\).*/\1/p' <<<"$RUTA")"
  if [[ -n $DEV ]]; then
    echo "  interfaz física/VPN: $DEV  MTU $(cat "/sys/class/net/$DEV/mtu")"
    if ping -c 2 -W 2 -q "$PEER" >/dev/null 2>&1; then ok "ping al peer"; else falla "ping al peer"; fi
    MTU_DEV="$(cat "/sys/class/net/$DEV/mtu")"
    if ping -c 1 -W 2 -M do -s $((MTU_DEV - 28)) -q "$PEER" >/dev/null 2>&1; then
      ok "paquete de $MTU_DEV bytes sin fragmentar llega al peer"
    else
      aviso "un paquete de $MTU_DEV bytes con DF no llega al peer (MTU real del camino menor)"
    fi
    if command -v ufw >/dev/null; then
      echo "  ufw: $(LC_ALL=C ufw status 2>/dev/null | head -1)"
    fi
    titulo "tcpdump udp port $PUERTO_UDP en $DEV (${SEGUNDOS}s)"
    echo "  Si la otra sede está levantada, deberías ver paquetes en ambos sentidos."
    echo "  Genera tráfico mientras tanto (ej.: hr1 ping 172.16.20.10 en el CLI)."
    if [[ -f $ESTADO ]]; then
      # tráfico de prueba hacia el router remoto para que haya algo que capturar
      python3 - "$DIR" "$ESTADO" "$SEGUNDOS" <<'PY' &
import json, subprocess, sys
sys.path.insert(0, sys.argv[1])
from lib.comun import cargar_config, otra_sede
d = json.load(open(sys.argv[2]))
cfg = cargar_config(d['config'])
sede, r = next(iter(d['routers'].items()))
remoto = cfg['sedes'][otra_sede(sede)]['router']['ip_wan']
subprocess.run(['nsenter', '-t', str(d['nodos'][r]), '-n', '--', 'ping', '-c',
                sys.argv[3], '-i', '1', '-W', '1', remoto], capture_output=True)
PY
    fi
    CAPTURA="$(timeout "$SEGUNDOS" tcpdump -l -n -i "$DEV" "udp port $PUERTO_UDP" 2>/dev/null || true)"
    wait || true
    head -12 <<<"$CAPTURA" | sed '/^$/d; s/^/  /'
    ENTRA="$(grep -c "IP ${PEER//./\\.}\\.[0-9]* >" <<<"$CAPTURA" || true)"
    SALE="$(grep -c "> ${PEER//./\\.}\\.[0-9]*:" <<<"$CAPTURA" || true)"
    echo "  salientes hacia el peer: $SALE   entrantes desde el peer: $ENTRA"
    if (( SALE == 0 && ENTRA == 0 )); then
      falla "No se vio tráfico VXLAN en $DEV."
      echo "         Revisa que la sede esté levantada, el puerto $PUERTO_VX y la IP del peer."
    elif (( ENTRA == 0 )); then
      falla "Sale tráfico pero no llega nada del peer."
      echo "         La otra PC no tiene la sede levantada, apunta a otra IP, o un firewall/NAT"
      echo "         bloquea ${PUERTO_UDP}/udp (ufw, VM en modo NAT, red del laboratorio)."
    else
      ok "Hay tráfico VXLAN en ambos sentidos"
    fi
  fi
else
  aviso "Sin peer: pasa --peer <IP> para revisar el underlay y capturar tráfico."
fi
