#!/usr/bin/env python3
"""Проверка супервизора: статистика, VK_AUTH_REQUIRED → TURN_CREDS,
CAPTCHA_SOLVE → CAPTCHA_RESULT, wg-конфиг, STOP/exited."""
from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from gi.repository import GLib  # noqa: E402

from qwdtt_gui.client import ClientSupervisor  # noqa: E402
from qwdtt_gui.main import MainWindow  # noqa: E402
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

    class DummyWindow:
        def __init__(self, **flags):
            self._stopping = False
            self._shutting_down = False
            self._wg_we_up = False
            self._no_reply_logged = False
            self._config_failed_logged = False
            self._auth_error_logged = False
            self._profile = SimpleNamespace(mode="vpn")
            self.client = SimpleNamespace(is_running=True)
            self.states: list[str] = []
            self.logs: list[str] = []
            for key, value in flags.items():
                setattr(self, key, value)

        def _set_state(self, text: str) -> None:
            self.states.append(text)

        def _append_log(self, text: str) -> None:
            self.logs.append(text)

    for flag in ("_config_failed_logged", "_auth_error_logged"):
        win = DummyWindow(**{flag: True})
        MainWindow._on_no_reply(win, None, "transport reader: EOF")
        check(not win.states and not win.logs,
              f"GUI: no-reply подавлен после {flag[1:]}")

    win = DummyWindow()
    MainWindow._on_no_reply(win, None,
                            "WRAP_AUTH_TIMEOUT: DTLS timeout")
    text = " ".join(win.logs)
    check(len(win.states) == 1 and len(win.logs) == 1,
          "GUI: обычный no-reply показывается")
    check("ключа qWDTT" not in text and "адрес, порт и пароль" in text,
          "GUI: в no-reply нет устаревшей фразы про ключ")

    # ── авто-транспорт: UDP, при DTLS-таймауте один повтор TCP ──────────
    from qwdtt_gui.profiles import Profile
    p_tp = Profile(name="tp", peer="h:1", password="pw")
    argv_auto = MainWindow._build_argv(p_tp, ["H"], Path("/tmp/creds"), "")
    check("-turn-transport" not in argv_auto,
          "авто: клиенту не передаётся -turn-transport (UDP)")
    argv_tcp = MainWindow._build_argv(p_tp, ["H"], Path("/tmp/creds"), "tcp")
    check("-turn-transport" in argv_tcp and
          argv_tcp[argv_tcp.index("-turn-transport") + 1] == "tcp",
          "авто-повтор передаёт -turn-transport tcp")

    class FakeButton:
        def __init__(self) -> None:
            self.sensitive = True

        def set_sensitive(self, value: bool) -> None:
            self.sensitive = value

    class FakeClient:
        def __init__(self) -> None:
            self.stopped = 0
            self.is_running = True

        def stop(self, timeout: float = 6.0) -> None:
            self.stopped += 1

    class RetryWin:
        def __init__(self, transport: str = "", **flags) -> None:
            self._profile = SimpleNamespace(mode="vpn",
                                            turn_transport=transport)
            self._transport_retried = False
            self._transport_retrying = False
            self._transport_override = ""
            self._config_received = False
            self._wg_up_started = False
            self._wg_we_up = False
            self._stopping = False
            self._shutting_down = False
            self._connecting = False
            self._connect_gen = 7
            self._no_reply_logged = False
            self._config_failed_logged = False
            self._auth_error_logged = False
            self.btn_connect = FakeButton()
            self.client = FakeClient()
            self.logs: list[str] = []
            self.states: list[str] = []
            self.connects: list[bool] = []
            self.restart_seen = threading.Event()
            for key, value in flags.items():
                setattr(self, key, value)

        def _append_log(self, text: str) -> None:
            self.logs.append(text)

        def _set_state(self, text: str) -> None:
            self.states.append(text)

        def _connect(self, auto_retry: bool = False) -> None:
            self.connects.append(auto_retry)
            if auto_retry:
                self._connecting = True
            self.restart_seen.set()

    RetryWin._maybe_retry_transport = MainWindow._maybe_retry_transport
    RetryWin._finish_transport_retry = MainWindow._finish_transport_retry

    rw = RetryWin("")
    check(rw._maybe_retry_transport(), "авто: DTLS-таймаут запускает повтор")
    check(rw.restart_seen.wait(3.0),
          "авто: повтор доходит до _connect(auto_retry=True)")
    check(rw.connects == [True], "авто: _connect вызван с auto_retry=True")
    check(rw._transport_override == "tcp" and rw.client.stopped == 1
          and not rw._stopping, "авто: старый клиент остановлен, транспорт tcp")
    check(any("TCP" in line for line in rw.logs),
          "авто: журнал объясняет переключение на TCP")
    check(not rw.btn_connect.sensitive,
          "авто: кнопка остаётся выключенной до запуска клиента")

    for transport, name in (("udp", "явный udp"), ("tcp", "явный tcp")):
        rw_x = RetryWin(transport)
        check(not rw_x._maybe_retry_transport()
              and rw_x.client.stopped == 0
              and not rw_x._transport_retried,
              f"{name}: авто-повтор не запускается")

    rw_cfg = RetryWin("", _config_received=True)
    check(not rw_cfg._maybe_retry_transport(),
          "авто: после полученного конфига повтора нет")
    rw_done = RetryWin("", _transport_retried=True)
    check(not rw_done._maybe_retry_transport(),
          "авто: повтор не запускается дважды")

    rw_nr = RetryWin("")
    MainWindow._on_no_reply(rw_nr, None,
                            "WRAP_AUTH_TIMEOUT: DTLS timeout")
    check(rw_nr.restart_seen.wait(3.0),
          "авто: no-reply запускает перезапуск с TCP")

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
    check(len([e for e in events if e[0] == "no-reply"]) == 1,
          "no-reply после config-failed/auth-error не дублируется")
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

    # config-failed/auth-error раньше общих EOF-строк: no-reply не должен
    # появиться вообще, иначе GUI затрёт точный статус общей ошибкой.
    for scenario, specific in (("config-first", "config-failed"),
                               ("auth-first", "auth-error")):
        events.clear()
        argv = [sys.executable, str(HERE / "stub_client.py"),
                "-peer", "example:56000", "--scenario", scenario]
        check(sup.start(argv, Path(tempfile.gettempdir())),
              f"{scenario}: запуск клиента")
        check(wait_for(lambda: has(specific)),
              f"{scenario}: получен {specific}")
        check(wait_for(lambda: any(
            e[0] == "line" and "EOF" in e[1][0] for e in events)),
            f"{scenario}: обработана строка EOF")
        time.sleep(0.4)
        check(not has("no-reply"),
              f"{scenario}: no-reply подавлен после {specific}")
        check(len([e for e in events if e[0] == specific]) == 1,
              f"{scenario}: {specific} не дублируется")
        sup.stop()
        check(wait_for(lambda: has("exited")), f"{scenario}: получен exited")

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
