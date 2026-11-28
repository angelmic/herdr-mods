# Herdr interactive Codex sessions use a private app-server for decision delivery.
_superme_delegate_codex() {
  if [[ -z ${HC_TERMINAL_ID:-} || ! -t 0 || ! -t 1 ]]; then
    command codex "$@"
    return $?
  fi
  local -a tui_args=("$@")
  [[ ${tui_args[1]-} == --no-daemon ]] && shift tui_args
  case ${tui_args[1]-} in
    ''|resume|--no-alt-screen) ;;
    agents|exec|e|review|login|logout|mcp|plugin|app-server|remote-control|app|completion|update|doctor|sandbox|debug|apply|queue|archive|delete|migrate-rollouts|migrate-nfs-db|unarchive|fork|cloud|exec-server|features|help|-*)
      command codex "$@"
      return $?
      ;;
  esac
  local arg
  for arg in "${tui_args[@]}"; do
    if [[ $arg == --remote* ]]; then
      command codex "$@"
      return $?
    fi
  done
  python3 "${CODEX_HOME:-$HOME/.codex}/hooks/codex-structured.py" launch -- "${tui_args[@]}"
}
