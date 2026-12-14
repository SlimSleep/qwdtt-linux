#!/usr/bin/env bash
# qWDTT GUI — установка одной командой.
#
#   curl -fsSL https://github.com/SlimSleep/qwdtt-linux/raw/main/install.sh | bash
#
# Что делает:
#   1. ставит системные зависимости (Python, GTK3, WebKit2, WireGuard) —
#      только если их ещё нет;
#   2. скачивает wdtt-client в ~/.local/bin;
#   3. кладёт приложение в ~/.local/share/qwdtt-gui
#      (если скрипт запущен не из клона репозитория);
#   4. создаёт запускатель ~/.local/bin/qwdtt-gui и ярлык в меню приложений.
#
# Повторный запуск обновляет клиент и приложение, не переустанавливая зависимости.
# Рабочие данные (куки VK, журнал, run/) при обновлении сохраняются.
set -euo pipefail

REPO_TARBALL="https://github.com/SlimSleep/qwdtt-linux/archive/refs/heads/main.tar.gz"
REPO_RELEASES="https://github.com/SlimSleep/qwdtt-linux/releases"
BIN_DIR="$HOME/.local/bin"
APP_DIR="$HOME/.local/share/qwdtt-gui"
APPS_DIR="$HOME/.local/share/applications"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/qwdtt-gui"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/qwdtt-gui"

info() { printf '\033[1m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mОШИБКА:\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'USAGE'
Использование:
  curl -fsSL .../install.sh | bash
  curl -fsSL .../install.sh | bash -s -- --update
  curl -fsSL .../install.sh | bash -s -- --uninstall
  bash install.sh --help

  --update       обновить клиент и приложение (поведение по умолчанию)
  --uninstall    полностью удалить приложение, клиент, ярлык и данные пользователя
  --help         показать эту справку
USAGE
}

ACTION="install"
case "${1:-}" in
  "") ;;
  --update) ACTION="update" ;;
  --uninstall) ACTION="uninstall" ;;
  --help|-h) usage; exit 0 ;;
  *) usage >&2; die "неизвестный параметр: $1" ;;
esac

app_running() {
  command -v pgrep >/dev/null 2>&1 || return 1
  local pid exe
  while IFS= read -r pid; do
    [ -n "$pid" ] || continue
    exe="$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)"
    case "$exe" in
      */python*|*/pypy*) return 0 ;;
    esac
  done < <(pgrep -f '[q]wdtt_gui[.]main' 2>/dev/null || true)
  return 1
}

if app_running; then
  die "qWDTT запущен — закройте приложение и повторите команду"
fi

fetch() {  # fetch URL OUT — скачать файл (curl или wget)
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 3 -o "$2" "$1" || die "не удалось скачать $1"
  else
    wget -q -O "$2" "$1" || die "не удалось скачать $1"
  fi
}

if [ "$ACTION" = uninstall ]; then
  rm -f -- "$BIN_DIR/wdtt-client" \
           "$BIN_DIR/qwdtt-gui" \
           "$APPS_DIR/qwdtt-gui.desktop"
  rm -rf -- "$APP_DIR" "$APP_DIR".update.* "$APP_DIR".backup.* \
            "$APP_DIR".data.*
  rm -rf -- "$CONFIG_DIR"
  rm -rf -- "$DATA_DIR"
  command -v update-desktop-database >/dev/null 2>&1 &&
    update-desktop-database "$APPS_DIR" 2>/dev/null || true
  info "qWDTT полностью удалён"
  exit 0
fi

# ── 1. Зависимости ───────────────────────────────────────────────────────────
#
# Проверяем каждую зависимость отдельно: по одной ошибке «не подтянулись»
# невозможно понять, что именно сломалось (issue #1). WebKit2 бывает 4.1
# (libsoup3) и 4.0 (libsoup2.4) — версии GI-биндингов обязаны совпадать.

detect_mgr() {
  if command -v pacman >/dev/null 2>&1; then echo pacman
  elif command -v apt-get >/dev/null 2>&1; then echo apt
  elif command -v dnf >/dev/null 2>&1; then echo dnf
  elif command -v zypper >/dev/null 2>&1; then echo zypper
  fi
}
MGR="${QWDTT_PKG_MANAGER:-$(detect_mgr)}"

