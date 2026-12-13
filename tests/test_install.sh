#!/usr/bin/env bash
# Проверки install.sh: синтаксис и обязательные шаги установки.
# Запуск: bash tests/test_install.sh
set -euo pipefail
cd "$(dirname "$0")/.."

fails=0
check() {  # check "описание" команда...
  local desc="$1"; shift
  if "$@" >/dev/null 2>&1; then
    echo "OK   $desc"
  else
    echo "FAIL $desc"
    fails=$((fails + 1))
  fi
}

not_grep() { ! grep -q "$1" install.sh; }

check "синтаксис bash -n" bash -n install.sh
check "исполняемый" test -x install.sh
check "есть установка зависимостей" grep -q "install_deps" install.sh
check "есть пакеты для pacman" grep -q "webkit2gtk-4.1" install.sh
check "есть пакеты для apt" grep -q "gir1.2-webkit2-4.1" install.sh
check "есть пакеты для dnf" grep -q "webkit2gtk4.1" install.sh
check "есть пакеты для zypper" grep -q "webkit2gtk4_1" install.sh
check "есть fallback WebKit 4.0" grep -q "webkit2gtk-4.0" install.sh
check "есть проверка Soup" grep -q "Soup" install.sh
check "диагностика по каждой зависимости" grep -q "deps_report" install.sh
check "apt без debconf-диалогов" grep -q "DEBIAN_FRONTEND=noninteractive" install.sh
check "не читает stdin скрипта" grep -q "</dev/null" install.sh
check "PySocks ставится опционально" grep -q "python3-socks" install.sh
check "сбой PySocks не валит установку" grep -q "PySocks не установился" install.sh
check "openresolv не обязателен" not_grep "openresolv"
check "качает wdtt-client из Releases" grep -q "latest/download/wdtt-client" install.sh
check "качает архив приложения" grep -q "archive/refs/heads/main.tar.gz" install.sh
check "повторный запуск обновляет клиент" grep -q "Обновляю wdtt-client" install.sh
check "повторный запуск обновляет приложение" grep -q "Обновляю приложение" install.sh
check "обновление сохраняет куки VK" grep -q "cookies.sqlite" install.sh
check "обновление сохраняет журнал" grep -q "gui.log" install.sh
check "обновление сохраняет рабочие данные" grep -q "crash.log" install.sh
check "запущенное приложение не даёт обновиться" grep -q "app_running" install.sh
check "есть явная команда update" grep -q -- "--update" install.sh
check "есть команда полного удаления" grep -q -- "--uninstall" install.sh
check "удаление очищает данные" grep -q 'rm -rf -- "$CONFIG_DIR"' install.sh
check "удаление очищает локальные данные" grep -q 'rm -rf -- "$DATA_DIR"' install.sh
check "удаление чистит временные каталоги" grep -q '\.backup\.' install.sh
check "создаёт запускачер" grep -q 'qwdtt_gui.main' install.sh
check "создаёт .desktop" grep -q "qwdtt-gui.desktop" install.sh
check "идемпотентен (проверка перед установкой)" grep -q "deps_ok; then" install.sh
check "set -euo pipefail" grep -q "set -euo pipefail" install.sh
check "без плейсхолдеров" not_grep "placeholder"

echo
if [ "$fails" -gt 0 ]; then
  echo "ПРОВАЛЕНО: $fails"
  exit 1
fi
echo "ВСЁ ОК"
