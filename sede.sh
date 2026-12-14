#!/usr/bin/env bash
# Levanta una sede de la práctica (o el modo demo) y deja abierto el CLI de Mininet.
#
#   sudo ./sede.sh riobamba --peer <IP_PC_QUITO>
#   sudo ./sede.sh quito    --peer <IP_PC_RIOBAMBA>
#   sudo ./sede.sh demo                      # las dos sedes en esta PC
#
# Opciones: --controller IP:PUERTO  --bw MBPS  --delay Xms  --mtu N
#           --forzar (sigue aunque falle el ping al peer)  --si (no preguntar)
set -euo pipefail

DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/comun.sh
source "$DIR/lib/comun.sh"

uso() {
  cat <<EOF
Uso: sudo $0 <riobamba|quito|demo> [--peer IP] [opciones]

  --peer IP              IP de la OTRA PC (LAN del laboratorio o IP de la VPN)
  --controller IP:PUERTO controlador OpenFlow remoto (Ryu/ONOS). Por defecto: ninguno
  --bw N                 ancho de banda WAN en Mbps (por defecto el de config/sedes.yaml)
  --delay Xms            retardo WAN por sentido (por defecto el de config/sedes.yaml)
  --mtu N                fuerza el MTU de Mininet (por defecto: MTU del underlay - 50)
  --forzar               continúa aunque el peer no responda al ping
  --si                   responde "sí" a las preguntas (abrir ufw, limpiar restos)
  --autoprueba           no abre el CLI: hace pingall + verificar y sale (para pruebas)
EOF
  exit "${1:-0}"
}

[[ $# -ge 1 ]] || uso 1
SEDE="$1"; shift
case "$SEDE" in riobamba|quito|demo) ;; -h|--help) uso 0 ;; *) uso 1 ;; esac

PEER=""; FORZAR=0; SI=0; PY_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --peer)       PEER="${2:-}"; shift 2 ;;
    --controller) [[ ${2:-} =~ ^[0-9.]+(:[0-9]+)?$ ]] || morir "--controller espera IP:PUERTO"
                  PY_ARGS+=(--controller "$2"); shift 2 ;;
    --bw|--delay|--mtu) [[ -n ${2:-} ]] || morir "$1 necesita un valor"
                  PY_ARGS+=("$1" "$2"); shift 2 ;;
    --forzar)     FORZAR=1; shift ;;
    --si)         SI=1; shift ;;
    --autoprueba|--verbose) PY_ARGS+=("$1"); shift ;;
    -h|--help)    uso 0 ;;
    *)            morir "opción desconocida: $1 (usa --help)" ;;
  esac
done

requiere_root "$SEDE" "$@"

preguntar() { (( SI )) && return 0; confirmar "$1"; }

# ---------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------
info "Preflight de la sede ${SEDE^^}"
ERRORES=0

command -v mn >/dev/null && python3 -c 'import mininet.net' 2>/dev/null \
  && ok "Mininet instalado" || { falla "Mininet no está instalado: corre sudo ./install.sh"; exit 1; }
python3 -c 'import yaml' 2>/dev/null || { falla "Falta python3-yaml: corre sudo ./install.sh"; exit 1; }

if ovs-vsctl --timeout=5 show >/dev/null 2>&1; then
  ok "Open vSwitch activo ($(ovs-vsctl --version | head -1 | awk '{print $NF}'))"
else
  falla "Open vSwitch no responde. Prueba: sudo systemctl restart openvswitch-switch"
  exit 1
fi

for m in openvswitch vxlan sch_netem sch_htb; do modprobe "$m" 2>/dev/null || true; done

# Valores de config/sedes.yaml que usa este script
VALORES="$(python3 "$DIR/lib/comun.py" valores)" || { falla "config/sedes.yaml inválido"; exit 1; }
eval "$VALORES"

# Subredes de la práctica vs. redes reales de la PC
SOLAPES="$(python3 "$DIR/lib/comun.py" solapes)" || { falla "config/sedes.yaml inválido"; exit 1; }
if [[ -n $SOLAPES ]]; then
  while IFS= read -r l; do falla "$l"; done <<<"$SOLAPES"
  echo "         Cambia las redes en config/sedes.yaml (en las DOS PCs) para que no choquen."
  ERRORES=$((ERRORES + 1))
else
  ok "Las subredes de Mininet no chocan con las redes de esta PC"
fi

