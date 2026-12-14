#!/usr/bin/env bash
# Pruebas automáticas hacia la otra sede: ping, MTU, traceroute e iperf3.
# Se corre en OTRA terminal mientras la sede está levantada con sede.sh
# (también existe el comando "verificar" dentro del CLI de Mininet).
#
#   sudo ./verificar.sh                 # desde la sede local (en demo: ambas)
#   sudo ./verificar.sh --desde quito   # elegir origen (útil en demo)
#   sudo ./verificar.sh --segundos 10   # duración de iperf3
set -euo pipefail

DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/comun.sh
source "$DIR/lib/comun.sh"
requiere_root "$@"

for c in nsenter iperf3 traceroute; do
  command -v "$c" >/dev/null || morir "falta '$c': corre sudo ./install.sh"
done

exec python3 "$DIR/lib/verificacion.py" "$@"
