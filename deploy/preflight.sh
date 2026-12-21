# Shared installer checks. Sourced by install.sh and tests.
# Override VULTIMAIL_OS_RELEASE, VULTIMAIL_SYSTEMD_RUNTIME and VULTIMAIL_PID1_COMM in tests.

vultimail_os_release=${VULTIMAIL_OS_RELEASE:-/etc/os-release}
vultimail_systemd_runtime=${VULTIMAIL_SYSTEMD_RUNTIME:-/run/systemd/system}

vultimail_bot_user_ok() {
  local bot=${1:-}
  [[ $bot =~ ^[a-z_][a-z0-9_-]*$ ]] || return 1
  id "$bot" >/dev/null 2>&1 || return 1
  [[ $(id -u "$bot") != 0 ]]
}

vultimail_load_os() {
  ID=
  VERSION_ID=
  # shellcheck source=/dev/null
  source "$vultimail_os_release"
}

vultimail_supported_os() {
  vultimail_load_os
  case ${ID:-} in
    ubuntu)
      dpkg --compare-versions "${VERSION_ID:-0}" ge 22.04
      ;;
    debian)
      dpkg --compare-versions "${VERSION_ID:-0}" ge 12
      ;;
    *)
      return 1
      ;;
  esac
}

vultimail_pid1_comm() {
  if [[ -n ${VULTIMAIL_PID1_COMM:-} ]]; then
    printf '%s\n' "$VULTIMAIL_PID1_COMM"
  elif [[ -r /proc/1/comm ]]; then
    tr -d '\0\n' </proc/1/comm
    printf '\n'
  else
    ps -p 1 -o comm= | tr -d ' '
  fi
}

# systemd is running only when the runtime directory exists and PID 1 is systemd.
# A systemctl binary on disk is not sufficient.
vultimail_systemd_running() {
  [[ -d $vultimail_systemd_runtime ]] || return 1
  [[ $(vultimail_pid1_comm) == systemd ]]
}

vultimail_init_mode() {
  if vultimail_systemd_running; then
    printf 'systemd\n'
  else
    printf 'standalone\n'
  fi
}
