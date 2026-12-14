#!/usr/bin/env python3
"""Проверка супервизора: статистика, VK_AUTH_REQUIRED → TURN_CREDS,
CAPTCHA_SOLVE → CAPTCHA_RESULT, wg-конфиг, STOP/exited."""
from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from gi.repository import GLib  # noqa: E402

from qwdtt_gui.client import ClientSupervisor  # noqa: E402
from qwdtt_gui.vkapi import VkJoiner  # noqa: E402

events: list[tuple[str, tuple]] = []
sup = ClientSupervisor()
for name in ("line", "stats", "vk-auth", "captcha", "config-saved",
             "no-reply", "config-failed", "auth-error", "exited"):
    sup.connect(name, lambda _c, *args, _n=name: events.append((_n, args)))

loop = GLib.MainLoop()


def has(kind: str) -> bool:
    return any(e[0] == kind for e in events)


def wait_for(pred, timeout: float = 15.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def worker() -> None:
    failures = []

    def check(cond: bool, msg: str) -> None:
        print(("OK   " if cond else "FAIL ") + msg)
        if not cond:
            failures.append(msg)

    check(wait_for(lambda: has("stats")), "получена статистика")
    check(wait_for(lambda: has("vk-auth")), "получен VK_AUTH_REQUIRED")
    if has("vk-auth"):
        h = [e for e in events if e[0] == "vk-auth"][0][1][0]
        check(h == "STUBHASH123", f"хеш дошёл целиком ({h})")
        line = VkJoiner.encode_line(h, {"u": "user", "p": "pass",
                                        "urls": ["turn:example:3478"]})
        check(sup.send(line), "TURN_CREDS записан в stdin")
    check(wait_for(lambda: any("TURN_CREDS|" in (e[1][0] if e[0] == "line" else "")
                               for e in events)), "заглушка получила TURN_CREDS")
    check(wait_for(lambda: has("captcha")), "получен CAPTCHA_SOLVE")
    if has("captcha"):
        mode, uri, token = [e for e in events if e[0] == "captcha"][0][1]
        check(mode == "auto" and uri.startswith("https://"), f"формат капчи: {mode} {uri[:30]}")
        check(sup.send("CAPTCHA_RESULT|token123"), "CAPTCHA_RESULT записан")
    check(wait_for(lambda: has("no-reply")),
          "получен no-reply (WRAP_AUTH_TIMEOUT)")
    if has("no-reply"):
        line = [e for e in events if e[0] == "no-reply"][0][1][0]
        check("WRAP_AUTH_TIMEOUT" in line,
              f"no-reply — это именно таймаут DTLS ({line})")
    check(wait_for(lambda: has("config-saved")), "получен config-saved")
    check(wait_for(lambda: has("config-failed")), "получен config-failed")
    if has("config-failed"):
        line = [e for e in events if e[0] == "config-failed"][0][1][0]
        check("чтение ответа конфига: EOF" in line,
              f"config-failed распознал EOF-конфиг ({line})")
    check(len([e for e in events if e[0] == "config-failed"]) == 1,
          "config-failed не дублируется")
    check(wait_for(lambda: has("auth-error")), "получен auth-error")
    check(len([e for e in events if e[0] == "auth-error"]) == 1,
          "auth-error не дублируется")
    check(wait_for(lambda: any("CAPTCHA_RESULT|" in (e[1][0] if e[0] == "line" else "")
                               for e in events)), "заглушка получила CAPTCHA_RESULT")
    check(wait_for(lambda: has("stats") and
                  [e for e in events if e[0] == "stats"][-1][1][0]["active"] == 5),
          "вторая статистика с другими числами")
    sup.stop()
    check(wait_for(lambda: has("exited")), "получен exited")
    if has("exited"):
        code = [e for e in events if e[0] == "exited"][0][1][0]
        check(code == 0, f"код возврата {code}")

    print("\n" + ("ВСЁ ОК" if not failures else f"ОШИБКИ: {failures}"))
    GLib.idle_add(loop.quit)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        argv = [sys.executable, str(HERE / "stub_client.py"),
                "-peer", "example:56000", "-n", "4"]
        if not sup.start(argv, Path(tmp)):
            print("FAIL запуск клиента")
            return 1
        threading.Thread(target=worker, daemon=True).start()
        GLib.timeout_add_seconds(40, loop.quit)
        loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
