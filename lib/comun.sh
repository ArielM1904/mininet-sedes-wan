# Funciones comunes para los scripts bash (se carga con "source").
# shellcheck shell=bash

# No dejar __pycache__ de root dentro del repo
export PYTHONDONTWRITEBYTECODE=1

if [[ -t 1 ]]; then
  C_OK=$'\033[32m'; C_ERR=$'\033[31m'; C_AV=$'\033[33m'; C_INF=$'\033[36m'; C_B=$'\033[1m'; C_0=$'\033[0m'
else
  C_OK=''; C_ERR=''; C_AV=''; C_INF=''; C_B=''; C_0=''
fi

ok()     { printf '  %s[ OK ]%s %s\n' "$C_OK" "$C_0" "$*"; }
aviso()  { printf '  %s[AVISO]%s %s\n' "$C_AV" "$C_0" "$*"; }
falla()  { printf '  %s[FALLA]%s %s\n' "$C_ERR" "$C_0" "$*"; }
info()   { printf '%s==>%s %s\n' "$C_INF" "$C_0" "$*"; }
morir()  { printf '%sError:%s %s\n' "$C_ERR" "$C_0" "$*" >&2; exit 1; }

requiere_root() {
  [[ ${EUID} -eq 0 ]] || morir "ejecuta con sudo: sudo $0 $*"
}

# Pregunta s/N; en modo no interactivo responde que no.
confirmar() {
  local resp
  [[ -t 0 ]] || return 1
  read -r -p "  ¿$1? [s/N] " resp || return 1
  [[ ${resp,,} == s* || ${resp,,} == y* ]]
}

es_ipv4() {
  [[ $1 =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] || return 1
  local o; for o in "${BASH_REMATCH[@]:1}"; do (( o <= 255 )) || return 1; done
}