# Проверка всех Python-зависимостей с человеческим отчётом.
# Код возврата 1 — чего-то не хватает.
deps_report() {
  "$PYTHON" - <<'PY'
import sys

failures = []


def check(label, func):
    try:
        detail = func()
    except Exception as exc:
        failures.append(label)
        print(f"  НЕТ  {label}: {type(exc).__name__}: {exc}")
    else:
        suffix = f" — {detail}" if detail else ""
        print(f"  OK   {label}{suffix}")


def pygobject():
    import gi
    return getattr(gi, "__version__", "")


def gtk3():
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk  # noqa: F401
    return ""


webkit_version = None


def webkit():
    global webkit_version
    import gi
    errors = []
    for version in ("4.1", "4.0"):
        try:
            gi.require_version("WebKit2", version)
            from gi.repository import WebKit2  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{version}: {exc}")
            continue
        webkit_version = version
        return f"WebKit2 {version}"
    raise RuntimeError("; ".join(errors))


def soup():
    import gi
    if webkit_version is None:
        raise RuntimeError("WebKit2 не найден")
    version = "3.0" if webkit_version == "4.1" else "2.4"
    gi.require_version("Soup", version)
    from gi.repository import Soup  # noqa: F401
    return f"Soup {version}"


def requests_mod():
    import requests
    return getattr(requests, "__version__", "")


print(f"Python: {sys.executable} {sys.version.split()[0]}")
check("PyGObject (gi)", pygobject)
check("GTK 3", gtk3)
check("WebKit2", webkit)
check("Soup (libsoup)", soup)
check("requests", requests_mod)
sys.exit(1 if failures else 0)
PY
}

deps_ok() { deps_report >/dev/null 2>&1; }

# Python из PATH может быть pyenv/conda и не видеть apt-шные python3-gi.
# Ищем интерпретатор, у которого есть все зависимости (Gtk/WebKit/Soup/requests).
select_python() {
  local cand
  for cand in "${QWDTT_PYTHON:-}" "$PYTHON" \
              "$(command -v python3 2>/dev/null || true)" \
              /usr/bin/python3 /usr/local/bin/python3; do
    [ -n "$cand" ] || continue
    cand="$(command -v "$cand" 2>/dev/null || true)"
    [ -n "$cand" ] && [ -x "$cand" ] || continue
    if PYTHON="$cand" deps_report >/dev/null 2>&1; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  # Ни один не подходит — вернуть текущий, чтобы отчёт показал причину.
  printf '%s\n' "$PYTHON"
}

have_tool() {
  command -v "$1" >/dev/null 2>&1 && return 0
  [ -x "/usr/bin/$1" ] || [ -x "/usr/sbin/$1" ] || [ -x "/sbin/$1" ]
}

run_root() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  else
    sudo "$@"
  fi
}

install_pkgs() {
  local -a pkgs=("$@")
  info "Ставлю: ${pkgs[*]}"
  # </dev/null и noninteractive: при `curl … | bash` stdin — это текст
  # скрипта, и debconf/apt не должны его вычитывать.
  case "$MGR" in
    pacman) run_root pacman -S --needed --noconfirm "${pkgs[@]}" </dev/null ;;
    apt)    run_root env DEBIAN_FRONTEND=noninteractive \
              apt-get install -y -qq "${pkgs[@]}" </dev/null ;;
    dnf)    run_root dnf install -y "${pkgs[@]}" </dev/null ;;
    zypper) run_root zypper --non-interactive install "${pkgs[@]}" </dev/null ;;
    *)      return 1 ;;
  esac
}

