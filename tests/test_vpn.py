#!/usr/bin/env python3
"""Проверки подготовки wg-turn.conf: чужие хуки не должны дойти до root.

wg-quick исполняет PreUp/PostUp/PreDown/PostDown от имени root, а конфиг
пишет wdtt-client (не мы) — значит, всё, что мы не писали сами, должно
выкидываться перед вызовом wg-quick.

Запуск: python3 tests/test_vpn.py
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import qwdtt_gui.vpn as vpn  # noqa: E402
from qwdtt_gui.vpn import (  # noqa: E402
    EXTRA_BYPASS_IPS, _dns_down_hook, _dns_up_hook, _hook_down, _hook_up,
    _is_ipv4, bypass_file, check_dns, check_full_tunnel, check_ipv6,
    check_local_proxy, check_routing, clear_bypass_routes, parse_dns_servers,
    prepare_wg_conf, read_bypass, read_dns_servers, sanitize_hooks,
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
        check(f"PostUp = {_dns_up_hook(['1.1.1.1'])}" in text,
              "DNS PostUp записан")
        check(f"PostDown = {_dns_down_hook()}" in text,
              "DNS PostDown записан")
        check(read_dns_servers(conf) == ["1.1.1.1"],
              "DNS-серверы сохранены рядом с конфигом")
        check((conf.stat().st_mode & 0o777) == 0o600, "права конфига 0600")
        check(read_bypass(conf) == ["1.2.3.4", "5.6.7.8"], "bypass сохранён")
        check(bypass_file(conf).exists(), "файл bypass появился")

        # повторная правка не должна дублировать хуки
        prepare_wg_conf(conf, ["1.2.3.4", "5.6.7.8"])
        text2 = conf.read_text(encoding="utf-8")
        check(text2.count("PostUp =") == 2,
              "хуки не задублированы (bypass + DNS)")
        check(text2.count("PostDown =") == 2,
              "PostDown не задублирован (bypass + DNS)")
        check(f"PostUp = {_dns_up_hook(['1.1.1.1'])}" in text2,
              "DNS PostUp переживает повторную правку")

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
        check(f"PostUp = {_dns_up_hook(['1.1.1.1'])}" in t3,
              "наш DNS PostUp пережил санацию")
        check(f"PostDown = {_dns_down_hook()}" in t3,
              "наш DNS PostDown пережил санацию")
        check("PrivateKey = AAAABBBBCCCCDDDD" in t3, "данные не тронуты санацией")

        conf.write_text(
            t3.replace("Address = 10.8.0.2/32",
                       "Address = 10.8.0.2/32\nPostUp = evil-again2"),
            encoding="utf-8")
        sanitize_hooks(conf)
        t4 = conf.read_text(encoding="utf-8")
        check("evil-again2" not in t4, "чужой PostUp выкинут перед down")
        check(t4.count("PostUp =") == 2, "после санации два наших PostUp")
        check(t4.count("PostDown =") == 2,
              "после санации два наших PostDown")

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

        # ── DNS: разбор, выключенный режим, shell-хуки ────────────────────
        check(parse_dns_servers("[Interface]\nDNS = 1.1.1.1, 1.0.0.1\n")
              == ["1.1.1.1", "1.0.0.1"], "DNS-серверы разобраны")
        check(parse_dns_servers("DNS = 1.1.1.1; reboot\n") == [],
              "мусор в DNS отклонён")
        check(parse_dns_servers("DNS = 2606:4700:4700::1111\n")
              == ["2606:4700:4700::1111"], "IPv6 DNS принят")

        nodns_dir = Path(td) / "nodns"
        nodns_dir.mkdir()
        nodns = nodns_dir / "wg-turn.conf"
        nodns.write_text(
            "[Interface]\nPrivateKey = AAAABBBB\nDNS = 1.1.1.1\n\n"
            "[Peer]\nPublicKey = zzz\nEndpoint = h:1\n"
            "AllowedIPs = 0.0.0.0/0\n", encoding="utf-8")
        notes = prepare_wg_conf(nodns, ["1.2.3.4"], dns_tunnel=False)
        nt = nodns.read_text(encoding="utf-8")
        check("DNS =" not in nt and "sh -c 'dns=" not in nt,
              "DNS-хук не добавлен при выключенном DNS-туннеле")
        check(not (nodns_dir / "dns-servers.txt").exists(),
              "при выключенном DNS sidecar не создан")
        check(any("DNS через туннель выключен" in n for n in notes),
              "журнал объясняет выключенный DNS-туннель")

        dns_dir = Path(td) / "dns"
        dns_dir.mkdir()
        fakebin = dns_dir / "bin"
        fakebin.mkdir()
        for name in ("resolvectl", "systemctl"):
            fp = fakebin / name
            fp.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            fp.chmod(0o755)
        rc = dns_dir / "resolv.conf"
        bak = dns_dir / "resolv.conf.bak"
        orig = "nameserver 192.168.0.1\nsearch lan\n"
        rc.write_text(orig, encoding="utf-8")
        env = dict(os.environ, PATH=f"{fakebin}:/usr/bin:/bin")

        up_hook = _dns_up_hook(["1.1.1.1", "1.0.0.1"], resolv_conf=rc,
                               backup=bak)
        down_hook = _dns_down_hook(resolv_conf=rc, backup=bak)
        # Регрессия 1.08: wg-quick в Debian режет строку по первому «#»
        # (stripped="${line%%\#*}") даже внутри кавычек, и PostUp с
        # комментарием # qwdtt-gui обрывался → eval: unexpected EOF.
        hooks = [up_hook, down_hook,
                 _hook_up(["1.2.3.4"]), _hook_down(["1.2.3.4"])]
        check(all("#" not in h and h.split("#", 1)[0] == h for h in hooks),
              "в хуках нет # (старый wg-quick не обрезает строку)")
        check(subprocess.run(["sh", "-n", "-c", up_hook]).returncode == 0
              and subprocess.run(["sh", "-n", "-c", down_hook]).returncode == 0,
              "shell-синтаксис DNS-хуков корректен")
        p = subprocess.run(["/bin/sh", "-c", up_hook], capture_output=True,
                           text=True, env=env)
        check(p.returncode == 0 and "DNS через туннель" in p.stderr,
              "DNS PostUp выполняется без ошибок")
        t = rc.read_text(encoding="utf-8")
        check("# qwdtt-gui" in t and "nameserver 1.1.1.1" in t,
              "PostUp записал DNS из конфига")
        check(bak.exists() and bak.read_text(encoding="utf-8") == orig,
              "старый resolv.conf сохранён в резерв")

        old_which = vpn.shutil.which
        vpn.shutil.which = lambda _name: None
        try:
            notes = check_dns(["1.1.1.1", "1.0.0.1"], True, resolv_conf=rc)
            check(any("через туннель" in n for n in notes),
                  "check_dns видит применённый DNS")
            notes = check_dns(["1.1.1.1"], False, resolv_conf=rc)
            check(any("выключен в профиле" in n for n in notes),
                  "check_dns сообщает о выключенном DNS")
            notes = check_dns([], True, resolv_conf=rc)
            check(any("нет DNS" in n for n in notes),
                  "check_dns сообщает об отсутствии DNS в конфиге")
        finally:
            vpn.shutil.which = old_which

        p = subprocess.run(["/bin/sh", "-c", down_hook], capture_output=True,
                           text=True, env=env)
        check(p.returncode == 0 and rc.read_text(encoding="utf-8") == orig,
              "PostDown вернул старый resolv.conf")
        check(not bak.exists(), "резерв resolv.conf удалён после PostDown")

        # Симлинк /etc/resolv.conf не трогаем (за ним может быть resolved).
        link_dir = Path(td) / "dns-link"
        link_dir.mkdir()
        target = link_dir / "real.conf"
        target.write_text("nameserver 192.168.0.2\n", encoding="utf-8")
        rc_link = link_dir / "resolv.conf"
        rc_link.symlink_to(target)
        link_hook = _dns_up_hook(["1.1.1.1"], resolv_conf=rc_link,
                                 backup=link_dir / "bak")
        p = subprocess.run(["/bin/sh", "-c", link_hook], capture_output=True,
                           text=True, env=env)
        check(p.returncode == 0 and target.read_text(encoding="utf-8")
              == "nameserver 192.168.0.2\n",
              "симлинк resolv.conf не перезаписан")

        # Отсутствующий resolv.conf не создаём (иначе нечего восстанавливать).
        missing_rc = Path(td) / "dns-missing" / "resolv.conf"
        missing_rc.parent.mkdir()
        miss_hook = _dns_up_hook(["1.1.1.1"], resolv_conf=missing_rc,
                                 backup=missing_rc.parent / "bak")
        p = subprocess.run(["/bin/sh", "-c", miss_hook], capture_output=True,
                           text=True, env=env)
        check(p.returncode == 0 and "не найден" in p.stderr
              and not missing_rc.exists(),
              "отсутствующий resolv.conf не создаётся")

        # Старый sidecar от прошлой сессии не применяется к свежему конфигу
        # без DNS и удаляется.
        stale_dir = Path(td) / "dns-stale"
        stale_dir.mkdir()
        stale = stale_dir / "wg-turn.conf"
        stale.write_text(
            "[Interface]\nPrivateKey = AAAABBBB\n\n"
            "[Peer]\nPublicKey = zzz\nEndpoint = h:1\n"
            "AllowedIPs = 0.0.0.0/0\n", encoding="utf-8")
        stale_side = stale_dir / "dns-servers.txt"
        stale_side.write_text("1.1.1.1\n", encoding="utf-8")
        prepare_wg_conf(stale, [])
        st = stale.read_text(encoding="utf-8")
        check("resolvectl dns wg-turn" not in st and not stale_side.exists(),
              "старый DNS sidecar не применён и удалён")

        # Посторонний PostUp с похожей строкой не должен доверять sidecar.
        stale.write_text(
            "[Interface]\nPrivateKey = AAAABBBB\n"
            "PostUp = echo resolvectl dns wg-turn\n\n"
            "[Peer]\nPublicKey = zzz\nEndpoint = h:1\n"
            "AllowedIPs = 0.0.0.0/0\n", encoding="utf-8")
        stale_side.write_text("9.9.9.9\n", encoding="utf-8")
        prepare_wg_conf(stale, [])
        st = stale.read_text(encoding="utf-8")
        check("9.9.9.9" not in st and "echo resolvectl" not in st
              and not stale_side.exists(),
              "чужой PostUp не заставляет применять старый DNS sidecar")

        # Ветка systemd-resolved: resolv.conf не трогаем, зовём resolvectl.
        rd_dir = Path(td) / "dns-resolved"
        rd_dir.mkdir()
        rdbin = rd_dir / "bin"
        rdbin.mkdir()
        calls = rd_dir / "calls.log"
        fake_resolvectl = rdbin / "resolvectl"
        fake_resolvectl.write_text(
            f"#!/bin/sh\necho \"$*\" >> {calls}\nexit 0\n",
            encoding="utf-8")
        fake_resolvectl.chmod(0o755)
        fake_systemctl = rdbin / "systemctl"
        fake_systemctl.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_systemctl.chmod(0o755)
        rc2 = rd_dir / "resolv.conf"
        rc2.write_text("nameserver 192.168.0.3\n", encoding="utf-8")
        rd_env = dict(os.environ, PATH=f"{rdbin}:/usr/bin:/bin")
        up2 = _dns_up_hook(["1.1.1.1"], resolv_conf=rc2,
                           backup=rd_dir / "bak")
        down2 = _dns_down_hook(resolv_conf=rc2, backup=rd_dir / "bak")
        p = subprocess.run(["/bin/sh", "-c", up2], capture_output=True,
                           text=True, env=rd_env)
        check(p.returncode == 0 and "systemd-resolved" in p.stderr,
              "PostUp использует systemd-resolved, когда он активен")
        check(rc2.read_text(encoding="utf-8") == "nameserver 192.168.0.3\n",
              "при systemd-resolved resolv.conf не переписан")
        p = subprocess.run(["/bin/sh", "-c", down2], capture_output=True,
                           text=True, env=rd_env)
        log = calls.read_text(encoding="utf-8") if calls.exists() else ""
        check("dns wg-turn 1.1.1.1" in log and "domain wg-turn ~." in log
              and "revert wg-turn" in log,
              "resolvectl dns/domain/revert вызваны")

        # ── маршруты: правила, таблица, IPv6, локальный прокси ───────────
        fake_ip = Path(td) / "fake-ip-routing"
        good_script = """#!/bin/sh
