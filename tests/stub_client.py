#!/usr/bin/env python3
"""Заглушка wdtt-client для проверки супервизора GUI (без сети и без VK)."""
import sys
import time

scenario = "default"
if "--scenario" in sys.argv:
    idx = sys.argv.index("--scenario")
    if idx + 1 < len(sys.argv):
        scenario = sys.argv[idx + 1]

print("[КЛИЕНТ] stub args:", " ".join(sys.argv[1:]), flush=True)

if scenario == "default":
    print("[СТАТИСТИКА] Активных: 3 | Трафик: 1.25 МБ | ↓1.00 МБ / ↑0.25 МБ", flush=True)
    print("VK_AUTH_REQUIRED|STUBHASH123", flush=True)

    # Ждём TURN_CREDS от GUI
    deadline = time.time() + 20
    line = ""
    while time.time() < deadline:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        print(f"[STDIN] {line[:80]}", flush=True)
        if line.startswith("TURN_CREDS|"):
            break

    print("CAPTCHA_SOLVE|auto|https://id.vk.ru/captcha|x", flush=True)
    deadline = time.time() + 20
    while time.time() < deadline:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        print(f"[STDIN] {line[:80]}", flush=True)
        if line.startswith("CAPTCHA_RESULT|"):
            break

if scenario == "config-first":
    print("Ошибка конфига: чтение ответа конфига: EOF", flush=True)
    print("transport reader: EOF", flush=True)
    print("WRAP_AUTH_TIMEOUT: DTLS timeout, пароль/WRAP не подтверждён", flush=True)
elif scenario == "auth-first":
    print("FATAL_AUTH: пароль привязан к другому устройству", flush=True)
    print("Ошибка Reader: EOF", flush=True)
    print("WRAP_AUTH_TIMEOUT: DTLS timeout, пароль/WRAP не подтверждён", flush=True)
else:
    print("WRAP_AUTH_TIMEOUT: DTLS timeout, пароль/WRAP не подтверждён", flush=True)
    print("[ВОРКЕР #1] Ошибка конфига: чтение ответа конфига: EOF", flush=True)
    print("[КОНФИГ] Сохранён в wg-turn.conf", flush=True)
    print("Ошибка конфига: чтение ответа конфига: EOF", flush=True)
    print("Ошибка конфига: чтение ответа конфига: EOF", flush=True)
    print("transport reader: EOF", flush=True)
    print("FATAL_AUTH: пароль привязан к другому устройству", flush=True)
    print("FATAL_AUTH: пароль привязан к другому устройству", flush=True)
    print("Ошибка Reader: EOF", flush=True)
    print("[СТАТИСТИКА] Активных: 5 | Трафик: 2.50 МБ | ↓2.00 МБ / ↑0.50 МБ", flush=True)

deadline = time.time() + 60
while time.time() < deadline:
    line = sys.stdin.readline()
    if not line:
        break
    if line.strip() == "STOP":
        print("[КЛИЕНТ] остановлен по STOP", flush=True)
        sys.exit(0)
print("[КЛИЕНТ] stub завершён", flush=True)