# Restos de una corrida anterior
RESTOS="$(ovs-vsctl list-br 2>/dev/null | grep -xF -e "${SWITCHES// /$'\n'}" || true)"
# Una sede viva deja su PID en /run/sedes-wan/estado.json
PID_VIVO="$(sed -n 's/^ *"pid": *\([0-9]*\).*/\1/p' /run/sedes-wan/estado.json 2>/dev/null || true)"
if [[ -n $PID_VIVO ]] && ! grep -q 'topologia.py' "/proc/$PID_VIVO/cmdline" 2>/dev/null; then
  PID_VIVO=""   # estado viejo de una corrida que murió
fi
if [[ -n $RESTOS || -n $PID_VIVO ]] || pgrep -f '^bash --norc --noediting -is mininet:' >/dev/null; then
  if [[ -n $PID_VIVO ]]; then
    falla "Ya hay una sede corriendo en esta PC (cierra su CLI con 'exit' primero)."
    exit 1
  fi
  aviso "Quedaron restos de una corrida anterior ($(echo $RESTOS))"
  if preguntar "Limpiarlos ahora con mn -c"; then
    mn -c >/dev/null 2>&1 || true; ok "Restos limpiados"
  else
    falla "Sin limpiar no se puede continuar (corre: sudo mn -c)"; exit 1
  fi
else
  ok "Sin restos de corridas anteriores"
fi

if [[ $SEDE != demo ]]; then
  [[ -n $PEER ]] || morir "falta --peer <IP de la otra PC>  (en modo demo no hace falta)"
  es_ipv4 "$PEER" || morir "--peer '$PEER' no es una IPv4 válida"

  if ip -4 -o addr show | awk '{print $4}' | cut -d/ -f1 | grep -qx "$PEER"; then
    falla "$PEER es una IP de ESTA PC. --peer debe ser la IP de la OTRA PC."; exit 1
  fi
  ok "El peer $PEER no es una IP propia"

  RUTA="$(ip -o -4 route get "$PEER" 2>/dev/null || true)"
  [[ -n $RUTA ]] || { falla "No hay ruta hacia $PEER"; exit 1; }
  DEV="$(sed -n 's/.* dev \([^ ]*\).*/\1/p' <<<"$RUTA")"
  SRC="$(sed -n 's/.* src \([^ ]*\).*/\1/p' <<<"$RUTA")"
  MTU_U="$(cat "/sys/class/net/$DEV/mtu")"
  RMTU="$(sed -n 's/.* mtu \([0-9]*\).*/\1/p' <<<"$RUTA")"
  [[ -n $RMTU ]] && (( RMTU < MTU_U )) && MTU_U=$RMTU
  ok "Ruta al peer por $DEV (IP local $SRC, MTU $MTU_U → Mininet usará $((MTU_U - OVERHEAD)))"

  if ping -c 3 -W 2 -q "$PEER" >/dev/null 2>&1; then
    ok "El peer $PEER responde al ping"
  elif (( FORZAR )); then
    aviso "El peer $PEER no responde al ping (continuo por --forzar)"
  else
    falla "El peer $PEER no responde al ping."
    echo "         ¿Es la IP correcta? ¿Está encendida? ¿VM en modo NAT en vez de Puente?"
    echo "         Si la red bloquea ICMP pero sabes que hay conexión, usa --forzar."
    ERRORES=$((ERRORES + 1))
  fi

  # Otro VXLAN del kernel usando el mismo puerto (Docker swarm, pruebas previas...)
  OTROS="$(ip -d -o link show type vxlan 2>/dev/null | grep "dstport $PUERTO_UDP" | awk -F': ' '{print $2}' | grep -v "^vxlan_sys_$PUERTO_UDP" || true)"
  [[ -z $OTROS ]] || aviso "Otra interfaz VXLAN usa el puerto $PUERTO_UDP: $OTROS (puede chocar con OVS)"

  if command -v ufw >/dev/null && LC_ALL=C ufw status 2>/dev/null | grep -q '^Status: active'; then
    if LC_ALL=C ufw status | grep -Eq "^${PUERTO_UDP}(/udp)?[[:space:]]+ALLOW"; then
      ok "ufw activo y permite ${PUERTO_UDP}/udp"
    else
      aviso "ufw está activo y no permite ${PUERTO_UDP}/udp (el túnel no recibiría tráfico)"
      if preguntar "Abrir ${PUERTO_UDP}/udp en ufw (ufw allow ${PUERTO_UDP}/udp)"; then
        ufw allow "${PUERTO_UDP}/udp" >/dev/null && ok "${PUERTO_UDP}/udp abierto en ufw"
      else
        falla "${PUERTO_UDP}/udp sigue cerrado"; ERRORES=$((ERRORES + 1))
      fi
    fi
  else
    ok "ufw inactivo (no bloquea ${PUERTO_UDP}/udp)"
  fi
fi

if (( ERRORES )); then
  morir "el preflight encontró $ERRORES problema(s). Corrígelos y vuelve a intentar."
fi

# ---------------------------------------------------------------------
# Ejecución y limpieza
# ---------------------------------------------------------------------
limpiar() {
  local rc=$?
  trap - EXIT INT TERM
  echo
  info "Limpieza final"
  ovs-vsctl --if-exists del-port "$SW_WAN" "$PUERTO_VX" 2>/dev/null || true
  pkill -f 'iperf3 -s -D --pidfile /run/sedes-wan/' 2>/dev/null || true
  mn -c >/dev/null 2>&1 || true
  rm -rf /run/sedes-wan
  ok "Puerto VXLAN eliminado y Mininet limpio (mn -c)"
  exit "$rc"
}
trap limpiar EXIT
trap 'exit 130' TERM

if [[ $SEDE == demo ]]; then
  ARGS=(--sede demo)
else
  ARGS=(--sede "$SEDE" --peer "$PEER")
fi

# Mientras corre Python, Ctrl+C lo maneja el CLI de Mininet; bash solo espera
# para limpiar al final (un trap con comando no se hereda al hijo).
trap ':' INT
set +e
python3 "$DIR/topologia.py" "${ARGS[@]}" ${PY_ARGS[@]+"${PY_ARGS[@]}"}
RC=$?
set -e
exit "$RC"
