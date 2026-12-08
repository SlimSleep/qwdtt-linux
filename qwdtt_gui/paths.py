"""Пути и каталоги qWDTT GUI."""
from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "qwdtt-gui"

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP_NAME
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / APP_NAME

# Рабочие каталоги клиентов (там клиент пишет wg-turn.conf).
RUN_DIR = DATA_DIR / "run"

PROFILES_FILE = CONFIG_DIR / "profiles.json"
VK_SESSION_FILE = CONFIG_DIR / "vk-session.json"
# Постоянное хранилище кук WebKit2 (иначе вход в VK не переживает перезапуск).
COOKIE_DB = DATA_DIR / "cookies.sqlite"
MACHINE_ID_FILE = CONFIG_DIR / "machine-id"
# Журнал работы: бывает полезен для диагностики, но в нём раньше жили
# пароли из командной строки — держим закрытым и ротируем.
LOG_FILE = DATA_DIR / "gui.log"

def _find_client() -> Path:
    """Где лежит wdtt-client.

    Порядок: QWDTT_CLIENT > рядом с репозиторием > PATH > типовые места.
    Жёстко зашитого пути к чужой машине быть не может.
    """
    env = os.environ.get("QWDTT_CLIENT")
    if env:
        return Path(env)
    here = Path(__file__).resolve()
    for cand in (
        here.parent.parent.parent / "wdtt-client",   # <repo>/wdtt-client
        here.parent.parent / "wdtt-client",          # <repo>/gui/wdtt-client
        Path.home() / ".local" / "bin" / "wdtt-client",
        Path("/usr/local/bin/wdtt-client"),
        Path("/usr/bin/wdtt-client"),
    ):
        if cand.is_file():
            return cand
    import shutil as _shutil

    found = _shutil.which("wdtt-client")
    return Path(found) if found else here.parent.parent.parent / "wdtt-client"


CLIENT_BIN = _find_client()


def ensure_dirs() -> None:
    for d in (CONFIG_DIR, DATA_DIR, RUN_DIR):
        d.mkdir(parents=True, exist_ok=True)
    try:
        CONFIG_DIR.chmod(0o700)
        DATA_DIR.chmod(0o700)
        RUN_DIR.chmod(0o700)
    except OSError:
        pass
    # Файлы с секретами: пароли VPN, хеши звонков, куки VK-сессии.
    # Могли пострадать от старых версий (0644) или от umask — подправляем
    # на каждом старте, это дешевле, чем ловить момент записи.
    for f in (PROFILES_FILE, VK_SESSION_FILE, COOKIE_DB, LOG_FILE):
        restrict(f)


def restrict(path: Path, mode: int = 0o600) -> None:
    """Сузить права файла до owner-only. Ошибки игнорируем: не мешать
    работе программы из-за прав на уже существующем файле."""
    try:
        if path.exists():
            path.chmod(mode)
    except OSError:
        pass


def machine_id() -> str:
    """Стабильный ID машины — из него считается device_id для VK."""
    ensure_dirs()
    try:
        value = MACHINE_ID_FILE.read_text(encoding="utf-8").strip()
        if value:
            return value
    except OSError:
        pass
    import uuid

    value = uuid.uuid4().hex
    MACHINE_ID_FILE.write_text(value + "\n", encoding="utf-8")
    try:
        MACHINE_ID_FILE.chmod(0o600)
    except OSError:
        pass
    return value


def run_dir_for(profile_id: str) -> Path:
    d = RUN_DIR / profile_id
    d.mkdir(parents=True, exist_ok=True)
    try:
        d.chmod(0o700)
    except OSError:
        pass
    return d
