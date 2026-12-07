"""Профили («ключи») подключения: хранение, импорт/экспорт qwdtt://config."""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from .paths import PROFILES_FILE, ensure_dirs, machine_id

# ── Нормализация хеша VK (порт stripVkUrlStatic из SettingsStore.kt) ──────────

_VK_PREFIXES = (
    "https://vk.com/call/join/",
    "http://vk.com/call/join/",
    "https://m.vk.com/call/join/",
    "http://m.vk.com/call/join/",
    "https://vk.ru/call/join/",
    "http://vk.ru/call/join/",
    "https://m.vk.ru/call/join/",
    "http://m.vk.ru/call/join/",
    "m.vk.com/call/join/",
    "vk.com/call/join/",
    "m.vk.ru/call/join/",
    "vk.ru/call/join/",
)


def strip_vk_hash(text: str) -> str:
    s = (text or "").strip()
    lower = s.lower()
    for prefix in _VK_PREFIXES:
        if lower.startswith(prefix):
            s = s[len(prefix):]
            break
    for sep in ("?", "#"):
        idx = s.find(sep)
        if idx != -1:
            s = s[:idx]
    return s.rstrip("/")


def parse_hashes(raw: str) -> list[str]:
    """Список хешей из строки (запятые/переносы/пробелы), без дублей."""
    out: list[str] = []
    seen: set[str] = set()
    for chunk in (raw or "").replace(";", ",").replace("\n", ",").split(","):
        h = strip_vk_hash(chunk)
        if len(h) >= 8 and h not in seen:
            seen.add(h)
            out.append(h)
    return out


# ── Профиль ──────────────────────────────────────────────────────────────────


@dataclass
class Profile:
    id: str = ""
    name: str = "Новый профиль"
    peer: str = ""
    password: str = ""
    hashes: str = ""
    workers: int = 18
    listen_port: int = 9000
    mode: str = "vpn"                      # vpn | socks
    socks_addr: str = "127.0.0.1:1080"
    account_per_hash: int = 8              # квота VK — 10
    obfs: str = "audio"                    # audio | video
    go_dns: str = "yandex"
    turn_port: str = ""                    # пусто = порт из creds VK
    turn_transport: str = ""               # пусто = udp
    diag_key: str = ""
    device_ids: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            self.id = uuid.uuid4().hex[:12]

    def hash_list(self) -> list[str]:
        return parse_hashes(self.hashes)

    def device_id_for(self, h: str) -> str:
        """Постоянный device_id на пару «машина + звонок» (как в VkApiJoin.kt)."""
        import uuid as _uuid

        key = self.device_ids.get(h)
        if not key:
            key = str(_uuid.uuid5(_uuid.NAMESPACE_DNS, f"qwdtt-gui:{machine_id()}:{h}"))
            self.device_ids[h] = key
        return key

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Profile":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


def default_profile() -> Profile:
    """Заготовка нового профиля: только настройки, никаких чужих данных.

    Сервер, пароль и хеши приходят из ссылки (или заполняются вручную) —
    в коде они не хранятся, иначе репозиторий утаскивает чужой ключ.
    """
    return Profile(
        name="Новый профиль",
        peer="",
        password="",
        hashes="",
        workers=18,
        listen_port=9000,
        mode="vpn",
    )


# ── Хранилище ────────────────────────────────────────────────────────────────


