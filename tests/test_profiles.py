"""Проверки упрощённого создания профиля «по одной ссылке».

Запуск: python3 tests/test_profiles.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from qwdtt_gui.profiles import (  # noqa: E402
    LINK_HELP, Profile, ProfileStore, build_link, default_profile,
    derived_profile, extract_vk_hash, extract_links, parse_any_link,
    parse_hashes, parse_link, parse_links, parse_wdtt_link, split_links,
    strip_vk_hash,
)

# Выдуманные хеши той же формы (base64url, 43 символа) — реальные хеши
# в репозиторий не попадают: по хешу можно зайти в чужой звонок.
HASH = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
HASH2 = "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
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

    # ── wdtt://connect?v=1 (новая query-форма из бота) ────────────────────
    def q(**kw) -> str:
        from urllib.parse import quote
        return "wdtt://connect?" + "&".join(
            f"{k}={quote(str(v), safe='')}" for k, v in kw.items())
    good = q(v=1, host="de.example.org", dtls=56000, wg=56001, local=9000,
             password="Pass1234567890ab",
             hashes=f"{HASH},{HASH2}", name="@myvpn")
    pq, errq = parse_any_link(good, base)
    check("connect разобран", pq is not None, errq)
    if pq is not None:
        check("connect name из ссылки", pq.name == "@myvpn", pq.name)
        check("connect peer", pq.peer == "de.example.org:56000", pq.peer)
        check("connect password", pq.password == "Pass1234567890ab")
        check("connect все хеши", pq.hash_list() == [HASH, HASH2],
              str(pq.hash_list()))
        check("connect local -> listen_port", pq.listen_port == 9000,
              str(pq.listen_port))
        check("connect наследует режим", pq.mode == base.mode)
        check("connect наследует воркеров", pq.workers == base.workers)
    check("connect без host", parse_wdtt_link(
        q(v=1, dtls=56000, password="x" * 12, hashes=HASH)) is None)
    check("connect без пароля", parse_wdtt_link(
        q(v=1, host="h", dtls=56000, hashes=HASH)) is None)
    check("connect без хешей", parse_wdtt_link(
        q(v=1, host="h", dtls=56000, password="x" * 12)) is None)
    check("connect битый порт", parse_wdtt_link(
        q(v=1, host="h", dtls="0", password="x" * 12, hashes=HASH)) is None)
    check("connect не трогает qwdtt",
          parse_wdtt_link(link) is None)

    # Ссылка без workers/port не должна затирать настройки базового профиля
    # значениями по умолчанию (9/9000).
    base_opts = Profile(name="base", peer="b:1", password="pw",
                        workers=33, listen_port=7777)
    p_opts, _ = parse_any_link(
        f"qwdtt://config?peer=h:2&pass=x&hashes={HASH}", base_opts)
    check("qwdtt: воркеры наследуются, если их нет в ссылке",
          p_opts is not None and p_opts.workers == 33,
          str(p_opts and p_opts.workers))
    check("qwdtt: listen_port наследуется, если его нет в ссылке",
          p_opts is not None and p_opts.listen_port == 7777,
          str(p_opts and p_opts.listen_port))

    # host с портом внутри: не превращаем peer в host:port:port.
    p_hp, _ = parse_any_link(
        q(v=1, host="node.example.org:56000", password="Pass1234567890ab",
          hashes=HASH), base)
    check("connect: порт внутри host не дублируется",
          p_hp is not None and p_hp.peer == "node.example.org:56000",
          str(p_hp and p_hp.peer))
    check("connect: host с портом задаёт dtls",
          p_hp is not None and p_hp.peer.endswith(":56000"),
          str(p_hp and p_hp.peer))

    # IPv6: в peer нужны квадратные скобки, иначе клиент не разберёт адрес.
    p_v6, _ = parse_any_link(
        q(v=1, host="2001:db8::1", dtls=56000,
          password="Pass1234567890ab", hashes=HASH), base)
    check("connect: bare IPv6 заворачивается в скобки",
          p_v6 is not None and p_v6.peer == "[2001:db8::1]:56000",
          str(p_v6 and p_v6.peer))
    p_v6b, _ = parse_any_link(
        q(v=1, host="[2001:db8::2]", dtls=56000,
          password="Pass1234567890ab", hashes=HASH), base)
    check("connect: IPv6 в скобках не дублирует скобки",
          p_v6b is not None and p_v6b.peer == "[2001:db8::2]:56000",
          str(p_v6b and p_v6b.peer))

    # ── несколько ссылок сразу ────────────────────────────────────────────
    two = good + "\n" + q(v=1, host="de.example.org", dtls=56000,
                          password="Other1234567890", hashes=HASH, name="@v2")
    many, e2 = parse_links(two, base)
    check("split: 2 ссылки", len(many) == 2, str(len(many)))
    check("split: без ошибок", e2 == [], str(e2))
    check("split: пароли разные",
          len({p.password for p in many}) == 2)
    check("split: имена разные",
          [p.name for p in many] == ["@myvpn", "@v2"])
    check("split: дубль не плодится",
          len(parse_links(good + " " + good, base)[0]) == 1)
    check("split: мусор не валит остальное",
          len(parse_links("просто текст\n" + good, base)[0]) == 1)
    check("split: пусто -> ошибка",
          parse_links("   ", base) == ([], ["Пустая ссылка."]))
    check("split_links: запятые внутри не рвёт",
          split_links(f"{good},{good}") == [good])
    # Одинаковые хеши, но разные VPN — это разные профили
    check("одинаковые хеши -> 2 профиля",
          len({p.password for p in many}) == 2)

    # ── несколько голых хешей через запятую ───────────────────────────────
    check("несколько голых хешей",
          parse_any_link(f"{HASH},{HASH2}", base)[0].hash_list() == [HASH, HASH2])

    # ── 1.01: новые подключения ────────────────────────────────────────────
    key = ("wdtt://connect?v=1&host=de.example.ru&dtls=56000&wg=56001"
           f"&local=9000&password=secret&hashes={HASH}%2C{HASH2}"
           "&name=%40urumanshunvpn2")
    key2 = key.replace("de.example.ru", "other.example.ru").replace(HASH, HASH2)

    # Целое сообщение бота с пояснениями и обратными кавычками.
    msg = (f"Здравствуйте! Ваш ключ готов:\n`{key}`\n"
           f"Сохраните его.\nЕщё один: {key2}")
    ps, es = parse_links(msg, base)
    check("сообщение бота: 2 ключа", len(ps) == 2 and not es,
          f"{len(ps)} {es}")
    check("extract_links находит обе ссылки", len(extract_links(msg)) == 2)

    # Синонимы параметров (port/pass/vk/listen/title).
    alt = (f"wdtt://connect?server=node.example.ru&port=56000&pass=pw"
           f"&vk={HASH}&listen=9000&title=Альт")
    pa, _ = parse_any_link(alt, base)
    check("синонимы параметров", pa is not None
          and pa.peer == "node.example.ru:56000" and pa.password == "pw"
          and pa.name == "Альт" and pa.listen_port == 9000, str(pa))

    # Разделители ; и | между ключами.
    ps, es = parse_links(f"{key};{key2}|{HASH}", base)
    check("разделители ; и |", len(ps) == 3 and not es, f"{len(ps)} {es}")

    # Хвостовая пунктуация и заглавная схема.
    check("точка в конце ссылки",
          parse_any_link(key + ".", base)[0] is not None)
    check("заглавная схема WDTT://",
          parse_any_link("WDTT://" + key[len("wdtt://"):], base)[0]
          is not None)

    # Только слова из чужого текста — одна понятная ошибка, а не N слов.
    ps, es = parse_links("просто слова без единой ссылки", base)
    check("слова без ссылок -> подсказка", not ps and len(es) == 1, str(es))
    check("подсказка про сообщение бота", "сообщение бота" in LINK_HELP)

    # Старые формы не сломаны.
    check("старый wdtt:// по-прежнему работает",
          parse_wdtt_link(f"wdtt://h.example.ru:56000:56001:9000:pw:{HASH}")
          is not None)
    check("qwdtt://config по-прежнему работает",
          parse_link(f"qwdtt://config?peer=h.ru:1&pass=p&hashes={HASH}")
          is not None)

    # ── last_used ─────────────────────────────────────────────────────────
    check("last_used по умолчанию 0", base.last_used == 0.0)
    check("last_used не ломает round-trip",
          Profile.from_dict(base.to_dict()).last_used == 0.0)

    # ── derived_profile: настройки есть, хешей нет ────────────────────────
    d = derived_profile(base, "Новый")
    check("наследует peer", d.peer == base.peer)
    check("наследует password", d.password == base.password)
    check("не наследует хеши", d.hashes == "")
    check("не наследует id", d.id != base.id)
    check("derived без base", derived_profile(None, "X").peer == "")

    # ── автозвонок ────────────────────────────────────────────────────────
    auto = Profile(name="auto", peer="h:1", password="pw", auto_call=True,
                   auto_call_hash=HASH, auto_call_id="call-id")
    auto2 = Profile.from_dict(auto.to_dict())
    check("auto_call сохраняется", auto2.auto_call is True)
    check("auto_call_hash сохраняется", auto2.auto_call_hash == HASH)
    check("auto_call_id сохраняется", auto2.auto_call_id == "call-id")
    check("auto_call по умолчанию выключен", default_profile().auto_call is False)
    check("DNS через туннель по умолчанию включён",
          default_profile().dns_tunnel is True)
    dns_off = Profile(name="dns-off", peer="h:1", password="pw",
                      dns_tunnel=False)
    check("dns_tunnel=False сохраняется",
          Profile.from_dict(dns_off.to_dict()).dns_tunnel is False)
    check("derived наследует dns_tunnel",
          derived_profile(dns_off, "Ещё").dns_tunnel is False)
    check("derived наследует auto_call",
          derived_profile(auto, "Ещё").auto_call is True)
    check("derived не наследует auto_call_hash",
          derived_profile(auto, "Ещё").auto_call_hash == "")
    base_auto = Profile(name="auto-base", peer="h:1", password="pw",
                        auto_call=True)
    imp, _ = parse_any_link(
        f"qwdtt://config?peer=h:2&pass=p&hashes={HASH}", base_auto)
    check("импорт с хешем выключает auto_call",
          imp is not None and imp.auto_call is False)
    bare, _ = parse_any_link(f"vk.com/call/join/{HASH}", base_auto)
    check("импорт ссылки VK выключает auto_call",
          bare is not None and bare.auto_call is False)
    auto_link = build_link(auto)
    check("экспорт auto_call содержит auto=1", "auto=1" in auto_link, auto_link)
    auto_imp, auto_err = parse_any_link(auto_link, base)
    check("импорт auto=1 разобран", auto_imp is not None, auto_err)
    check("импорт auto=1 включает auto_call",
          auto_imp is not None and auto_imp.auto_call is True)
    check("импорт auto=1 без хешей",
          auto_imp is not None and auto_imp.hash_list() == [])

    # ── не сломали старое ─────────────────────────────────────────────────
    check("strip_vk_hash", strip_vk_hash(f"https://vk.com/call/join/{HASH}?x=1") == HASH)
    check("parse_hashes", parse_hashes(f"{HASH}, {HASH}") == [HASH])
    check("parse_link", parse_link(link) is not None)
    check("default_profile без чужих данных",
          default_profile().peer == "" and default_profile().password == ""
          and default_profile().hash_list() == [])
    check("default_profile рабочие настройки",
          default_profile().workers == 18 and default_profile().listen_port == 9000)

    # ── битый profiles.json не должен ронять приложение ───────────────────
    with tempfile.TemporaryDirectory() as td:
        bad = Path(td) / "profiles.json"
        bad.write_text("[1, 2, 3]", encoding="utf-8")
        store = ProfileStore(bad)
        check("битый profiles.json: остаётся рабочий профиль",
              len(store.profiles) == 1 and store.active is not None)

        bad.write_text(
            '{"profiles": [{"peer": 5, "password": ["x"], "workers": "18",'
            ' "last_used": 3}], "active_id": []}', encoding="utf-8")
        store = ProfileStore(bad)
        p = store.profiles[0]
        check("profiles.json: неверные типы полей не роняют загрузку",
              p.peer == "" and p.password == "" and p.workers == 18
              and p.last_used == 3.0 and store.active is not None)

    print()
    if fails:
        print("ПРОВАЛЕНО:", len(fails), fails)
        return 1
    print("ВСЁ ОК")
    return 0


if __name__ == "__main__":
    sys.exit(main())
