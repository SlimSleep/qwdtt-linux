"""Получение TURN-creds аккаунта VK — порт VkApiJoin.kt + VkCallLiveness.kt.

Цепочка (проверена в приложении 02.12.2026):
  1. POST login.<domain>/?act=web_token  с куками сессии  → access_token аккаунта;
  2. POST api.vk.ru/method/messages.getCallToken          → токен звонка + api_base_url OK;
  3. POST <ok>/fb.do auth.anonymLogin                     → session_key;
  4. POST <ok>/fb.do vchat.joinConversationByLink         → turn_server (u/p/urls).
Готовые креды уходят клиенту строкой TURN_CREDS|<hash>|<base64(json)>.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from typing import Callable

import requests

VK_APP_ID = "6287487"
OK_APP_KEY = "CGMMEJLGDIHBABABA"
API_VERSION = "5.275"
DEFAULT_OK_BASE = "https://calls.okcdn.ru/"
VK_ORIGIN = "https://vk.ru"
VK_REFERER = "https://vk.ru/"

# Сколько держим creds в памяти: клиент живёт с ними 9 минут, просит свежие сам.
CREDS_TTL = 5 * 60
ACCESS_TOKEN_TTL = 30 * 60

_LONG_TOKEN = re.compile(r"[A-Za-z0-9_$-]{32,}")


class VkAuthError(Exception):
    """Ошибка авторизации/входа в звонок (сообщение уже вычищено от токенов)."""


def scrub(text: object) -> str:
    """OK любит возвращать присланный session_data в тексте ошибки — токены вырезаем."""
    return _LONG_TOKEN.sub("<…>", str(text))[:200]


class VkSession:
    """Куки сессии VK по доменам (vk.ru / vk.com) + User-Agent веб-WebView."""

    def __init__(self, cookies: dict[str, str], ua: str = "") -> None:
        self.cookies = {d: c for d, c in (cookies or {}).items() if c}
        self.ua = ua or (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
        )
        self.saved_at = time.time()

    @property
    def is_empty(self) -> bool:
        return not self.cookies

    # Куки, которые появляются только после входа в аккаунт.
    _LOGIN_COOKIES = ("remixsid", "remixsid64", "auth_token", "access_token")

    @property
    def logged_in(self) -> bool:
        """True, если среди кук есть признаки входа (remixsid и т.п.)."""
        for header in self.cookies.values():
            names = {part.split("=", 1)[0].strip().lower()
                     for part in header.split(";") if "=" in part}
            if names & set(self._LOGIN_COOKIES):
                return True
        return False

    def to_dict(self) -> dict:
        return {"cookies": self.cookies, "ua": self.ua, "saved_at": self.saved_at}

    @classmethod
    def from_dict(cls, data: dict) -> "VkSession | None":
        if not isinstance(data, dict):
            return None
        cookies = data.get("cookies")
        if not isinstance(cookies, dict) or not cookies:
            return None
        clean = {domain: raw for domain, raw in cookies.items()
                 if isinstance(domain, str) and isinstance(raw, str) and raw}
        if not clean:
            return None
        ua = data.get("ua", "")
        sess = cls(clean, ua if isinstance(ua, str) else "")
        try:
            sess.saved_at = float(data.get("saved_at") or time.time())
        except (TypeError, ValueError):
            sess.saved_at = time.time()
        return sess

    @classmethod
    def load(cls, path) -> "VkSession | None":
        try:
            return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None

    def save(self, path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Сначала временный файл со своими правами, потом подмена: запись
        # напрямую успела бы создать файл с umask (0644) и только потом
        # сузить права — окно, в которое куки VK видны другим пользователям.
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False),
                       encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(path)


class VkJoiner:
    """Ходит в VK/OK за TURN-creds; кэширует access_token и свежие креды."""

    def __init__(self, session: VkSession | None = None) -> None:
        self.session = session
        # fetch_all ходит в VK из нескольких потоков, а requests.Session
        # не рассчитан на параллельное использование: у каждого потока
        # свой экземпляр.
        self._http_local = threading.local()
        self._lock = threading.Lock()
        self._token_lock = threading.Lock()
        self._access_token: str = ""
        self._access_token_at: float = 0.0
        self._creds: dict[str, tuple[float, dict]] = {}   # hash -> (время, payload)
        self.last_fetch_ms: dict[str, int] = {}

    @property
    def _http(self) -> requests.Session:
        http = getattr(self._http_local, "session", None)
        if http is None:
            http = requests.Session()
            http.trust_env = False   # без прокси из окружения — детерминированно
            self._http_local.session = http
        return http

    # ── HTTP ────────────────────────────────────────────────────────────────

    def _headers(self, ua: str | None = None) -> dict:
        return {
            "User-Agent": ua or (self.session.ua if self.session else ""),
            "Origin": VK_ORIGIN,
            "Referer": VK_REFERER,
        }

    def _post_form(self, url: str, data: dict, headers: dict | None = None,
                   timeout: int = 12) -> dict:
        try:
            resp = self._http.post(url, data=data, headers=headers or self._headers(),
                                   timeout=timeout)
        except requests.RequestException as exc:
            raise VkAuthError(f"сеть: {exc.__class__.__name__}") from exc
        text = resp.text or ""
        try:
            return json.loads(text)
        except ValueError:
            raise VkAuthError(f"не JSON от VK ({len(text)} симв.)") from None

    @staticmethod
    def _api_error(payload: dict, where: str) -> None:
        err = payload.get("error")
        if isinstance(err, dict):
            code = err.get("error_code", "?")
            msg = err.get("error_msg", "")
            raise VkAuthError(f"{where}: {code} {scrub(msg)}")
        if "error_code" in payload:
            raise VkAuthError(
                f"{where}: {payload.get('error_code')} {scrub(payload.get('error_msg', ''))}"
            )

    # ── 1. Токен веб-версии VK ──────────────────────────────────────────────

    def has_session(self) -> bool:
        return self.session is not None and not self.session.is_empty

    def web_token(self) -> str:
        if not self.has_session:
            raise VkAuthError("нет сессии VK — войдите в аккаунт во вкладке VK")
        now = time.time()
        if self._access_token and now - self._access_token_at < ACCESS_TOKEN_TTL:
            return self._access_token
        # Параллельные fetch_all не должны получать токен четыре раза.
        with self._token_lock:
            now = time.time()
            if (self._access_token
                    and now - self._access_token_at < ACCESS_TOKEN_TTL):
                return self._access_token
            errors = []
            for domain in ("vk.ru", "vk.com"):
                cookie = self.session.cookies.get(domain)
                if not cookie:
                    continue
                headers = self._headers()
                headers["Cookie"] = cookie
                headers["Origin"] = f"https://{domain}"
                headers["Referer"] = f"https://{domain}/"
                try:
                    payload = self._post_form(
                        f"https://login.{domain}/?act=web_token",
                        {"version": "1", "app_id": VK_APP_ID, "access_token": ""},
                        headers,
                    )
                except VkAuthError as exc:
                    errors.append(str(exc))
                    continue
                token = ((payload.get("data") or {}).get("access_token") or "").strip()
                if token:
                    self._access_token = token
                    self._access_token_at = time.time()
                    return token
                errors.append(f"{domain}: {scrub(payload.get('error_info') or payload.get('type'))}")
            raise VkAuthError("не удалось получить токен VK — войдите заново во вкладке VK"
                              + (f" ({'; '.join(errors)})" if errors else ""))

    # ── 2. Токен звонка ─────────────────────────────────────────────────────

    def call_token(self) -> tuple[str, str]:
        token = self.web_token()
        payload = self._post_form(
            f"https://api.vk.ru/method/messages.getCallToken?v={API_VERSION}",
            {"access_token": token},
        )
        self._api_error(payload, "getCallToken")
        resp = payload.get("response") or {}
        call_token = (resp.get("token") or "").strip()
        if not call_token:
            raise VkAuthError("getCallToken: нет token")
        return call_token, resp.get("api_base_url") or ""

    @staticmethod
    def ok_endpoint(api_base_url: str) -> str:
        """Хост OK из ответа VK — только известные домены звонков."""
        from urllib.parse import urlparse

        host = (urlparse(api_base_url).hostname or "") if api_base_url else ""
        trusted = host.endswith(".okcdn.ru") or host.endswith(".ok.ru") or host == "ok.ru"
        base = api_base_url if (api_base_url or "").startswith("https://") and trusted else DEFAULT_OK_BASE
        return base.rstrip("/") + "/fb.do"

    # ── Создание/завершение звонка аккаунта ─────────────────────────────────

    def start_call(self) -> tuple[str, str, str]:
        """Создать новый звонок VK от имени аккаунта.

        Возвращает (hash, call_id, join_link). Токен `web_token` уже имеет
        права приложения VK Calls, поэтому отдельный OAuth не нужен.
        """
        token = self.web_token()
        payload = self._post_form(
            f"https://api.vk.ru/method/calls.start?v={API_VERSION}",
            {"access_token": token},
        )
        self._api_error(payload, "calls.start")
        resp = payload.get("response") or {}
        link = str(resp.get("join_link") or "").strip()
        call_id = str(resp.get("call_id") or "").strip()
        if not link or not call_id:
            raise VkAuthError("calls.start: VK не вернул join_link/call_id")
        # Импорт внутри метода: profiles не должен зависеть от vkapi.
        from .profiles import extract_vk_hash

        h = extract_vk_hash(link)
        if not h:
            raise VkAuthError("calls.start: не удалось разобрать join_link")
        return h, call_id, link

    def finish_call(self, call_id: str) -> None:
        """Завершить звонок, созданный нами (чужие ссылки не трогаем)."""
        call_id = (call_id or "").strip()
        if not call_id:
            return
        token = self.web_token()
        payload = self._post_form(
            f"https://api.vk.ru/method/calls.forceFinish?v={API_VERSION}",
            {"access_token": token, "call_id": call_id},
        )
        self._api_error(payload, "calls.forceFinish")

    # ── 3–4. Вход в звонок OK ───────────────────────────────────────────────

    def join(self, h: str, device_id: str) -> dict:
        started = time.time()
        call_token, api_base = self.call_token()
        endpoint = self.ok_endpoint(api_base)

        session_data = json.dumps({
            "version": 3,
            "device_id": device_id,
            "client_version": 1.1,
            "client_type": "SDK_JS",
            "auth_token": call_token,
        }, separators=(",", ":"))

        login = self._post_form(endpoint, {
            "session_data": session_data,
            "method": "auth.anonymLogin",
            "format": "JSON",
            "application_key": OK_APP_KEY,
        })
        self._api_error(login, "anonymLogin")
        session_key = (login.get("session_key") or "").strip()
        if not session_key:
            raise VkAuthError("anonymLogin: нет session_key")

        joined = self._post_form(endpoint, {
            "joinLink": h,
            "isVideo": "false",
            "protocolVersion": "5",
            "capabilities": "2F7F",
            "method": "vchat.joinConversationByLink",
            "format": "JSON",
            "application_key": OK_APP_KEY,
            "session_key": session_key,
        })
        self._api_error(joined, "join")
        creds = self.parse_turn(joined.get("turn_server"))
        if creds is None:
            raise VkAuthError("join: VK не вернул turn_server (звонок завершён?)")
        self.last_fetch_ms[h] = int((time.time() - started) * 1000)
        return creds

    @staticmethod
    def parse_turn(ts: object) -> dict | None:
        if not isinstance(ts, dict):
            return None
        user = (ts.get("username") or "").strip()
        password = (ts.get("credential") or ts.get("password") or "").strip()
        urls: list[str] = []
        for u in ts.get("urls") or []:
            if isinstance(u, str) and u.strip():
                urls.append(u.strip())
        single = ts.get("url")
        if isinstance(single, str) and single.strip():
            urls.append(single.strip())
        if not user or not password or not urls:
            return None
        return {"u": user, "p": password, "urls": urls}

    # ── Публичный вход с кэшем ──────────────────────────────────────────────

    def fetch(self, h: str, device_id: str) -> dict:
        with self._lock:
            hit = self._creds.get(h)
            if hit and time.time() - hit[0] < CREDS_TTL:
                return hit[1]
        creds = self.join(h, device_id)
        with self._lock:
            self._creds[h] = (time.time(), creds)
        return creds

    def invalidate(self, h: str) -> None:
        with self._lock:
            self._creds.pop(h, None)

    def reset_auth(self) -> None:
        """Сбросить токен и креды: сессия VK сменилась (другой аккаунт)."""
        with self._token_lock:
            self._access_token = ""
            self._access_token_at = 0.0
        with self._lock:
            self._creds.clear()
        self.last_fetch_ms.clear()

    def status_lines(self) -> list[str]:
        """«4IGx… 18:32:10 (+240 с)» для каждого хеша с живыми creds."""
        now = time.time()
        with self._lock:
            items = dict(self._creds)
        out = []
        for h, (at, _payload) in sorted(items.items()):
            until = at + CREDS_TTL
            if until <= now:
                continue
            out.append(f"{h[:8]}… до {time.strftime('%H:%M:%S', time.localtime(until))}")
        return out

    def cached(self, h: str) -> dict | None:
        with self._lock:
            hit = self._creds.get(h)
        if not hit or time.time() - hit[0] >= CREDS_TTL:
            return None
        return hit[1]

    # ── Форматы для клиента ─────────────────────────────────────────────────

    @staticmethod
    def encode_line(h: str, creds: dict) -> str:
        """Строка для stdin клиента: TURN_CREDS|<hash>|<base64(json)>."""
        blob = json.dumps({"u": creds["u"], "p": creds["p"], "urls": creds["urls"]},
                          separators=(",", ":")).encode("utf-8")
        return f"TURN_CREDS|{h}|{base64.b64encode(blob).decode('ascii')}"

    @staticmethod
    def creds_file_payload(by_hash: dict[str, dict]) -> str:
        """JSON для -vk-creds-file (тот же формат, что пишет writeCredsFile)."""
        hashes = {
            h: {"u": c["u"], "p": c["p"], "urls": c["urls"]}
            for h, c in by_hash.items()
        }
        return json.dumps({"hashes": hashes}, ensure_ascii=False, indent=2)


def fetch_all(joiner: VkJoiner, hashes: list[str], device_for: Callable[[str], str],
              progress: Callable[[str], None] | None = None) -> dict[str, dict]:
    """Параллельно берёт creds для всех хешей; падает, если не вышло ни одной."""
    import concurrent.futures as cf

    results: dict[str, dict] = {}
    errors: dict[str, str] = {}

    def one(h: str) -> tuple[str, dict | str]:
        try:
            return h, joiner.fetch(h, device_for(h))
        except VkAuthError as exc:
            return h, str(exc)

    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        for h, res in pool.map(one, hashes):
            if isinstance(res, dict):
                results[h] = res
            else:
                errors[h] = res
            if progress:
                progress(h)

    if not results:
        first = next(iter(errors.values()), "неизвестная ошибка")
        raise VkAuthError(first)
    return results