class ProfileStore:
    def __init__(self, path: Path = PROFILES_FILE) -> None:
        self.path = path
        self.profiles: list[Profile] = []
        self.active_id: str = ""
        self.load()

    def load(self) -> None:
        ensure_dirs()
        if not self.path.exists():
            seed = default_profile()
            self.profiles = [seed]
            self.active_id = seed.id
            self.save()
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.profiles = [Profile.from_dict(p) for p in data.get("profiles", [])]
            self.active_id = data.get("active_id", "")
        except (OSError, ValueError, TypeError):
            self.profiles = []
            self.active_id = ""
        if not self.profiles:
            seed = default_profile()
            self.profiles = [seed]
            self.active_id = seed.id
        if not any(p.id == self.active_id for p in self.profiles):
            self.active_id = self.profiles[0].id

    def save(self) -> None:
        ensure_dirs()
        payload = {
            "profiles": [p.to_dict() for p in self.profiles],
            "active_id": self.active_id,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, profile_id: str) -> Profile | None:
        for p in self.profiles:
            if p.id == profile_id:
                return p
        return None

    @property
    def active(self) -> Profile | None:
        return self.get(self.active_id)

    def add(self, profile: Profile) -> Profile:
        self.profiles.append(profile)
        self.active_id = profile.id
        self.save()
        return profile

    def remove(self, profile_id: str) -> None:
        self.profiles = [p for p in self.profiles if p.id != profile_id]
        if self.active_id == profile_id:
            self.active_id = self.profiles[0].id if self.profiles else ""
        self.save()

    def update(self, profile: Profile) -> None:
        for i, p in enumerate(self.profiles):
            if p.id == profile.id:
                self.profiles[i] = profile
                break
        else:
            self.profiles.append(profile)
        self.save()


# ── Ссылка qwdtt://config ────────────────────────────────────────────────────


def build_link(profile: Profile) -> str:
    hashes = ",".join(profile.hash_list())
    params = [
        ("name", profile.name),
        ("peer", profile.peer),
        ("hashes", hashes),
        ("workers", str(profile.workers)),
        ("port", str(profile.listen_port)),
        ("pass", profile.password),
    ]
    if profile.diag_key:
        params.append(("dk", profile.diag_key))
    query = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in params)
    return f"qwdtt://config?{query}"


def parse_link(text: str) -> Profile | None:
    """Разбор qwdtt://config?... (и qwdtt:config?...) в профиль."""
    s = (text or "").strip()
    if not s:
        return None
    if s.startswith("qwdtt:config"):
        s = "qwdtt://config" + s[len("qwdtt:config"):]
    if not s.startswith("qwdtt://config"):
        return None
    try:
        parsed = urlparse(s)
        q = parse_qs(parsed.query, keep_blank_values=True)

        def one(key: str, default: str = "") -> str:
            vals = q.get(key)
            return vals[0] if vals else default

        peer = one("peer")
        if not peer:
            return None
        workers = one("workers", "9")
        port = one("port", "9000")
        return Profile(
            name=one("name", "Импортированный"),
            peer=peer,
            password=one("pass") or one("password"),
            hashes=one("hashes") or one("vkHashes"),
            workers=int(workers) if workers.isdigit() else 9,
            listen_port=int(port) if port.isdigit() else 9000,
            diag_key=one("dk"),
        )
    except (ValueError, TypeError):
        return None


# ── Короткая ссылка wdtt:// (из Telegram-бота) ───────────────────────────────
#
# Формат в бинарнике сервера (main.botLoop): wdtt://%s:%s:%s:%s:%s:%s
# Порядок портов подтверждён подсказкой бота «(DTLS,WG,TUN): 56000,56001,9000»:
#   [0] хост, [1] DTLS-порт, [2] WG-порт, [3] TUN-порт, [4] пароль, [5] хеш.
# Клиенту нужны только хост + DTLS-порт (флаг -peer «адрес:порт VPS»),
# пароль и хеш. Порты WG/TUN серверные, в профиль не переносим.

_WDTT_PREFIX = "wdtt://"


def parse_wdtt_link(text: str) -> Profile | None:
    """Разбор короткой ссылки wdtt://host:dtls:wg:tun:password:hash."""
    s = (text or "").strip()
    if not s.lower().startswith(_WDTT_PREFIX):
        return None
    parts = s[len(_WDTT_PREFIX):].lstrip("/").split(":")
    if len(parts) != 6:
        return None
    host, dtls, _wg, _tun, password, h = (p.strip() for p in parts)
    if not host or not dtls.isdigit() or not password:
        return None
    h = strip_vk_hash(h)
    if len(h) < 8:
        return None
    port = int(dtls)
    if not 0 < port < 65536:
        return None
    return Profile(
        name=f"Ключ {host}",
        peer=f"{host}:{port}",
        password=password,
        hashes=h,
    )


