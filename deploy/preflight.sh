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

# The installer, MCP client and login owner can be three distinct roles.
vultimail_check_roles() {
  local bot=$1 owner=$2 groups
  vultimail_bot_user_ok "$bot" && [[ $bot != vultimail ]] ||
    { echo 'Specify an existing non-root bot distinct from the connector worker.' >&2; return 1; }
  if [[ -z $owner ]]; then
    [[ $bot != "${SUDO_USER:-}" ]] ||
      { echo 'When the bot runs sudo, specify a separate trusted account with --owner OWNER_LINUX_USER.' >&2; return 1; }
    return 0
  fi
  vultimail_bot_user_ok "$owner" && [[ $owner != vultimail && $(id -u "$owner") != "$(id -u "$bot")" ]] ||
    { echo 'Choose an existing non-root owner separate from the bot and connector worker.' >&2; return 1; }
  groups=$(id -Gn "$owner") || return 1
  [[ " $groups " != *" vultimail-clients "* ]] ||
    { echo 'The login owner must not belong to vultimail-clients.' >&2; return 1; }
}

vultimail_owner_rules() {
  local uid=$1 action
  [[ $uid =~ ^[1-9][0-9]*$ ]] || return 1
  for action in --policy --activate-lite --reset-lite --save-simplelogin --save-senders --save-filters --save-schedule --save-calendar-admin; do
    printf '#%s ALL=(root) NOPASSWD: NOSETENV: /usr/local/bin/vultimail-setup %s\n' "$uid" "$action"
  done
}