case "$*" in
  "-4 rule show")
    echo "0: from all lookup local"
    echo "32764: from all lookup main suppress_prefixlength 0"
    echo "32765: not fwmark 0xca6c lookup 51820" ;;
  "-4 route show table 51820")
    echo "default dev wg-turn table 51820" ;;
  "-4 route get 9.9.9.9")
    echo "9.9.9.9 dev wg-turn table 51820 src 10.66.0.1" ;;
  "-4 route get 1.2.3.4"|"-4 route get 5.6.7.8")
    echo "$3 dev enp6s0 src 192.168.0.10" ;;
  "-6 route show default") : ;;
  *) exit 1 ;;
esac
"""
        fake_ip.write_text(good_script, encoding="utf-8")
        fake_ip.chmod(0o755)
        old_ip = vpn.IP
        try:
            vpn.IP = str(fake_ip)
            notes = check_routing("1.2.3.4:56000", ["1.2.3.4", "5.6.7.8"],
                                  [], False, "")
            joined = "\n".join(notes)
            check("правила wg-quick на месте" in joined,
                  "проверка видит правила wg-quick")
            check("таблица 51820: default → wg-turn" in joined,
                  "проверка видит default в таблице 51820")
            check("полный туннель: 9.9.9.9 → wg-turn" in joined,
                  "проверка видит полный туннель")
            check("обход проверен" in joined,
                  "проверка видит обход сервера")
            check("намеренно" in joined,
                  "журнал объясняет намеренный обход сервера/TURN")
            check("IPv6: маршрута по умолчанию нет" in joined,
                  "проверка IPv6 без default не пугает")

            fake_ip.write_text(
                "#!/bin/sh\n"
                "case \"$*\" in\n"
                "  '-4 rule show') echo '32766: from all lookup main' ;;\n"
                "  '-4 route show table 51820') : ;;\n"
                "  '-4 route get 9.9.9.9') echo '9.9.9.9 via 192.168.0.1 dev enp6s0' ;;\n"
                "  '-4 route get 1.2.3.4'|'-4 route get 5.6.7.8') echo \"$3 dev enp6s0\" ;;\n"
                "  '-6 route show default') echo 'default via fe80::1 dev enp6s0' ;;\n"
                "  *) exit 1 ;;\n"
                "esac\n", encoding="utf-8")
            fake_ip.chmod(0o755)
            notes = check_routing("1.2.3.4:56000", ["1.2.3.4", "5.6.7.8"],
                                  [], False, "")
            joined = "\n".join(notes)
            check("не видно правил wg-quick" in joined,
                  "проверка ругается на отсутствие правил wg-quick")
            check("ВНИМАНИЕ: 9.9.9.9 идёт мимо" in joined,
                  "проверка ловит маршрут мимо wg-turn")
            check("IPv6-маршрут по умолчанию" in joined,
                  "проверка предупреждает об IPv6-утечке")
        finally:
            vpn.IP = old_ip

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        check(check_local_proxy(f"127.0.0.1:{port}") == [],
              "занятый локальный порт не даёт ложного предупреждения")
        srv.close()
        notes = check_local_proxy(f"127.0.0.1:{port}")
        check(any("не слушает" in n and "Telegram" in n for n in notes),
              "свободный SOCKS5-порт даёт подсказку про прокси приложений")
        check(check_local_proxy("") == [], "пустой SOCKS5-адрес ничего не пишет")

    print()
    if fails:
        print("ПРОВАЛЕНО:", len(fails), fails)
        return 1
    print("ВСЁ ОК")
    return 0


if __name__ == "__main__":
    sys.exit(main())