# ── «Вставь одну ссылку — остальное подставится само» ────────────────────────

# Ссылка на звонок: https://vk.com/call/join/<хеш> (и m./vk.ru/варианты)
_VK_CALL_RE = re.compile(
    r"^(?:https?://)?(?:www\.|m\.)?vk\.(?:com|ru)/call/join/"
    r"([A-Za-z0-9_\-]+)", re.I)
# «Голый» хеш звонка (base64url)
_BARE_HASH_RE = re.compile(r"^[A-Za-z0-9_\-]{8,}$")
# Параметры, которые новый «ключ» наследует от текущего профиля:
# сервер/пароль/настройки вводить заново не нужно.
_INHERIT_FIELDS = (
    "peer", "password", "workers", "listen_port", "mode", "socks_addr",
    "account_per_hash", "obfs", "go_dns", "turn_port", "turn_transport",
)

LINK_HELP = (
    "Не удалось разобрать ссылку. Поддерживаются:\n"
    "  • ссылка на звонок VK — https://vk.com/call/join/<хеш>\n"
    "  • просто хеш звонка\n"
    "  • короткий ключ из бота — wdtt://host:56000:56001:9000:пароль:хеш\n"
    "  • полный ключ — qwdtt://config?peer=…&pass=…&hashes=…"
)


def extract_vk_hash(text: str) -> str:
    """Хеш звонка из ссылки VK или из «голого» хеша. Пусто = не разобрано."""
    s = (text or "").strip()
    if not s:
        return ""
    m = _VK_CALL_RE.match(s)
    if m:
        return m.group(1) if len(m.group(1)) >= 8 else ""
    # Иногда в буфер попадает ссылка с параметрами/хвостом.
    parts = s.split()
    if parts:
        m = _VK_CALL_RE.match(parts[0])
        if m and len(m.group(1)) >= 8:
            return m.group(1)
    if _BARE_HASH_RE.match(s):
        return s
    return ""


def derived_profile(base: Profile | None, name: str) -> Profile:
    """Новый профиль: настройки сервера от текущего, хеши — пустые."""
    p = Profile(name=name)
    if base is not None:
        for f in _INHERIT_FIELDS:
            setattr(p, f, getattr(base, f))
    return p


def parse_any_link(text: str, base: Profile | None = None
                   ) -> tuple[Profile | None, str]:
    """Разбор любой ссылки профиля. Возвращает (профиль, текст ошибки).

    Понимает и полный ключ `qwdtt://config?...`, и ссылку на звонок VK,
    и просто хеш звонка. Всё, чего нет в ссылке, берётся из `base`
    (текущий профиль) — чтобы не заполнять сервер и пароль руками.
    """
    s = (text or "").strip()
    if not s:
        return None, "Пустая ссылка."

    link = parse_link(s)
    wdtt = None
    if link is None:
        wdtt = parse_wdtt_link(s)
        link = wdtt
    if link is None and "qwdtt:" in s[:64]:
        return None, ("Ссылка qwdtt://config похожа на правильную, но в ней "
                      "нет параметра peer=… — нужна полная ссылка.")
    if link is not None:
        if not link.password and base is not None:
            link.password = base.password
        if not link.peer and base is not None:
            link.peer = base.peer
        # wdtt:// несёт только сервер/пароль/хеш: режим, воркеры, DNS, TURN
        # берём у текущего ключа, чтобы «вставил ссылку — подключил».
        if wdtt is not None and base is not None:
            for f in _INHERIT_FIELDS:
                if f not in ("peer", "password"):
                    setattr(link, f, getattr(base, f))
        return link, ""

    h = extract_vk_hash(s)
    if not h:
        return None, LINK_HELP
    if base is None:
        base = default_profile()

    p = derived_profile(base, f"VK {h[:8]}")
    p.hashes = h
    return p, ""
