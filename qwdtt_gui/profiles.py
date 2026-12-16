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
    # Автоматический звонок: GUI сам создаёт комнату VK через calls.start.
    # auto_call_hash/id переживают перезапуск, чтобы не плодить звонки.
    auto_call: bool = False
    auto_call_hash: str = ""
    auto_call_id: str = ""
    workers: int = 18
    listen_port: int = 9000
    mode: str = "vpn"                      # vpn | socks
    socks_addr: str = "127.0.0.1:1080"
    account_per_hash: int = 8              # квота VK — 10
    obfs: str = "audio"                    # audio | video
    go_dns: str = "yandex"
    turn_port: str = ""                    # пусто = порт из creds VK
    turn_transport: str = ""               # пусто = авто: udp, таймаут → 1 повтор tcp
    # В системном VPN: подменять системный DNS на DNS из конфига сервера.
    # Иначе запросы идут к роутеру/провайдеру мимо туннеля (утечка DNS).
    dns_tunnel: bool = True
    diag_key: str = ""
    device_ids: dict = field(default_factory=dict)
    # Когда профиль последний раз реально использовался для подключения.
    # Нужно, чтобы в списке удалить забытые ключи одним нажатием.
    last_used: float = 0.0

    def __post_init__(self) -> None:
        if not self.id:
            self.id = uuid.uuid4().hex[:12]

    def hash_list(self) -> list[str]:
        return parse_hashes(self.hashes)

    def device_id_for(self, h: str) -> str:
        """Постоянный device_id только на машину (без привязки к хешу звонка).

        Раньше ID считали от «машина + хеш», поэтому на одном ПК с 4 хешами
        сервер видел 4 разных устройства и расходовал лимит подписки.
        Теперь ID зависит только от machine_id — все подписки с этого ПК —
        одно устройство. Аргумент h оставлен для совместимости вызова.
        """
        import uuid as _uuid

        key = self.device_ids.get("machine")
        if not key:
            key = str(_uuid.uuid5(_uuid.NAMESPACE_DNS, f"qwdtt-gui:{machine_id()}"))
            self.device_ids["machine"] = key
        return key

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Profile":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        defaults = cls()
        values: dict = {}
        for key, value in data.items():
            if key not in known:
                continue
            default = getattr(defaults, key)
            if key == "last_used":
                # JSON может дать целое — принимаем оба числовых типа.
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    values[key] = float(value)
                continue
            if isinstance(default, bool):
                # bool — подкласс int, поэтому общая проверка ниже его
                # отбрасывала бы (а флаг auto_call должен сохраняться).
                if isinstance(value, bool):
                    values[key] = value
                continue
            if (isinstance(value, type(default))
                    and not isinstance(value, bool)):
                values[key] = value
            # Битое поле (строка вместо числа, список вместо строки…)
            # игнорируем: профиль должен загрузиться, а не уронить GUI.
        return cls(**values)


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
            if not isinstance(data, dict):
                raise ValueError("profiles.json: ожидался объект")
            raw_profiles = data.get("profiles", [])
            if not isinstance(raw_profiles, list):
                raise ValueError("profiles.json: profiles должен быть списком")
            self.profiles = [Profile.from_dict(p) for p in raw_profiles
                             if isinstance(p, dict)]
            active_id = data.get("active_id", "")
            self.active_id = active_id if isinstance(active_id, str) else ""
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
        # В файле — пароли VPN и хеши звонков: write_text() берёт umask
        # (обычно 0644), поэтому сузим права до своих, пока файл не увидели
        # другие пользователи.
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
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
    if profile.auto_call:
        params.append(("auto", "1"))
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
        workers_raw = one("workers")
        port_raw = one("port")
        workers = int(workers_raw) if (
            workers_raw.isdigit() and 1 <= int(workers_raw) <= 64) else 9
        port = _port_ok(port_raw) or 9000
        p = Profile(
            name=one("name") or "Импортированный",
            peer=peer,
            password=one("pass") or one("password"),
            hashes=one("hashes") or one("vkHashes"),
            workers=workers,
            listen_port=port,
            diag_key=one("dk"),
            auto_call=one("auto").lower() in ("1", "true", "yes", "on"),
        )
        # Что ссылка дала явно — это нельзя затирать наследованием от base.
        # Значения по умолчанию (9 воркеров, 9000) явными не считаются:
        # иначе они перебивали бы настройки текущего профиля.
        given: set[str] = {"peer"}
        if one("pass") or one("password"):
            given.add("password")
        if one("hashes") or one("vkHashes"):
            given.add("hashes")
        if one("name"):
            given.add("name")
        if _port_ok(port_raw) is not None:
            given.add("listen_port")
        if workers_raw.isdigit() and 1 <= int(workers_raw) <= 64:
            given.add("workers")
        if one("dk"):
            given.add("diag_key")
        if one("auto"):
            given.add("auto_call")
        p._from_link = given  # type: ignore[attr-defined]
        return p
    except (ValueError, TypeError):
        return None


