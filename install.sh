#!/usr/bin/env bash
# Instala todo lo necesario para la práctica (Ubuntu 22.04 / 24.04).
# Es idempotente: se puede correr varias veces sin romper nada.
#
#   sudo ./install.sh
set -euo pipefail

DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/comun.sh
source "$DIR/lib/comun.sh"
requiere_root

export DEBIAN_FRONTEND=noninteractive
MININET_SRC=/opt/mininet-src   # solo se usa si falla el paquete apt

# shellcheck disable=SC1091
. /etc/os-release
info "Sistema: ${PRETTY_NAME:-desconocido}, kernel $(uname -r)"
case "${VERSION_ID:-}" in
  22.04|24.04) ok "Versión de Ubuntu soportada" ;;
  *) aviso "Probado solo en Ubuntu 22.04 y 24.04; continúo igual" ;;
esac

info "Actualizando índices de apt"
apt-get update -q

info "Instalando paquetes base"
apt-get install -y -q \
  openvswitch-switch iperf3 tcpdump traceroute iputils-ping iputils-arping \
  iproute2 net-tools ethtool psmisc git make python3 python3-yaml python3-flask python3-pip curl \
  python3-setuptools socat util-linux

# netem/htb (los usa TCLink): en algunos kernels vienen en modules-extra
if ! modinfo sch_netem >/dev/null 2>&1 || ! modinfo vxlan >/dev/null 2>&1; then
  info "Instalando linux-modules-extra-$(uname -r) (sch_netem / vxlan)"
  apt-get install -y -q "linux-modules-extra-$(uname -r)" \
    || aviso "No pude instalar linux-modules-extra; TCLink o VXLAN podrían fallar"
fi

mininet_ok() { command -v mn >/dev/null && python3 -c 'import mininet.net' 2>/dev/null; }

info "Instalando Mininet"
if mininet_ok; then
  ok "Mininet ya está instalado ($(mn --version 2>&1 | head -1))"
elif apt-get install -y -q mininet && mininet_ok; then
  ok "Mininet instalado desde apt ($(mn --version 2>&1 | head -1))"
else
  aviso "El paquete apt de Mininet falló; instalo desde el repositorio oficial"
  mkdir -p "$MININET_SRC"
  if [[ ! -d $MININET_SRC/mininet/.git ]]; then
    git clone --depth 1 https://github.com/mininet/mininet.git "$MININET_SRC/mininet"
  fi
  # En 24.04 pip se niega a instalar en el sistema sin este permiso (PEP 668)
  ( cd "$MININET_SRC" && PIP_BREAK_SYSTEM_PACKAGES=1 PYTHON=python3 \
      mininet/util/install.sh -nfv )
  mininet_ok || morir "no se pudo instalar Mininet"
  ok "Mininet instalado desde el repositorio oficial"
fi

info "Habilitando Open vSwitch"
if command -v systemctl >/dev/null && [[ -d /run/systemd/system ]]; then
  systemctl enable --now openvswitch-switch >/dev/null 2>&1 \
    || systemctl restart openvswitch-switch
else
  service openvswitch-switch start
fi
ovs-vsctl --timeout=10 show >/dev/null && ok "Open vSwitch activo"

info "Cargando módulos del kernel"
MODULOS=(openvswitch vxlan sch_netem sch_htb)
for m in "${MODULOS[@]}"; do
  if modprobe "$m" 2>/dev/null; then ok "módulo $m"; else aviso "no pude cargar $m"; fi
done
mkdir -p /etc/modules-load.d
printf '%s\n' "${MODULOS[@]}" > /etc/modules-load.d/practica-sedes-wan.conf
ok "Módulos persistentes en /etc/modules-load.d/practica-sedes-wan.conf"

chmod +x "$DIR"/*.sh "$DIR/topologia.py" 2>/dev/null || true

info "Self-test: sudo mn --switch ovsbr --controller none --test pingall"
mn -c >/dev/null 2>&1 || true
SALIDA="$(mn --switch ovsbr --controller none --test pingall 2>&1 || true)"
mn -c >/dev/null 2>&1 || true
echo "$SALIDA" | grep -E 'Results|Error|error' || true
echo
if grep -q 'Results: 0% dropped' <<<"$SALIDA"; then
  printf '%s%s  INSTALACIÓN OK — Mininet y Open vSwitch funcionan.%s\n' "$C_OK" "$C_B" "$C_0"
  echo "  Siguiente paso:  sudo ./sede.sh demo      (prueba en una sola PC)"
else
  printf '%s%s  FALLO en el self-test de Mininet.%s\n' "$C_ERR" "$C_B" "$C_0"
  echo "$SALIDA" | tail -20
  exit 1
fi
