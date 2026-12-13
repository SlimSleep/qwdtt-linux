#!/usr/bin/env python3
"""Проверки очистки журнала от секретов.

Запуск: python3 tests/test_logs.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from qwdtt_gui.main import _scrub_log_file, _scrub_text  # noqa: E402

fails: list[str] = []
DEVICE = "979966bbc6a8480493a9fb7d99ca2dbb"
HASH = "AbCdEfGhIjKlMnOpQrStUvWxYz012345"


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        fails.append(name)
        print(f"FAIL {name} {extra}")


def hidden(text: str, secret: str) -> bool:
    return secret not in text


def main() -> int:
    samples = {
        "пароль": f"-password secret123 -vk {HASH}",
        "device-id в аргументах": f"-device-id {DEVICE}",
        "Device ID в выводе клиента": f"[КЛИЕНТ] Device ID: {DEVICE}",
        "device_id в JSON": f'{{"device_id":"{DEVICE}"}}',
        "deviceId в JSON": f'{{"deviceId": "{DEVICE}"}}',
        "VK_AUTH_REQUIRED": f"VK_AUTH_REQUIRED|{HASH}",
        "TURN_CREDS с base64": f"TURN_CREDS|{HASH}|eyJ1IjoieCIsInAiOiJzZWNyZXQifQ==",
        "PrivateKey": "PrivateKey = AAAABBBBCCCCDDDD",
    }
    for name, text in samples.items():
        clean = _scrub_text(text)
        secret = DEVICE if "device" in name.lower() else (
            HASH if "VK_" in name or "TURN_" in name else
            "secret123" if name == "пароль" else
            "AAAABBBBCCCCDDDD")
        check(name, hidden(clean, secret), clean)

    plain = "Подключение установлено, трафик 12.34 МБ"
    check("обычная строка не меняется", _scrub_text(plain) == plain,
          _scrub_text(plain))

    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "gui.log"
        log.write_text(
            f"старая строка: -password secret\n"
            f"[КЛИЕНТ] Device ID: {DEVICE}\n"
            f"PrivateKey = AAAABBBBCCCCDDDD\n"
            f"VK_AUTH_REQUIRED|{HASH}\n"
            f"полезная строка\n",
            encoding="utf-8",
        )
        _scrub_log_file(log)
        text = log.read_text(encoding="utf-8")
        check("старый лог: пароль", "secret" not in text)
        check("старый лог: device-id", DEVICE not in text)
        check("старый лог: приватный ключ", "AAAABBBBCCCCDDDD" not in text)
        check("старый лог: хеш звонка", HASH not in text)
        check("старый лог: полезная строка на месте", "полезная строка" in text)
        check("старый лог: права 0600", (log.stat().st_mode & 0o777) == 0o600,
              oct(log.stat().st_mode & 0o777))

    print()
    if fails:
        print("ПРОВАЛЕНО:", len(fails), fails)
        return 1
    print("ВСЁ ОК")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