# ── Ссылки wdtt:// (из Telegram-бота) ────────────────────────────────────────
#
# Есть две формы:
#   1) Новая, с query-строкой (v=1): wdtt://connect?v=1&host=…&dtls=56000
#      &wg=56001&local=9000&password=…&hashes=h1%2Ch2&name=%40ник
#   2) Старая, позиционная: wdtt://host:56000:56001:9000:пароль:хеш
#      (порядок портов из подсказки бота «(DTLS,WG,TUN): 56000,56001,9000»)
#
# Клиенту нужны только хост + DTLS-порт (флаг -peer «адрес:порт VPS»),
# пароль и хеши. WG/TUN — серверные; `local` — локальный listen-порт GUI.

_WDTT_PREFIX = "wdtt://"


def _port_ok(raw: str) -> int | None:
    raw = (raw or "").strip()
    if not raw.isdigit():
        return None
    port = int(raw)
    return port if 0 < port < 65536 else None


# Синонимы параметров в wdtt://connect: боты и скрипты шлют ключи с
# разными именами (port вместо dtls, pass вместо password и т.п.).
_WDTT_ALIASES: dict[str, tuple[str, ...]] = {
    "host": ("host", "server", "address", "addr", "ip"),
    "dtls": ("dtls", "port", "dtls_port"),
    "password": ("password", "pass", "pwd"),
    "hashes": ("hashes", "hash", "vk", "vk_hashes", "vkHashes"),
    "local": ("local", "listen", "local_port", "listen_port"),
    "name": ("name", "title", "nick"),
}


def _host_and_port(raw: str) -> tuple[str, int | None]:
    """`host`, `host:port`, `https://host:port/path`, `[IPv6]:port` → (host, port).

    Боты присылают host по-разному; если порт уже есть в host, он имеет
    смысл DTLS-порта. Иначе из `example.org:56000` получался peer
    `example.org:56000:56000` и клиент падал на «too many colons».
    """
    value = (raw or "").strip()
    if not value:
        return "", None
    if "://" in value:
        parsed = urlparse(value)
        value = parsed.netloc or parsed.path
    value = value.split("/", 1)[0].split("?", 1)[0]
    if value.startswith("["):
        end = value.find("]")
        if end != -1:
            host = value[:end + 1]
            rest = value[end + 1:]
            if rest.startswith(":"):
                return host, _port_ok(rest[1:])
            return host, None
    if value.count(":") == 1:
        host, port = value.rsplit(":", 1)
        return host.strip(), _port_ok(port)
    return value.strip(), None


def _parse_wdtt_connect(s: str) -> Profile | None:
    """wdtt://connect?v=1&host=…&dtls=…&password=…&hashes=…&name=…"""
    parsed = urlparse(s)
    if parsed.netloc.lower() != "connect":
        return None
    q = parse_qs(parsed.query, keep_blank_values=True)

    def one(key: str) -> str:
        # Ищем и каноничное имя, и все синонимы из _WDTT_ALIASES.
        names = _WDTT_ALIASES.get(key, (key,))
        for name in names:
            vals = q.get(name)
            if vals:
                return vals[0].strip()
        return ""

    host, host_port = _host_and_port(one("host"))
    dtls = _port_ok(one("dtls")) or host_port
    password = one("password")
    hashes = ",".join(parse_hashes(one("hashes")))
    if not host or dtls is None or not password or not hashes:
        return None
    listen = _port_ok(one("local"))
    peer_host = host if host.startswith("[") or ":" not in host else f"[{host}]"
    p = Profile(
        name=one("name") or f"Ключ {host}",
        peer=f"{peer_host}:{dtls}",
        password=password,
        hashes=hashes,
    )
    if listen is not None:
        p.listen_port = listen
    # Что именно дала ссылка — чтобы не затереть это наследованием от base.
    p._from_link = {"peer", "password", "hashes", "name"}  # type: ignore[attr-defined]
    if listen is not None:
        p._from_link.add("listen_port")  # type: ignore[attr-defined]
    return p


