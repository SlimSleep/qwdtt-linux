#!/usr/bin/env python3
"""Проверки страницы звонков VK и подсказки вместо неё.

Запуск: python3 tests/test_webview.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from qwdtt_gui.webview import (  # noqa: E402
    BROWSER_UA, CALLS_NOTICE_HTML, is_vk_calls_url,
)

fails: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        fails.append(name)
        print(f"FAIL {name} {extra}")


def main() -> int:
    calls = (
        "https://vk.ru/calls",
        "https://vk.com/calls?x=1",
        "https://m.vk.com/calls",
        "https://www.vk.ru/calls/123",
        "https://calls.vk.ru/",
        "https://calls.vk.ru/abc",
    )
    for url in calls:
        check(f"звонки VK: {url}", is_vk_calls_url(url))

    not_calls = (
        "https://vk.com/feed",
        "https://vk.com/call/join/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "https://vk.ru/callsomething",
        "https://notvk.com/calls",
        "http://example.org/calls",
        "javascript:alert(1)",
        "vk.ru/calls",
    )
    for url in not_calls:
        check(f"не звонки: {url}", not is_vk_calls_url(url))

    check("UA представляется Chrome", "Chrome/" in BROWSER_UA, BROWSER_UA)
    check("подсказка упоминает WebRTC", "WebRTC" in CALLS_NOTICE_HTML)
    check("подсказка ведёт к автозвонку",
          "Создавать звонок VK автоматически" in CALLS_NOTICE_HTML)

    print()
    if fails:
        print("ПРОВАЛЕНО:", len(fails), fails)
        return 1
    print("ВСЁ ОК")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
