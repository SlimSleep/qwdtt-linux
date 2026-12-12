#!/usr/bin/env python3
"""Битый vk-session.json не должен ронять GUI, а сохранение — светить куки.

Запуск: python3 tests/test_vkapi.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from qwdtt_gui.vkapi import VkAuthError, VkJoiner, VkSession  # noqa: E402

fails: list[str] = []

HASH = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        fails.append(name)
        print(f"FAIL {name} {extra}")


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "vk-session.json"
        cases = (
            ("битый JSON", "не json", False),
            ("не объект", "[]", False),
            ("cookies не объект", '{"cookies": []}', False),
            ("cookies пустые", '{"cookies": {}}', False),
            ("значение куки не строка", '{"cookies": {"vk.ru": 5}}', False),
            ("пустая кука", '{"cookies": {"vk.ru": ""}}', False),
        )
        for name, raw, expect in cases:
            path.write_text(raw, encoding="utf-8")
            check(name, (VkSession.load(path) is not None) == expect)

        good = {
            "cookies": {"vk.ru": "remixsid=abc; other=1"},
            "ua": "UA",
            "saved_at": "битое время",
        }
        path.write_text(json.dumps(good), encoding="utf-8")
        sess = VkSession.load(path)
        check("годные куки загружены", sess is not None and sess.logged_in)
        check("битое saved_at заменяется числом",
              sess is not None and isinstance(sess.saved_at, float))
        if sess is not None:
            sess.save(path)
            check("сохранённые куки только для владельца",
                  (path.stat().st_mode & 0o777) == 0o600,
                  oct(path.stat().st_mode & 0o777))

    # ── calls.start / calls.forceFinish без сети ──────────────────────────
    class StubJoiner(VkJoiner):
        def __init__(self, response: dict) -> None:
            super().__init__(None)
            self.response = response
            self.urls: list[str] = []
            self.data: list[dict] = []

        def web_token(self) -> str:
            return "stub-token"

        def _post_form(self, url, data, headers=None, timeout=12):
            self.urls.append(url)
            self.data.append(dict(data))
            return self.response

    stub = StubJoiner({"response": {
        "join_link": f"https://vk.ru/call/join/{HASH}",
        "call_id": "12345678-1234-1234-1234-1234567890ab",
    }})
    h, call_id, link = stub.start_call()
    check("calls.start: хеш разобран", h == HASH, h)
    check("calls.start: call_id", call_id.startswith("12345678"), call_id)
    check("calls.start: ссылка", link.endswith(HASH), link)
    check("calls.start: токен передан",
          stub.data[0].get("access_token") == "stub-token")
    stub.finish_call(call_id)
    check("calls.forceFinish: запрос ушёл",
          any("calls.forceFinish" in u for u in stub.urls), str(stub.urls))
    check("calls.forceFinish: call_id передан",
          any(d.get("call_id") == call_id for d in stub.data))

    broken = StubJoiner({"response": {"call_id": "x"}})
    try:
        broken.start_call()
        err = None
    except VkAuthError as exc:
        err = exc
    check("calls.start без join_link -> VkAuthError", err is not None)

    print()
    if fails:
        print("ПРОВАЛЕНО:", len(fails), fails)
        return 1
    print("ВСЁ ОК")
    return 0


if __name__ == "__main__":
    sys.exit(main())