def _parse_wdtt_colon(s: str) -> Profile | None:
    """wdtt://host:dtls:wg:tun:password:hash (старая позиционная форма)."""
    parts = s[len(_WDTT_PREFIX):].lstrip("/").split(":")
    if len(parts) != 6:
        return None
    host, dtls, _wg, _tun, password, h = (p.strip() for p in parts)
    if not host or not password:
        return None
    port = _port_ok(dtls)
    if port is None:
        return None
    h = strip_vk_hash(h)
    if len(h) < 8:
        return None
    p = Profile(
        name=f"Ключ {host}",
        peer=f"{host}:{port}",
        password=password,
        hashes=h,
    )
    p._from_link = {"peer", "password", "hashes", "name"}  # type: ignore[attr-defined]
    return p


def parse_wdtt_link(text: str) -> Profile | None:
    """Разбор любой ссылки wdtt:// (query-форма v=1 или позиционная)."""
    s = (text or "").strip()
    if not s.lower().startswith(_WDTT_PREFIX):
        return None
    rest = s[len(_WDTT_PREFIX):]
    if rest[:8].lower().startswith("connect"):
        return _parse_wdtt_connect(s)
    return _parse_wdtt_colon(s)


# ── «Вставь одну ссылку — остальное подставится само» ────────────────────────

# Ссылка на звонок: https://vk.com/call/join/<хеш> (и m./vk.ru/варианты)
_VK_CALL_RE = re.compile(
    r"^(?:https?://)?(?:www\.|m\.)?vk\.(?:com|ru)/call/join/"
    r"([A-Za-z0-9_\-]+)", re.I)
# «Голый» хеш звонка (base64url). Настоящие хеши VK — 43 символа;
# порог 16 отсекает обычные английские слова из сообщений бота
# («connection», «notification»), которые иначе становились профилями.
_BARE_HASH_RE = re.compile(r"^[A-Za-z0-9_\-]{16,}$")
# Параметры, которые новый «ключ» наследует от текущего профиля:
# сервер/пароль/настройки вводить заново не нужно.
_INHERIT_FIELDS = (
    "peer", "password", "workers", "listen_port", "mode", "socks_addr",
    "account_per_hash", "obfs", "go_dns", "turn_port", "turn_transport",
    "dns_tunnel", "auto_call",
)

LINK_HELP = (
    "Не удалось разобрать ссылку. Поддерживаются:\n"
    "  • ссылка на звонок VK — https://vk.com/call/join/<хеш>\n"
    "  • просто хеш звонка\n"
    "  • ключ из бота — wdtt://connect?v=1&host=…&dtls=…&password=…&hashes=…\n"
    "  • короткий ключ — wdtt://host:56000:56001:9000:пароль:хеш\n"
    "  • полный ключ — qwdtt://config?peer=…&pass=…&hashes=…\n"
    "Можно вставить целое сообщение бота — ссылка найдётся внутри текста.\n"
    "Несколько ссылок сразу — через пробел, перенос строки или `;`."
)


def extract_vk_hash(text: str) -> str:
    """Хеш звонка из ссылки VK или из «голого» хеша. Пусто = не разобрано.

    Понимает и несколько хешей через запятую/пробел — тогда вернёт их
    все через запятую (разбор по-прежнему делает `parse_hashes`).
    """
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
    # Несколько голых хешей: «hash1, hash2, hash3»
    chunks = [c for c in re.split(r"[,\s]+", s) if c]
    if len(chunks) > 1 and all(_BARE_HASH_RE.match(c) for c in chunks):
        return ",".join(chunks)
    return ""


# Ссылки в одном вставке отделены пробелом/переносом, `;` или `|` —
# но запятая внутри ссылки (список хешей `hashes=a,b,c`) ссылку не рвёт.
_LINK_SEP = re.compile(r"[\s;|]+|,(?=(?:q?wdtt|https?)://)", re.I)

# Ссылка «внутри» чужого текста: ключ из бота часто приходит с пояснениями
# («Ваш ключ: …», обратные кавычки, маркдаун). Ищем саму ссылку.
_LINK_IN_TEXT_RE = re.compile(
    r"(?:q?wdtt://[^\s'\"`«»<>()\[\]{}]+"
    r"|https?://(?:www\.|m\.)?vk\.(?:com|ru)/call/join/[A-Za-z0-9_\-]+)",
    re.I)