install_deps() {
  [ -n "$MGR" ] || {
    warn "не удалось определить пакетный менеджер — установите зависимости вручную (см. README)"
    return 1
  }
  if [ "$(id -u)" -ne 0 ] && ! command -v sudo >/dev/null 2>&1; then
    warn "для установки пакетов нужен sudo"
    return 1
  fi

  local -a gui_pkgs=() vpn_pkgs=() webkits=() extra_pkgs=()
  case "$MGR" in
    pacman) gui_pkgs=(python python-gobject python-requests gtk3)
            vpn_pkgs=(wireguard-tools iproute2)
            webkits=(webkit2gtk-4.1 webkit2gtk-4.0)
            extra_pkgs=(python-pysocks) ;;
    apt)    gui_pkgs=(python3 python3-gi python3-requests gir1.2-gtk-3.0)
            vpn_pkgs=(wireguard-tools iproute2)
            webkits=(gir1.2-webkit2-4.1 gir1.2-webkit2-4.0)
            extra_pkgs=(python3-socks) ;;
    dnf)    gui_pkgs=(python3 python3-gobject python3-requests gtk3)
            vpn_pkgs=(wireguard-tools iproute)
            webkits=(webkit2gtk4.1 webkit2gtk4.0)
            extra_pkgs=(python3-pysocks) ;;
    zypper) gui_pkgs=(python3 python3-gobject python3-requests gtk3)
            vpn_pkgs=(wireguard-tools iproute2)
            webkits=(webkit2gtk4_1 webkit2gtk4_0)
            extra_pkgs=(python3-PySocks) ;;
  esac

  # На apt списки пакетов могли устареть: без update пакета 4.1 просто нет.
  if [ "$MGR" = apt ]; then
    run_root env DEBIAN_FRONTEND=noninteractive \
      apt-get update -qq </dev/null ||
      warn "apt-get update не удался — пробую с текущими списками"
  fi

  install_pkgs "${gui_pkgs[@]}" || return 1

  local pkg
  for pkg in "${webkits[@]}"; do
    if install_pkgs "$pkg"; then
      break
    fi
    warn "пакет $pkg не установился — пробую следующий вариант WebKit"
  done

  # Без wireguard-tools работает SOCKS5-режим, поэтому это не фатально.
  install_pkgs "${vpn_pkgs[@]}" ||
    warn "wireguard-tools/iproute не установились — системный VPN будет недоступен"

  # PySocks нужен только для замера скорости в режиме SOCKS5; его
  # отсутствие не должно валить установку GUI.
  if [ "${#extra_pkgs[@]}" -gt 0 ]; then
    install_pkgs "${extra_pkgs[@]}" ||
      warn "PySocks не установился — замер скорости в SOCKS5 будет недоступен"
  fi
  return 0
}

if ! command -v python3 >/dev/null 2>&1; then
  warn "python3 не найден — устанавливаю его вместе с зависимостями"
  install_deps || true
  hash -r 2>/dev/null || true
fi
command -v python3 >/dev/null 2>&1 ||
  die "нет python3 — установите python3 и запустите скрипт снова"
PYTHON="${QWDTT_PYTHON:-$(command -v python3)}"
PYTHON="$(select_python)"

if deps_ok; then
  info "Зависимости уже на месте ($PYTHON)"
else
  info "Проверяю, чего не хватает…"
  deps_report || true
  if ! install_deps; then
    warn "установка пакетов завершилась с ошибкой"
  fi
  PYTHON="$(select_python)"
  if deps_ok; then
    info "Зависимости установлены ($PYTHON)"
  else
    deps_report || true
    die "не хватает зависимостей для $PYTHON. Установите вручную по README, раздел «Установка» (нужны GTK3, WebKit2 4.1 или 4.0, PyGObject и requests)."
  fi
fi

if ! have_tool wg-quick || ! have_tool ip; then
  warn "нет wg-quick или ip: режим «Системный VPN» не заработает, SOCKS5 будет доступен"
fi

# ── 2. wdtt-client ───────────────────────────────────────────────────────────

mkdir -p "$BIN_DIR"
if [ -x "$BIN_DIR/wdtt-client" ]; then
  info "Обновляю wdtt-client: $BIN_DIR/wdtt-client"
else
  info "Качаю wdtt-client…"
fi
fetch "$REPO_RELEASES/latest/download/wdtt-client" "$BIN_DIR/wdtt-client.tmp"
chmod +x "$BIN_DIR/wdtt-client.tmp"
mv -f "$BIN_DIR/wdtt-client.tmp" "$BIN_DIR/wdtt-client"

# ── 3. Приложение ────────────────────────────────────────────────────────────

# Если скрипт лежит в клона репозитория — ставим оттуда (develop-режим).
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [ -n "$SCRIPT_DIR" ] && [ -d "$SCRIPT_DIR/qwdtt_gui" ]; then
  APP_DIR="$SCRIPT_DIR"
  info "Приложение из клона: $APP_DIR"
