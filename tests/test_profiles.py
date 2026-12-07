"""Проверки упрощённого создания профиля «по одной ссылке».

Запуск: python3 tests/test_profiles.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from qwdtt_gui.profiles import (  # noqa: E402
    LINK_HELP, Profile, default_profile, derived_profile, extract_vk_hash,
    parse_any_link, parse_hashes, parse_link, parse_wdtt_link, strip_vk_hash,
)

# Выдуманный хеш той же формы (base64url, 43 символа) — реальные хеши
# в репозиторий не попадают: по хешу можно зайти в чужой звонок.
HASH = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
fails: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        fails.append(name)
        print(f"FAIL {name} {extra}")


def main() -> int:
    # ── извлечение хеша ────────────────────────────────────────────────────
    check("VK URL", extract_vk_hash(f"https://vk.com/call/join/{HASH}") == HASH)
    check("VK URL m.", extract_vk_hash(f"https://m.vk.ru/call/join/{HASH}") == HASH)
    check("VK URL без схемы", extract_vk_hash(f"vk.com/call/join/{HASH}") == HASH)
    check("голый хеш", extract_vk_hash(HASH) == HASH)
    check("мусор -> пусто", extract_vk_hash("просто какой-то текст") == "")
    check("http с query",
          extract_vk_hash(f"https://vk.com/call/join/{HASH}?from=copy") == HASH)
    check("слишком короткий", extract_vk_hash("https://vk.com/call/join/abc") == "")

    # ── parse_any_link: ссылка на звонок → всё остальное из base ──────────
    base = Profile(name="Основной", peer="node.example.ru:56000",
                   password="secret", workers=18, obfs="video")
    p, err = parse_any_link(f"https://vk.com/call/join/{HASH}", base)
    check("ссылка VK разобрана", p is not None, err)
    if p:
        check("  хеш подставлен", p.hash_list() == [HASH])
        check("  сервер унаследован", p.peer == base.peer)
        check("  пароль унаследован", p.password == base.password)
        check("  потоки унаследованы", p.workers == 18)
        check("  маскировка унаследована", p.obfs == "video")
        check("  имя осмысленное", p.name == f"VK {HASH[:8]}", p.name)
        check("  новый id", p.id != base.id)

    # ── голый хеш ─────────────────────────────────────────────────────────
    p2, err2 = parse_any_link(HASH, base)
    check("голый хеш разобран", p2 is not None, err2)
    check("  тот же результат", p2 is not None and p2.hashes == HASH)

    # ── полный ключ qwdtt:// ──────────────────────────────────────────────
    link = ("qwdtt://config?name=%D0%9A%D0%BB%D1%8E%D1%87&peer=h.ru:1&"
            "pass=p1&hashes=" + HASH)
    p3, err3 = parse_any_link(link, base)
    check("qwdtt:// разобран", p3 is not None, err3)
    if p3:
        check("  peer из ссылки", p3.peer == "h.ru:1")
        check("  пароль из ссылки", p3.password == "p1")

    # ── ошибки ────────────────────────────────────────────────────────────
    p4, err4 = parse_any_link("какой-то мусор", base)
    check("мусор -> ошибка", p4 is None)
    check("  ошибка перечисляет форматы", "vk.com/call/join" in (err4 or ""))
    p5, err5 = parse_any_link("qwdtt://config?name=x", base)
    check("кривой qwdtt -> ошибка", p5 is None)
    check("  упоминает peer", "peer" in (err5 or ""))
    p6, err6 = parse_any_link("", base)
    check("пусто -> ошибка", p6 is None)
    p7, _ = parse_any_link(f"https://github.com/space/space/{HASH}", base)
    check("чужой URL -> ошибка", p7 is None)

    # ── без base: чужих серверов в коде нет, peer остаётся пустым ────────
    p8, err8 = parse_any_link(HASH, None)
    check("база по умолчанию", p8 is not None, err8)
    check("  без чужого peer", p8 is not None and p8.peer == "")
    check("  сервер подставится из qwdtt:// ссылки",
          parse_any_link(link, None)[0] is not None)

    # ── wdtt:// (короткая ссылка из бота) ─────────────────────────────────
    wd = (f"wdtt://node.example.org:56000:56001:9000:"
          f"FakePass12345678:{HASH}")
    p, err = parse_any_link(wd, base)
    check("wdtt разобран", p is not None, err)
    if p is not None:
        check("wdtt peer", p.peer == "node.example.org:56000", p.peer)
        check("wdtt password", p.password == "FakePass12345678", p.password)
        check("wdtt hash", p.hashes == HASH, p.hashes)
        check("wdtt наследует режим", p.mode == base.mode)
        check("wdtt наследует воркеров", p.workers == base.workers)
        check("wdtt наследует socks", p.socks_addr == base.socks_addr)
        check("wdtt не портит id", p.id != base.id)
    check("wdtt разбор напрямую",
          parse_wdtt_link(wd) is not None)
    check("wdtt не за qwdtt",
          parse_wdtt_link(link) is None)
    check("wdtt мало полей",
          parse_wdtt_link("wdtt://host:56000:9000:pass:hash") is None)
    check("wdtt не-числовой порт",
          parse_wdtt_link(f"wdtt://h:abc:1:2:p:{HASH}") is None)
    check("wdtt пустой хеш",
          parse_wdtt_link("wdtt://h:56000:1:2:pass:") is None)
    check("wdtt мусор -> LINK_HELP", parse_any_link("wdtt://oops", base)[0] is None)
    check("wdtt подсказка в LINK_HELP", "wdtt://" in LINK_HELP)

    # ── derived_profile: настройки есть, хешей нет ────────────────────────
    d = derived_profile(base, "Новый")
    check("наследует peer", d.peer == base.peer)
    check("наследует password", d.password == base.password)
    check("не наследует хеши", d.hashes == "")
    check("не наследует id", d.id != base.id)
    check("derived без base", derived_profile(None, "X").peer == "")

    # ── не сломали старое ─────────────────────────────────────────────────
    check("strip_vk_hash", strip_vk_hash(f"https://vk.com/call/join/{HASH}?x=1") == HASH)
    check("parse_hashes", parse_hashes(f"{HASH}, {HASH}") == [HASH])
    check("parse_link", parse_link(link) is not None)
    check("default_profile без чужих данных",
          default_profile().peer == "" and default_profile().password == ""
          and default_profile().hash_list() == [])
    check("default_profile рабочие настройки",
          default_profile().workers == 18 and default_profile().listen_port == 9000)

    print()
    if fails:
        print("ПРОВАЛЕНО:", len(fails), fails)
        return 1
    print("ВСЁ ОК")
    return 0


if __name__ == "__main__":
    sys.exit(main())
