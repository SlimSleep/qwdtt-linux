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
#   4. создаёт запускачер ~/.local/bin/qwdtt-gui и ярлык в меню приложений.
#
# Повторный запуск безопасен: уже установленное не переустанавливается.
set -euo pipefail

REPO_TARBALL="https://github.com/SlimSleep/qwdtt-linux/archive/refs/heads/main.tar.gz"
REPO_RELEASES="https://github.com/SlimSleep/qwdtt-linux/releases"
BIN_DIR="$HOME/.local/bin"
APP_DIR="$HOME/.local/share/qwdtt-gui"
APPS_DIR="$HOME/.local/share/applications"

info() { printf '\033[1m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mОШИБКА:\033[0m %s\n' "$*" >&2; exit 1; }

fetch() {  # fetch URL OUT — скачать файл (curl или wget)
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 3 -o "$2" "$1" || die "не удалось скачать $1"
  else
    wget -q -O "$2" "$1" || die "не удалось скачать $1"
  fi
}

# ── 1. Зависимости ───────────────────────────────────────────────────────────

deps_ok() {
  python3 - <<'PY' >/dev/null 2>&1
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gtk, WebKit2  # noqa: F401
import requests  # noqa: F401
PY
}

install_deps() {
  local mgr=""
  if command -v pacman >/dev/null 2>&1; then mgr=pacman
  elif command -v apt-get >/dev/null 2>&1; then mgr=apt
  elif command -v dnf >/dev/null 2>&1; then mgr=dnf
  elif command -v zypper >/dev/null 2>&1; then mgr=zypper
  fi
  [ -n "$mgr" ] || die "не удалось определить пакетный менеджер — установите зависимости вручную (см. README)"

  local -a pkgs=()
  case "$mgr" in
    pacman) pkgs=(python python-gobject python-requests gtk3 webkit2gtk-4.1
                  wireguard-tools openresolv) ;;
    apt)    pkgs=(python3 python3-gi python3-requests gir1.2-gtk-3.0
                  gir1.2-webkit2-4.1 wireguard-tools openresolv) ;;
    dnf)    pkgs=(python3 python3-gobject python3-requests gtk3
                  webkit2gtk4.1 wireguard-tools openresolv) ;;
    zypper) pkgs=(python3 python3-gobject python3-requests gtk3
                  webkit2gtk4_1 wireguard-tools openresolv) ;;
  esac

  local sudo_cmd=""
  if [ "$(id -u)" -ne 0 ]; then
    command -v sudo >/dev/null 2>&1 || die "нужен sudo для установки пакетов"
    sudo_cmd=sudo
  fi

  info "Ставлю зависимости: ${pkgs[*]}"
  case "$mgr" in
    pacman) $sudo_cmd pacman -S --needed --noconfirm "${pkgs[@]}" ;;
    apt)    $sudo_cmd apt-get update -qq && $sudo_cmd apt-get install -y -qq "${pkgs[@]}" ;;
    dnf)    $sudo_cmd dnf install -y "${pkgs[@]}" ;;
    zypper) $sudo_cmd zypper --non-interactive install "${pkgs[@]}" ;;
  esac
}

command -v python3 >/dev/null 2>&1 || die "нет python3 — установите его и запустите скрипт снова"

if deps_ok; then
  info "Зависимости уже на месте"
else
  install_deps
  deps_ok || die "зависимости не подтянулись — см. README, раздел «Установка»"
fi

# ── 2. wdtt-client ───────────────────────────────────────────────────────────

mkdir -p "$BIN_DIR"
if [ -x "$BIN_DIR/wdtt-client" ]; then
  info "wdtt-client уже установлен: $BIN_DIR/wdtt-client"
else
  info "Качаю wdtt-client…"
  fetch "$REPO_RELEASES/latest/download/wdtt-client" "$BIN_DIR/wdtt-client.tmp"
  chmod +x "$BIN_DIR/wdtt-client.tmp"
  mv "$BIN_DIR/wdtt-client.tmp" "$BIN_DIR/wdtt-client"
fi

# ── 3. Приложение ────────────────────────────────────────────────────────────

# Если скрипт лежит в клона репозитория — ставим оттуда (develop-режим).
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [ -n "$SCRIPT_DIR" ] && [ -d "$SCRIPT_DIR/qwdtt_gui" ]; then
  APP_DIR="$SCRIPT_DIR"
  info "Приложение из клона: $APP_DIR"
elif [ -d "$APP_DIR/qwdtt_gui" ]; then
  info "Приложение уже установлено: $APP_DIR"
else
  info "Качаю приложение…"
  mkdir -p "$APP_DIR"
  fetch "$REPO_TARBALL" "$APP_DIR.tar.gz"
  tar -xz -C "$APP_DIR" --strip-components=1 -f "$APP_DIR.tar.gz"
  rm -f "$APP_DIR.tar.gz"
  [ -d "$APP_DIR/qwdtt_gui" ] || die "архив приложения распаковался не так"
fi

# ── 4. Запускачер и ярлык ────────────────────────────────────────────────────

mkdir -p "$BIN_DIR" "$APPS_DIR"

cat > "$BIN_DIR/qwdtt-gui" <<LAUNCHER
#!/usr/bin/env bash
# qWDTT GUI
export PYTHONPATH="${APP_DIR}\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m qwdtt_gui.main "\$@"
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
command -v polkit-kde-agent >/dev/null 2>&1 ||
  [ -n "${GNOME_DESKTOP_SESSION_ID:-}" ] ||
  warn "для режима «Системный VPN» нужен polkit-агент с диалогом пароля (KDE: polkit-kde-agent)"

info "Готово. Запуск: qwdtt-gui (или из меню приложений — «qWDTT»)"
