"""Проверка скорости VPN-соединения.

Замер идёт через уже поднятый туннель (GUI подставляет SOCKS-порт в
`SOCKS`), поэтому цифры — это именно та скорость, которую видит пользователь.

Источник: speed.cloudflare.com — отдаёт и приём (`/__down`, `/__up`),
не требует ключей и не режет по гео. Объёмы ограничены (20 МиБ скачивания,
4 МиБ отдачи), чтобы проверка длилась секунды, а не минуты, и не
раскачивала тариф.
"""
from __future__ import annotations

import time
from typing import Any

import requests

DOWN_URL = "https://speed.cloudflare.com/__down?bytes={bytes}"
UP_URL = "https://speed.cloudflare.com/__up"
# Эталонный канал: если вдруг замер прошёл мимо туннеля — цифры всё равно
# будут осмысленные, просто не «через VPN».
HEAD_URL = "https://speed.cloudflare.com/__down?bytes=0"

_DOWN_BYTES = 20_000_000    # 20 МиБ — при 6 МБ/с ≈ 3 с
_UP_BYTES = 4_000_000       # 4 МиБ
_CHUNK = 256 * 1024
_MAX_SECONDS = 40            # жёсткий потолок на один замер
_TIMEOUT = (10, 25)          # (connect, read)


def _fmt(bps: float) -> str:
    for unit, div in (("Гбит/с", 125_000_000), ("Мбит/с", 125_000),
                      ("Кбит/с", 125)):
        if bps >= div:
            return f"{bps / div:.1f} {unit}"
    return f"{bps * 8:.0f} бит/с"


def fmt_speed(bps: float) -> str:
    """Публичное оформление скорости: «12.3 Мбит/с»."""
    return _fmt(bps)


def ping_ms(session: requests.Session | None = None) -> float | None:
    """Задержка до сервера (TTFB). None — если недоступно."""
    s = session or requests
    try:
        t0 = time.perf_counter()
        r = s.get(HEAD_URL.format(bytes=0), timeout=_TIMEOUT)
        r.close()
        # До первых байт, а не до конца тела.
        return (time.perf_counter() - t0) * 1000
    except Exception:  # noqa: BLE001 — сеть падает по многим причинам
        return None


def download(session: requests.Session | None = None,
             limit: int = _DOWN_BYTES) -> tuple[float, float]:
    """(скорость Б/с, затраченное время с)."""
    s = session or requests
    t0 = time.perf_counter()
    got = 0
    r = s.get(DOWN_URL.format(bytes=limit), stream=True, timeout=_TIMEOUT)
    try:
        deadline = t0 + _MAX_SECONDS
        for chunk in r.iter_content(_CHUNK):
            got += len(chunk)
            if got >= limit or time.perf_counter() >= deadline:
                break
    finally:
        r.close()
    dt = max(time.perf_counter() - t0, 0.001)
    return got / dt, dt


def upload(session: requests.Session | None = None,
           size: int = _UP_BYTES) -> tuple[float, float]:
    """(скорость Б/с, затраченное время с)."""
    s = session or requests
    payload = b"\x5a" * size
    t0 = time.perf_counter()
    r = s.post(UP_URL, data=payload,
               headers={"Content-Type": "application/octet-stream"},
               timeout=_TIMEOUT)
    r.close()
    dt = max(time.perf_counter() - t0, 0.001)
    return size / dt, dt


def run(proxy: str | None = None) -> dict[str, Any]:
    """Полный замер: пинг → скачивание → отдача. Никогда не бросает.

    `proxy` — SOCKS5-адрес вида `127.0.0.1:1080`: замер тогда пойдёт
    именно через туннель (в системном VPN режиме не нужен — трафик и так
    идёт по маршрутам wg).

    Возвращает словарь с ключами: ping_ms, down_bps, up_bps, down_s, up_s,
    down_text, up_text, error («» если всё хорошо).
    """
    out: dict[str, Any] = {
        "ping_ms": None, "down_bps": 0.0, "up_bps": 0.0,
        "down_s": 0.0, "up_s": 0.0, "error": "",
    }
    session = requests.Session()
    session.trust_env = False      # прокси окружения мешали бы замеру
    if proxy:
        # socks5h — DNS тоже разрешается через прокси, как это делает браузер.
        url = f"socks5h://{proxy}"
        session.proxies = {"http": url, "https": url}
        try:
            import socks    # type: ignore[import-not-found]  # PySocks
            _ = socks
        except ImportError:
            # requests без PySocks не умеет socks:// — скажем прямо.
            out["error"] = ("нет модуля PySocks: замер через SOCKS невозможен, "
                            "включите системный VPN или поставьте PySocks "
                            "(python3-socks / python-pysocks)")
            session.close()
            out["down_text"] = out["up_text"] = "—"
            return out
    try:
        out["ping_ms"] = ping_ms(session)
        try:
            out["down_bps"], out["down_s"] = download(session)
        except Exception as e:  # noqa: BLE001
            out["error"] = f"скачивание: {e}"
        try:
            out["up_bps"], out["up_s"] = upload(session)
        except Exception as e:  # noqa: BLE001
            err = f"отдача: {e}"
            out["error"] = f"{out['error']}; {err}" if out["error"] else err
    finally:
        session.close()
    out["down_text"] = fmt_speed(out["down_bps"]) if out["down_bps"] else "—"
    out["up_text"] = fmt_speed(out["up_bps"]) if out["up_bps"] else "—"
    return out