# Хвостовые знаки препинания, которые цепляются к ссылке в предложении.
_LINK_TRAIL = ".,;!?…\"'«»"


def extract_links(text: str) -> list[str]:
    """Найти ссылки профилей внутри произвольного текста.

    Понимает сообщение бота с пояснениями, список ключей в маркдауне и
    просто строку с ключом посередине. Голые хеши ищем только целыми
    токенами — иначе любое слово из букв похоже на хеш.
    """
    out: list[str] = []
    for m in _LINK_IN_TEXT_RE.finditer(text or ""):
        tok = m.group(0).rstrip(_LINK_TRAIL)
        if tok and tok not in out:
            out.append(tok)
    if out:
        return out
    # Схем нет — пробуем голые хеши целыми словами.
    for tok in re.split(r"[\s,;|]+", (text or "").strip()):
        tok = tok.strip(_LINK_TRAIL)
        if _BARE_HASH_RE.match(tok) and tok not in out:
            out.append(tok)
    return out


def _looks_like_link(tok: str) -> bool:
    """Похож ли токен на ссылку (а не на слово из сообщения бота)."""
    low = tok.lower()
    return ("://" in tok or low.startswith("qwdtt:")
            or bool(_VK_CALL_RE.match(tok)) or bool(_BARE_HASH_RE.match(tok)))


def split_links(text: str) -> list[str]:
    """Разбить вставленный текст на отдельные ссылки.

    Несколько ключей из бота обычно идут с новой строки, через пробел
    или через `;`. Запятые внутри токена (список хешей) не разрываем.
    """
    out: list[str] = []
    for tok in _LINK_SEP.split((text or "").strip()):
        # Обратные кавычки и кавычки из сообщений бота/маркдауна.
        tok = tok.strip().strip(",").strip("`\"'«»").rstrip(_LINK_TRAIL)
        tok = tok.strip("`\"'«»,").strip()
        if tok and tok not in out:
            out.append(tok)
    return out


def parse_links(text: str, base: Profile | None = None
                ) -> tuple[list[Profile], list[str]]:
    """Разобрать одну или несколько ссылок. Возвращает (профили, ошибки).

    Плохо разобранные ссылки не блокируют остальные: они просто попадают
    в список ошибок, а валидные профили возвращаются. Слова из чужого
    текста (сообщение бота с пояснениями) ошибками не считаются — если
    внутри получилось найти ссылки, разбираются они.
    """
    tokens = split_links(text)
    if not tokens:
        return [], ["Пустая ссылка."]
    # Токен-фраза («Ваш ключ:») может прятать ссылку внутри себя.
    expanded: list[str] = []
    for tok in tokens:
        if _looks_like_link(tok):
            expanded.append(tok)
            continue
        expanded.extend(extract_links(tok) or [tok])

    profiles: list[Profile] = []
    errors: list[str] = []
    skipped_words = 0
    seen_peers: set[tuple[str, str]] = set()
    for tok in expanded:
        p, err = parse_any_link(tok, base)
        if p is None:
            if not _looks_like_link(tok):
                skipped_words += 1     # слово из сообщения, а не ссылка
                continue
            errors.append(err.splitlines()[0] if err else "ссылка не разобрана")
            continue
        key = (p.peer, p.password)
        if key in seen_peers:
            continue            # одинаковый ключ дважды в одном вставке
        seen_peers.add(key)
        profiles.append(p)
    if not profiles and not errors and skipped_words:
        # Во вставке не было ни одной ссылки — подсказываем как надо.
        errors.append(LINK_HELP.splitlines()[0])
    return profiles, errors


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
        given = getattr(link, "_from_link", set())
        if not link.password and base is not None:
            link.password = base.password
        if not link.peer and base is not None:
            link.peer = base.peer
        # wdtt:// несёт сервер/пароль/хеши/имя/лок.порт: остальное (режим,
        # воркеры, DNS, TURN) берём у текущего ключа — «вставил и подключил».
        if base is not None:
            for f in _INHERIT_FIELDS:
                if f in given:
                    continue
                setattr(link, f, getattr(base, f))
        if link.hash_list():
            # В ключе есть готовый звонок — автозвонок не нужен и только
            # запутает: явные хеши имеют приоритет.
            link.auto_call = False
        return link, ""

    h = extract_vk_hash(s)
    if not h:
        return None, LINK_HELP
    if base is None:
        base = default_profile()

    p = derived_profile(base, f"VK {h[:8]}")
    p.hashes = h
    p.auto_call = False
    return p, ""