else
  if [ -d "$APP_DIR" ]; then
    info "Обновляю приложение: $APP_DIR"
  else
    info "Устанавливаю приложение: $APP_DIR"
  fi
  local_tmp="${APP_DIR}.update.$$"
  local_backup="${APP_DIR}.backup.$$"
  local_data="${APP_DIR}.data.$$"
  # Код приложения и рабочие данные живут в одном каталоге. При замене
  # кода переносим данные отдельно, иначе обновление стирает куки VK,
  # журнал и запущенные профили.
  keep_paths=(cookies.sqlite cookies.sqlite-wal cookies.sqlite-shm
              cookies.sqlite-journal gui.log gui.log.1 crash.log run)
  rm -rf -- "$local_tmp" "$local_backup" "$local_data"
  mkdir -p "$local_tmp"
  fetch "$REPO_TARBALL" "$local_tmp.tar.gz"
  tar -xz -C "$local_tmp" --strip-components=1 -f "$local_tmp.tar.gz"
  rm -f -- "$local_tmp.tar.gz"
  [ -d "$local_tmp/qwdtt_gui" ] || {
    rm -rf -- "$local_tmp"
    die "архив приложения распаковался не так"
  }
  if [ -d "$APP_DIR" ]; then
    mkdir -p "$local_data"
    for name in "${keep_paths[@]}"; do
      if [ -e "$APP_DIR/$name" ]; then
        mv "$APP_DIR/$name" "$local_data/$name"
      fi
    done
    mv "$APP_DIR" "$local_backup"
  fi
  if mv "$local_tmp" "$APP_DIR"; then
    for name in "${keep_paths[@]}"; do
      if [ -e "$local_data/$name" ]; then
        mv "$local_data/$name" "$APP_DIR/$name"
      fi
    done
    rm -rf -- "$local_data" "$local_backup"
  else
    [ ! -d "$APP_DIR" ] || rm -rf -- "$APP_DIR"
    [ ! -d "$local_backup" ] || mv "$local_backup" "$APP_DIR"
    if [ -d "$local_data" ] && [ -d "$APP_DIR" ]; then
      for name in "${keep_paths[@]}"; do
        if [ -e "$local_data/$name" ]; then
          mv "$local_data/$name" "$APP_DIR/$name"
        fi
      done
    fi
    rm -rf -- "$local_tmp" "$local_data"
    die "не удалось заменить установку приложения"
  fi
fi

# ── 4. Запускачер и ярлык ────────────────────────────────────────────────────

mkdir -p "$BIN_DIR" "$APPS_DIR"

APP_Q=$(printf '%q' "$APP_DIR")
PYTHON_Q=$(printf '%q' "$PYTHON")

cat > "$BIN_DIR/qwdtt-gui" <<LAUNCHER
#!/usr/bin/env bash
# qWDTT GUI
export PYTHONPATH=${APP_Q}\${PYTHONPATH:+:\$PYTHONPATH}
exec ${PYTHON_Q} -m qwdtt_gui.main "\$@"
LAUNCHER
chmod +x "$BIN_DIR/qwdtt-gui"

cat > "$APPS_DIR/qwdtt-gui.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=qWDTT
Comment=VPN через TURN-звонки VK
Exec=$BIN_DIR/qwdtt-gui
Icon=network-vpn-symbolic
Terminal=false
Categories=Network;
StartupNotify=true
DESKTOP
command -v update-desktop-database >/dev/null 2>&1 &&
  update-desktop-database "$APPS_DIR" 2>/dev/null || true

# ── Итог ─────────────────────────────────────────────────────────────────────

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) warn "добавьте $BIN_DIR в PATH (~/.bashrc: export PATH=\"\$HOME/.local/bin:\$PATH\")" ;;
esac
polkit_agent_ok() {
  command -v pgrep >/dev/null 2>&1 &&
    pgrep -f 'polkit.*agent|authentication-agent' >/dev/null 2>&1 && return 0
  local bin
  for bin in polkit-kde-agent polkit-kde-authentication-agent-1 \
             polkit-gnome-authentication-agent-1 \
             polkit-mate-authentication-agent-1 xfce-polkit lxpolkit; do
    command -v "$bin" >/dev/null 2>&1 && return 0
  done
  local path
  for path in /usr/lib/polkit-1/polkit-agent-helper-1 \
              /usr/libexec/polkit-kde-authentication-agent-1 \
              /usr/lib/polkit-kde-authentication-agent-1; do
    [ -x "$path" ] && return 0
  done
  return 1
}
polkit_agent_ok ||
  [ -n "${GNOME_DESKTOP_SESSION_ID:-}" ] ||
  warn "для режима «Системный VPN» нужен polkit-агент с диалогом пароля (KDE: polkit-kde-agent)"

info "Готово. Запуск: qwdtt-gui (или из меню приложений — «qWDTT»)"
info "Для подключения нужен VPS с серверной частью qWDTT (wdtt-server): адрес, DTLS-порт и пароль доступа — подробности в README."
