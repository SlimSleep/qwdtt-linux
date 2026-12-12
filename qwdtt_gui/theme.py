"""Единая тема оформления (GTK3 CSS).

Приложение рисуется тёмным: фон #1a1a24, фиолетовый акцент #8b7cf6.
Раньше почти всё шло из темы окружения (Adwaita/Breeze), из-за чего
кнопки, поля и строки списка выглядели по-разному, а цвета меток журнала
(`LOG_TAG_COLORS`) вообще были под светлый фон.

CSS подключается один раз на весь экран (add_provider_for_screen), поэтому
хватает вызова apply_theme() при создании окна.
"""
from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

CSS = """
/* ── База ─────────────────────────────────────────────────────────────── */
window {
  background-color: #1a1a24;
  color: #e8e8f2;
}

.dim-label { color: #9c9cb4; }

.title { font-weight: bold; font-size: 10pt; }
.subtitle { color: #9c9cb4; font-size: 8.5pt; }

/* ── Заголовок окна ───────────────────────────────────────────────────── */
headerbar {
  background: linear-gradient(to bottom, #262635, #1f1f2c);
  border-bottom: 1px solid #14141c;
  padding: 4px 8px;
  min-height: 30px;
}
headerbar button {
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 4px 8px;
  color: #e8e8f2;
}
headerbar button:hover {
  background-color: #31313f;
  border-color: #3f3f52;
}
headerbar .titlebutton { padding: 2px; }

/* Кнопки окна рисуем сами: системные titlebutton в тёмной теме бывают
   тёмными на тёмном фоне. Явные размер и цвет — чтобы их было видно. */
.window-controls button {
  min-width: 26px;
  min-height: 26px;
  padding: 0 5px;
  margin: 0;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: #d8d8ea;
  font-size: 13pt;
  font-weight: bold;
}
.window-controls button:hover {
  background-color: #35354a;
  border-color: #474760;
  color: #ffffff;
}
.window-controls button:active { background-color: #2a2a3a; }
.window-controls button.close:hover {
  background-color: #d94f63;
  border-color: #e66b7d;
  color: #ffffff;
}
.window-controls image { color: inherit; }

/* Плашка состояния в заголовке: видна на любой вкладке.
   Фон рисует контейнер (.state-pill), текст наследуется меткой. */
.state-pill {
  padding: 3px 11px;
  border-radius: 11px;
  font-size: 8.5pt;
  font-weight: bold;
  background-color: #14141c;
  color: #9c9cb4;
  border: 1px solid #46465c;
}
.state-pill label { color: inherit; }
.state-pill.state-on {
  background-color: rgba(61, 220, 151, .14);
  color: #3ddc97;
  border-color: rgba(61, 220, 151, .45);
}
.state-pill.state-busy {
  background-color: rgba(255, 180, 84, .14);
  color: #ffb454;
  border-color: rgba(255, 180, 84, .45);
}
.state-pill.state-err {
  background-color: rgba(255, 107, 129, .14);
  color: #ff6b81;
  border-color: rgba(255, 107, 129, .45);
}

/* ── Вкладки ──────────────────────────────────────────────────────────── */
notebook { background-color: #1a1a24; }
notebook > header {
  background-color: #21212e;
  border-bottom: 1px solid #14141c;
  min-height: 32px;
}
notebook > header tab {
  padding: 7px 16px;
  margin: 5px 2px 0 2px;
  border-radius: 7px 7px 0 0;
  border: 1px solid transparent;
  background-color: transparent;
  color: #9c9cb4;
  font-size: 9pt;
}
notebook > header tab:hover {
  background-color: #2a2a3a;
  color: #e8e8f2;
}
notebook > header tab:checked {
  background-color: #1a1a24;
  border-color: #333344;
  color: #cfc8ff;
  font-weight: bold;
  box-shadow: inset 0 2px 0 #8b7cf6;
}

/* ── Кнопки ───────────────────────────────────────────────────────────── */
button {
  background: linear-gradient(to bottom, #2f2f40, #292937);
  border: 1px solid #3f3f52;
  border-radius: 7px;
  padding: 6px 14px;
  min-height: 18px;
  color: #e8e8f2;
  text-shadow: none;
  box-shadow: none;
  transition: background-color 120ms ease, border-color 120ms ease;
}
button:hover {
  background: linear-gradient(to bottom, #37374b, #303043);
  border-color: #4c4c66;
}
button:active { background: #242431; }
button:disabled {
  background: #22222e;
  border-color: #2f2f3e;
  color: #6f6f86;
}
button:focus { outline-color: rgba(139, 124, 246, .55); }

button.suggested-action {
  background: linear-gradient(to bottom, #8b7cf6, #7566ee);
  border-color: #6a5ae4;
  color: #ffffff;
  font-weight: bold;
}
button.suggested-action:hover {
  background: linear-gradient(to bottom, #9a8cf9, #8071f3);
  border-color: #7a6af0;
}
button.suggested-action:active { background: #6a5ae4; }
button.suggested-action:disabled {
  background: #2c2c3c;
  border-color: #35354a;
  color: #6f6f86;
}

button.destructive-action {
  background: linear-gradient(to bottom, #e05a6f, #cd4f64);
  border-color: #bd4559;
  color: #ffffff;
  font-weight: bold;
}
button.destructive-action:hover {
  background: linear-gradient(to bottom, #eb6c81, #d95a70);
  border-color: #cc5266;
}
button.destructive-action:active { background: #bd4559; }

button.flat {
  background: transparent;
  border-color: transparent;
  color: #c9c9dc;
}
button.flat:hover { background-color: #2f2f40; border-color: #3f3f52; }

linked > button { border-radius: 0; margin-left: -1px; }
linked > button:first-child {
  margin-left: 0;
  border-top-left-radius: 7px;
  border-bottom-left-radius: 7px;
}
linked > button:last-child { border-top-right-radius: 7px; border-bottom-right-radius: 7px; }

/* ── Поля ввода ───────────────────────────────────────────────────────── */
entry {
  background-color: #17171f;
  border: 1px solid #3f3f52;
  border-radius: 7px;
  padding: 6px 10px;
  color: #e8e8f2;
  caret-color: #e8e8f2;
  transition: border-color 120ms ease, box-shadow 120ms ease;
}
entry selection { background-color: #8b7cf6; color: #ffffff; }
entry:focus {
  border-color: #8b7cf6;
  box-shadow: 0 0 0 2px rgba(139, 124, 246, .22);
}
entry:disabled {
  background-color: #1e1e28;
  color: #7a7a92;
}
entry image { color: #8a8aa2; }
entry error { color: #ff6b81; }

combobox > button, combobox button {
  background: #17171f;
  border: 1px solid #3f3f52;
  border-radius: 7px;
  padding: 6px 10px;
  min-height: 18px;
  color: #e8e8f2;
}
combobox > button:hover, combobox button:hover {
  background: #1d1d27;
  border-color: #4c4c66;
}
combobox .arrow, arrow { color: #9c9cb4; }

spinbutton {
  background: #17171f;
  border: 1px solid #3f3f52;
  border-radius: 7px;
  color: #e8e8f2;
}
spinbutton entry, spinbutton > entry {
  background: transparent;
  border: none;
  border-radius: 0;
  padding: 6px 4px;
  color: #e8e8f2;
}
spinbutton button, spinbutton > button {
  background: transparent;
  border: none;
  border-radius: 0;
  padding: 0 7px;
  color: #9c9cb4;
}
spinbutton button:hover, spinbutton > button:hover {
  background-color: #2f2f40;
  color: #e8e8f2;
}
spinbutton:focus-within { border-color: #8b7cf6; }

check, radio { color: #e8e8f2; min-width: 14px; min-height: 14px; }
check:checked, radio:checked {
  background-color: #8b7cf6;
  border-color: #6a5ae4;
}
check:hover, radio:hover { border-color: #7a6af0; }

/* ── Список ключей ────────────────────────────────────────────────────── */
list { background-color: transparent; }
list row {
  padding: 5px 6px;
  margin: 1px 0;
  border: 1px solid transparent;
  border-radius: 8px;
  background-color: transparent;
  color: #e8e8f2;
}
list row:hover { background-color: #262634; }
list row:selected {
  background-color: #2f2c52;
  border-color: #46407a;
  color: #ffffff;
}
list row:selected:hover { background-color: #363260; }

/* ── Карточки, рамки, разделители ─────────────────────────────────────── */
frame { border: none; }
frame > border {
  background-color: #17171f;
  border: 1px solid #3a3a4c;
  border-radius: 10px;
}
frame > label { color: #9c9cb4; font-size: 8.5pt; padding: 0 8px; }
.card { background-color: #21212e; border: 1px solid #3a3a4c; border-radius: 10px; }

separator { background-color: #2c2c3c; min-height: 1px; min-width: 1px; }

/* ── Текстовые поля и журнал ──────────────────────────────────────────── */
textview {
  background-color: #14141c;
  color: #dcdce8;
  border-radius: 7px;
  padding: 5px 7px;
}
/* Поле для хешей — как обычное поле ввода: рамка и заливка */
textview.text-field {
  background-color: #17171f;
  border: 1px solid #3f3f52;
  border-radius: 7px;
  padding: 6px 8px;
}
textview.text-field:focus { border-color: #8b7cf6; }
textview text { background-color: transparent; color: #dcdce8; }
textview:focus { box-shadow: 0 0 0 2px rgba(139, 124, 246, .22); }
textview selection { background-color: #8b7cf6; color: #ffffff; }

/* ── Прокрутка ────────────────────────────────────────────────────────── */
scrollbar { background: transparent; min-width: 12px; }
scrollbar.trough { background: transparent; border: none; }
scrollbar slider {
  background: #3a3a4c;
  border-radius: 6px;
  min-width: 8px;
  min-height: 8px;
  margin: 3px;
  border: none;
}
scrollbar slider:hover { background: #4c4c66; }
scrollbar button {
  background: transparent;
  border: none;
  padding: 0;
}

/* ── Нижняя строка состояния ──────────────────────────────────────────── */
.status-bar {
  background-color: #17171f;
  border-top: 1px solid #14141c;
  padding: 7px 12px;
}
.status-bar label { color: #9c9cb4; font-size: 8.5pt; }

/* ── Выпадающие списки и меню ─────────────────────────────────────────── */
menu {
  background-color: #262634;
  border: 1px solid #3a3a4c;
  border-radius: 8px;
  padding: 4px;
}
menuitem {
  padding: 6px 10px;
  border-radius: 6px;
  color: #e8e8f2;
}
menuitem:hover, menuitem:selected {
  background-color: #8b7cf6;
  color: #ffffff;
}
treeview { background-color: #262634; color: #e8e8f2; }
treeview:selected { background-color: #2f2c52; color: #ffffff; }
popover {
  background-color: #262634;
  border: 1px solid #3a3a4c;
  border-radius: 10px;
  color: #e8e8f2;
}

/* ── Диалоги и подсказки ──────────────────────────────────────────────── */
dialog { background-color: #21212e; color: #e8e8f2; }
messagedialog { background-color: #21212e; }
tooltip {
  background-color: #2f2f40;
  color: #e8e8f2;
  border: 1px solid #4c4c66;
  border-radius: 6px;
  padding: 4px 8px;
}
"""

_applied = False


def apply_theme() -> None:
    """Подключить тему к экрану. Повторные вызовы — no-op."""
    global _applied
    if _applied:
        return
    try:
        screen = Gdk.Screen.get_default()
        if screen is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        _applied = True
    except Exception as exc:  # noqa: BLE001 — кривая тема не должна ломать
        # Приложение, но молча применять «ничего» нельзя: без темы окно
        # выглядит как системное и баги стиля невидимы. Пишем в stderr.
        print(f"qwdtt: тема не применена: {exc}", file=sys.stderr)
