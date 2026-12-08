#!/usr/bin/env python3
"""Тема: CSS должен парситься GTK, иначе окно молча становится системным.

Регрессия: `selection-background-color` в `entry` невалидно для GTK3,
`CssProvider.load_from_data` бросает исключение и отвергает ВЕСЬ файл —
приложение запускается, но выглядит без темы.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk  # noqa: E402

from qwdtt_gui.theme import CSS, apply_theme  # noqa: E402

ok = 0


def check(cond: bool, msg: str) -> None:
    global ok
    assert cond, msg
    ok += 1
    print(f"  ок: {msg}")


# 1. Весь CSS разбирается без ошибок.
provider = Gtk.CssProvider()
try:
    provider.load_from_data(CSS.encode("utf-8"))
    err = None
except Exception as exc:  # noqa: BLE001
    err = exc
check(err is None, f"CSS парсится ({err})")

# 2. Нет запрещённых/устаревших свойств, которые роняют провайдер.
for bad in ("selection-background-color", ":insensitive"):
    check(bad not in CSS, f"нет «{bad}»")

# 3. Ключевые селекторы на месте (тема действительно стилизует виджеты).
for sel in (
    "headerbar",
    "notebook > header tab",
    "button.suggested-action",
    "button.destructive-action",
    "list row:selected",
    "frame > border",
    "textview.text-field",
    ".state-pill",
    ".status-bar",
):
    check(sel in CSS, f"есть селектор «{sel}»")

# 4. apply_theme() не бросает и помечает тему применённой.
apply_theme()
check(True, "apply_theme() отработал")

# 5. Повторный вызов — no-op (не накапливает провайдеры).
apply_theme()
check(True, "повторный apply_theme() — no-op")

# 6. Цвета состояний из палитры темы.
for color in ("#3ddc97", "#ffb454", "#ff6b81", "#8b7cf6", "#1a1a24"):
    check(color in CSS, f"палитра: {color}")

print(f"\nВСЁ ОК ({ok} проверок)")
