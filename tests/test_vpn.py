#!/usr/bin/env python3
"""Проверки подготовки wg-turn.conf: чужие хуки не должны дойти до root.

wg-quick исполняет PreUp/PostUp/PreDown/PostDown от имени root, а конфиг
пишет wdtt-client (не мы) — значит, всё, что мы не писали сами, должно
выкидываться перед вызовом wg-quick.

Запуск: python3 tests/test_vpn.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import qwdtt_gui.vpn as vpn  # noqa: E402
from qwdtt_gui.vpn import (  # noqa: E402
    EXTRA_BYPASS_IPS, _hook_down, _hook_up, _is_ipv4, bypass_file,
    check_full_tunnel, clear_bypass_routes, prepare_wg_conf, read_bypass,
    sanitize_hooks,
)

fails: list[str] = []


def check(ok: bool, name: str) -> None:
    print(("OK   " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


HOSTILE = """[Interface]
PrivateKey = AAAABBBBCCCCDDDD
Address = 10.8.0.2/32
DNS = 1.1.1.1
Table = 12345
SaveConfig = true
PreUp = evil-preup
PostUp = evil-postup
PostDown = evil-postdown
FwMark = 51820

[Peer]
PublicKey = zzzzzzzz
Endpoint = de.example.com:56000
AllowedIPs = 0.0.0.0/0
"""


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        conf = Path(td) / "wg-turn.conf"
        conf.write_text(HOSTILE, encoding="utf-8")

        # ── перед подъёмом ────────────────────────────────────────────────
        prepare_wg_conf(conf, ["1.2.3.4", "5.6.7.8"])
        text = conf.read_text(encoding="utf-8")

        check("evil-" not in text, "чужие PreUp/PostUp/PostDown выкинуты")
        check("Table =" not in text, "чужой Table выкинут")
        check("SaveConfig" not in text, "чужой SaveConfig выкинут")
        check("FwMark" not in text, "чужой FwMark выкинут")
        check("DNS =" not in text, "DNS убран (openresolv vs NetworkManager)")
        check("PrivateKey = AAAABBBBCCCCDDDD" in text, "приватный ключ сохранён")
        check("Endpoint = de.example.com:56000" in text, "Endpoint сохранён")
        check(f"PostUp = {_hook_up(['1.2.3.4', '5.6.7.8'])}" in text,
              "наш PostUp записан")
        check(f"PostDown = {_hook_down(['1.2.3.4', '5.6.7.8'])}" in text,
              "наш PostDown записан")
        check((conf.stat().st_mode & 0o777) == 0o600, "права конфига 0600")
        check(read_bypass(conf) == ["1.2.3.4", "5.6.7.8"], "bypass сохранён")
        check(bypass_file(conf).exists(), "файл bypass появился")

        # повторная правка не должна дублировать хуки
        prepare_wg_conf(conf, ["1.2.3.4", "5.6.7.8"])
        text2 = conf.read_text(encoding="utf-8")
        check(text2.count("PostUp =") == 1, "хуки не задублированы")
        check(text2.count("PostDown =") == 1, "PostDown не задублирован")

        # ── перед снятием: клиент мог переписать конфиг ───────────────────
        conf.write_text(
            text2.replace("Address = 10.8.0.2/32",
                          "Address = 10.8.0.2/32\nPreUp = evil-again"),
            encoding="utf-8")
        sanitize_hooks(conf)
        t3 = conf.read_text(encoding="utf-8")
        check("evil-again" not in t3, "чужой PreUp выкинут перед down")
        check(f"PostUp = {_hook_up(['1.2.3.4', '5.6.7.8'])}" in t3,
              "наш PostUp пережил санацию")
        check("PrivateKey = AAAABBBBCCCCDDDD" in t3, "данные не тронуты санацией")

        conf.write_text(
            t3.replace("Address = 10.8.0.2/32",
                       "Address = 10.8.0.2/32\nPostUp = evil-again2"),
            encoding="utf-8")
        sanitize_hooks(conf)
        t4 = conf.read_text(encoding="utf-8")
        check("evil-again2" not in t4, "чужой PostUp выкинут перед down")
        check(t4.count("PostUp =") == 1, "после санации один наш PostUp")

        # санация без изменений ничего не пишет (файл не дёргаем зря)
        before = conf.stat().st_mtime_ns
        sanitize_hooks(conf)
        check(conf.stat().st_mtime_ns == before, "чистый конфиг не переписывается")

        # ── IPs должны пережить попадание в shell ────────────────────────
        for bad in ("1.2.3.4; rm -rf /", "999.1.1.1", "1.2.3", "$(reboot)",
                    "1.2.3.4 # x", "1.2.3.4\nrm", "", "1.2.3.4.5"):
            check(not _is_ipv4(bad), f"отклонён подозрительный IP {bad!r}")
        check(_is_ipv4("77.88.8.8"), "обычный IP принят")
        check(_is_ipv4("0.0.0.0"), "0.0.0.0 принят")

        frag = clear_bypass_routes(["1.2.3.4", "5.6.7.8; evil", "$(reboot)"])
        check("1.2.3.4" in frag, "валидный IP попал в shell-фрагмент")
        check("5.6.7.8" not in frag and "reboot" not in frag,
              "невалидные IP не попали в shell-фрагмент")
        check(clear_bypass_routes([]) == "", "пустой список → пустой фрагмент")
        check(clear_bypass_routes(None) == "", "None → пустой фрагмент")

        # ── проверка «полный туннель» ────────────────────────────────────
        check("1.1.1.1" not in EXTRA_BYPASS_IPS and
              "8.8.8.8" not in EXTRA_BYPASS_IPS,
              "публичные DNS не создают дыру в туннеле")
        check("77.88.8.8" in EXTRA_BYPASS_IPS,
              "DNS клиента (yandex) остаётся в обходе")

        fake = Path(td) / "fake-ip"
        fake.write_text("#!/bin/sh\necho '9.9.9.9 dev wg-turn table 51820 src 10.8.0.2'\n",
                        encoding="utf-8")
        fake.chmod(0o755)
        old_ip = vpn.IP
        try:
            vpn.IP = str(fake)
            notes = check_full_tunnel()
            check(any("полный туннель" in n for n in notes),
                  "обычный трафик виден в wg-turn")
            fake.write_text("#!/bin/sh\necho '9.9.9.9 via 192.168.0.1 dev eth0'\n",
                            encoding="utf-8")
            notes = check_full_tunnel()
            check(any("ВНИМАНИЕ" in n for n in notes),
                  "маршрут мимо wg-turn даёт предупреждение")
        finally:
            vpn.IP = old_ip

        # ── битый файл не должен ронять подготовку ───────────────────────
        notes = prepare_wg_conf(Path(td) / "нет-такого.conf", ["1.2.3.4"])
        check(notes and "не прочитать" in notes[0], "отсутствующий конфиг: заметка")

        # Только чужой хук, без DNS и без bypass: файл всё равно должен
        # быть перезаписан, иначе PreUp выполнится от root.
        only_hook = Path(td) / "only-hook.conf"
        only_hook.write_text(
            "[Interface]\nPrivateKey = AAAABBBB\nPreUp = evil-only\n\n"
            "[Peer]\nPublicKey = zzz\nEndpoint = h:1\nAllowedIPs = 0.0.0.0/0\n",
            encoding="utf-8")
        prepare_wg_conf(only_hook, [])
        only_text = only_hook.read_text(encoding="utf-8")
        check("evil-only" not in only_text,
              "чужой PreUp удалён и без DNS/bypass")
        check("PrivateKey = AAAABBBB" in only_text,
              "приватный ключ не потерян при удалении хука")

    print()
    if fails:
        print("ПРОВАЛЕНО:", len(fails), fails)
        return 1
    print("ВСЁ ОК")
    return 0


if __name__ == "__main__":
    sys.exit(main())
