"""Главное окно qWDTT GUI: подключение, VK, профили, журнал."""
from __future__ import annotations

import os
import re
import signal
import sys
import threading
import time
from collections import deque
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")

from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import __version__, paths  # noqa: E402
from .client import ClientSupervisor  # noqa: E402
from .profiles import (LINK_HELP, Profile, ProfileStore, build_link,  # noqa: E402
                       derived_profile, parse_any_link, parse_links)
from .theme import apply_theme  # noqa: E402
from .vkapi import VkAuthError, VkJoiner, VkSession, fetch_all  # noqa: E402
from .vpn import (WG_QUICK, bypass_ips, check_routing,  # noqa: E402
                  interface_exists, prepare_wg_conf, read_dns_servers,
                  wg_down, wg_up)
from .webview import VkTab  # noqa: E402

PAGE_CONNECT = 0
PAGE_VK = 1
PAGE_PROFILES = 2
PAGE_LOG = 3

LOG_TAG_COLORS = {
    "err": "#ff7b8a",
    "warn": "#ffb454",
    "gui": "#9c9cb4",
    "vk": "#6ee7a8",
}

# Постоянный журнал на диске: in-memory буфер теряется при выходе,
# а без него невозможно разобрать, почему сессия оборвалась.
LOG_FILE = paths.LOG_FILE
LOG_FILE_MAX = 512 * 1024          # ротация после 512 КБ
LOG_BUF_MAX = 1500                 # строк в видимом журнале до обрезки
LOG_BUF_KEEP = 500                 # сколько строк оставляем после обрезки
_log_file_lock = threading.Lock()

# Python-стек на фатальных сигналах. Падения GTK/WebKit (SIGSEGV) дают
# только C-стек в coredump — без этого файла непонятно, какой обработчик
# GTK был на стеке в момент сбоя.
CRASH_FILE = paths.DATA_DIR / "crash.log"


def _enable_crash_log() -> None:
    import faulthandler

    try:
        if CRASH_FILE.exists() and CRASH_FILE.stat().st_size > 256 * 1024:
            CRASH_FILE.unlink()
        fh = open(CRASH_FILE, "a", encoding="utf-8", buffering=1)
        paths.restrict(CRASH_FILE)
        faulthandler.enable(file=fh, all_threads=True)
    except (OSError, ValueError):
        pass


# Флаги, значения которых нельзя писать в журнал: пароль VPN, хеши
# звонков VK (по хешу можно зайти в чужой звонок), device-id.
_SECRET_FLAGS = {"-password", "-vk", "-device-id", "-vk-creds-file"}


def _scrub_argv(argv: list[str]) -> str:
    """Строка для журнала: секреты заменены на «…», длинное — обрезано.

    `gui.log` лежит на диске и ротируется, поэтому считаем его враждебным:
    пароль из командной строки в нём оставаться не должен.
    """
    out: list[str] = []
    hide_next = False
    for a in argv:
        if hide_next:
            out.append("…")
            hide_next = False
            continue
        if a in _SECRET_FLAGS:
            out.append(a)
            hide_next = True
            continue
        out.append(a if len(a) < 60 else a[:57] + "…")
    return " ".join(out)


# То же, что _scrub_argv, но для уже написанного журнала: старые версии
# писали команду целиком, и пароли лежат на диске в gui.log(.1).
_SECRET_ARG_RE = re.compile(
    r"(-password|-vk-creds-file|-vk|-device-id)([ \t]+)([^\s]+)")
# Клиент в diag-режиме умеет печатать конфиг целиком, а там приватный ключ.
_PRIVATE_KEY_RE = re.compile(r"(PrivateKey[ \t]*[:=][ \t]*)\S+")
# Клиент печатает device-id отдельной строкой, а это постоянный
# идентификатор машины — ему не место в журнале, который пересылают.
_DEVICE_ID_RE = re.compile(
    r'(?i)(\bdevice[ _-]?id\b)("?\s*[:=]\s*"?)([A-Za-z0-9][A-Za-z0-9_-]{7,})')
# На случай, если протокольная строка с хешем звонка всё же попадёт в лог:
# у TURN_CREDS после хеша ещё base64 с логином/паролем TURN.
_VK_PROTOCOL_RE = re.compile(r"\b(VK_AUTH_REQUIRED|TURN_CREDS)\|[^\s]*")


def _scrub_text(text: str) -> str:
    """Убрать секреты из строки, которая уйдёт в журнал."""
    text = _SECRET_ARG_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}…", text)
    text = _DEVICE_ID_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}…", text)
    text = _VK_PROTOCOL_RE.sub(r"\1|…", text)
    return _PRIVATE_KEY_RE.sub(r"\1…", text)


def _scrub_log_file(path: Path) -> None:
    """Вырезать значения секретных флагов из существующего журнала."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    new = _scrub_text(text)
    if new == text:
        return
    try:
        path.write_text(new, encoding="utf-8")
        path.chmod(0o600)
    except OSError:
        pass


def _persist_log(stamp: str, text: str) -> None:
    """Дописать строку в gui.log (с ротацией). Ошибки файла не должны
    ронять GUI — поэтому весь блок под try/except."""
    try:
        with _log_file_lock:
            if LOG_FILE.exists() and LOG_FILE.stat().st_size > LOG_FILE_MAX:
                rotated = LOG_FILE.with_suffix(".log.1")
                try:
                    rotated.unlink(missing_ok=True)
                    LOG_FILE.replace(rotated)
                    rotated.chmod(0o600)
                except OSError:
                    pass
            with open(LOG_FILE, "a", encoding="utf-8") as fh:
                fh.write(f"{stamp}  {text}\n")
            # Журнал создан open()'ом — он берёт umask (обычно 0644),
            # а в нём бывает диагностическая информация. Сужаем.
            LOG_FILE.chmod(0o600)
    except Exception:  # noqa: BLE001 — журнал не должен ломать приложение
        pass


# ── Вспомогательные виджеты ──────────────────────────────────────────────────

def _log_view() -> tuple[Gtk.TextView, Gtk.TextBuffer, Gtk.ScrolledWindow]:
    view = Gtk.TextView()
    view.set_editable(False)
    view.set_cursor_visible(False)
    view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    try:
        css = Gtk.CssProvider()
        css.load_from_data(b"textview { font-family: Monospace; font-size: 9pt; }")
        view.get_style_context().add_provider(
            css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    except Exception:  # noqa: BLE001
        pass
    buf = view.get_buffer()
    for name, color in LOG_TAG_COLORS.items():
        buf.create_tag(name, foreground=color)
    scrolled = Gtk.ScrolledWindow()
    scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    scrolled.add(view)
    return view, buf, scrolled


def _tab_label(text: str, *icons: str) -> Gtk.Widget:
    """Подпись вкладки: первый найденный в теме значок + текст."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    try:
        theme = Gtk.IconTheme.get_default()
        for icon in icons:
            if theme.has_icon(icon):
                box.pack_start(
                    Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU),
                    False, False, 0)
                break
    except Exception:  # noqa: BLE001 — нет иконки, и ладно
        pass
    box.pack_start(Gtk.Label(label=text), False, False, 0)
    box.show_all()
    return box


def _dim(widget: Gtk.Widget) -> Gtk.Widget:
    """Приглушить подпись: вторичная информация не спорит со значениями."""
    widget.get_style_context().add_class("dim-label")
    return widget


# Состояние подключения → короткая плашка в заголовке и цвет подписи.
_STATE_COLORS = {
    "off": "#9c9cb4",
    "busy": "#ffb454",
    "on": "#3ddc97",
    "err": "#ff6b81",
}


def _state_kind(text: str) -> str:
    """К какой категории относится строка состояния (см. _set_state)."""
    low = text.lower()
    if any(k in low for k in ("ошибк", "не удалось", "не отвечает",
                              "нет ответа", "таймаут", "не выдал",
                              "не выдаёт", "отклон")):
        return "err"
    if any(k in low for k in ("отключено", "не подключено", "остановлен")):
        return "off"
    if any(k in low for k in ("подключено", "активен")):
        return "on"
    return "busy"


def _pill_text(kind: str, text: str) -> str:
    """Короткий текст плашки: в заголовке нет места для длинных строк."""
    low = text.lower()
    if kind == "busy" and any(k in low for k in ("останавл", "выход")):
        return "Останавливаю…"
    if kind == "busy" and any(k in low for k in ("ждём", "ожидан")):
        return "Ожидание…"
    if kind == "err" and any(k in low for k in ("не отвечает", "нет ответа",
                                                "таймаут")):
        return "Нет ответа"
    if kind == "err" and "отклон" in low:
        return "Отказ"
    if kind == "err" and "конфиг" in low:
        return "Нет конфига"
    return {"off": "Отключено", "busy": "Подключение…",
            "on": "Подключено", "err": "Ошибка"}.get(kind, text)


def _error_dialog(parent: Gtk.Window, title: str, text: str) -> None:
    dlg = Gtk.MessageDialog(
        transient_for=parent,
        flags=Gtk.DialogFlags.MODAL,
        message_type=Gtk.MessageType.ERROR,
        buttons=Gtk.ButtonsType.CLOSE,
        text=title,
    )
    dlg.format_secondary_text(text[:4000])
    dlg.run()
    dlg.destroy()


def _info_dialog(parent: Gtk.Window, title: str, text: str) -> None:
    dlg = Gtk.MessageDialog(
        transient_for=parent,
        flags=Gtk.DialogFlags.MODAL,
        message_type=Gtk.MessageType.INFO,
        buttons=Gtk.ButtonsType.OK,
        text=title,
    )
    dlg.format_secondary_text(text[:4000])
    dlg.run()
    dlg.destroy()


# ── Окно ─────────────────────────────────────────────────────────────────────

class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application) -> None:
        apply_theme()               # тема экрана — до создания любых виджетов
        super().__init__(application=app, title="qWDTT — VPN через VK TURN")
        self.set_default_size(1000, 700)
        self.set_icon_name("network-vpn-symbolic")

        paths.ensure_dirs()

        self.store = ProfileStore()
        self.joiner = VkJoiner(session=VkSession.load(paths.VK_SESSION_FILE))
        self.client = ClientSupervisor()

        self._profile: Profile | None = None
        self._connecting = False
        self._stopping = False
        self._user_disconnect = False
        self._connect_gen = 0          # отменяет устаревшие фоновые попытки
        self._wg_conf: Path | None = None
        self._wg_we_up = False
        self._wg_up_started = False
        self._wg_up_gen = 0            # какому подключению принадлежит подъём
        self._pending_wg_conf: Path | None = None
        self._inflight_vk: set[tuple[str, int]] = set()
        self._transport_override = ""  # временный TURN-транспорт (авто-повтор TCP)
        self._transport_retried = False
        self._transport_retrying = False
        self._config_received = False
        self._no_reply_logged = False
        self._config_failed_logged = False
        self._auth_error_logged = False
        self._log_lines: deque[str] = deque(maxlen=500)
        self._form_loading = False
        self._shutting_down = False
        self._speed_running = False

        self._build_ui()
        self._wire_signals()
        self._refresh_profile_combo()
        self._load_active_profile_to_form()

        # Туннель мог остаться от прошлого запуска.
        if interface_exists():
            self._wg_we_up = True
            self._wg_conf = paths.run_dir_for(self.store.active_id) / "wg-turn.conf"
            self.lbl_tunnel.set_text("wg-turn поднят (с прошлого запуска)")
            self._set_state("Туннель активен")
        else:
            self.lbl_tunnel.set_text("wg-turn не поднят")

        self._creds_updater = GLib.timeout_add_seconds(5, self._update_creds_label)
        self.show_all()          # GTK3: без этого виджеты остаются скрытыми
        self.btn_copy_socks.hide()

    # ── Построение UI ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        header = Gtk.HeaderBar()
        # Кнопки окна рисуем сами: в тёмной теме системные titlebutton
        # иногда оказываются тёмными на тёмном фоне и почти не видны.
        header.set_show_close_button(False)
        header.set_title("qWDTT")
        header.set_subtitle("VPN через TURN-звонки VK")
        # Состояние подключения видно с любой вкладки. Фон рисует контейнер
        # (у GtkLabel в GTK3 background не отрисовывается), текст — метка.
        self.pill_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                                spacing=0)
        self.pill_box.get_style_context().add_class("state-pill")
        self.pill_box.set_tooltip_text("Состояние подключения")
        self.pill_state = Gtk.Label(label="Отключено")
        self.pill_state.set_margin_start(2)
        self.pill_state.set_margin_end(2)
        self.pill_box.pack_start(self.pill_state, False, False, 0)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        controls.get_style_context().add_class("window-controls")
        self.btn_min = self._make_window_button(
            "window-minimize-symbolic", "–", "Свернуть", self.iconify)
        self.btn_max = self._make_window_button(
            "window-maximize-symbolic", "□", "Развернуть",
            self._toggle_maximized)
        self.btn_close = self._make_window_button(
            "window-close-symbolic", "×", "Закрыть", self.close)
        self.btn_close.get_style_context().add_class("close")
        for btn in (self.btn_min, self.btn_max, self.btn_close):
            controls.pack_start(btn, False, False, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        right.pack_start(self.pill_box, False, False, 0)
        right.pack_end(controls, False, False, 0)
        header.pack_end(right)
        self.set_titlebar(header)
        self.connect("window-state-event", self._on_window_state_event)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(outer)

        self.notebook = Gtk.Notebook()
        self.notebook.set_scrollable(True)
        outer.pack_start(self.notebook, True, True, 0)

        self.notebook.append_page(
            self._build_connect_page(),
            _tab_label("Подключение", "network-transmit-receive-symbolic",
                       "network-wireless-symbolic"))
        self.vk_tab = VkTab()
        self.notebook.append_page(
            self.vk_tab,
            _tab_label("VK", "avatar-default-symbolic", "im-user-symbolic"))
        self.notebook.append_page(
            self._build_profiles_page(),
            _tab_label("Профили", "view-list-symbolic",
                       "view-sort-ascending-symbolic"))
        self.notebook.append_page(
            self._build_log_page(),
            _tab_label("Журнал", "view-pim-notes-symbolic",
                       "view-conversation-symbolic", "text-x-generic-symbolic"))

        # Нижняя строка состояния
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        bar.set_border_width(6)
        bar.get_style_context().add_class("status-bar")
        self.status_state = Gtk.Label(label="Отключено", xalign=0)
        self.status_state.set_hexpand(True)
        self.status_stats = Gtk.Label(label="")
        bar.pack_start(self.status_state, True, True, 0)
        # Версия внизу: видно, какой релиз реально запущен.
        ver = Gtk.Label(label=f"qWDTT {__version__}")
        ver.get_style_context().add_class("dim-label")
        bar.pack_end(ver, False, False, 0)
        bar.pack_end(self.status_stats, False, False, 0)
        outer.pack_end(bar, False, False, 0)

        self.connect("delete-event", self._on_delete_event)

    @staticmethod
    def _make_window_button(icon_name: str, fallback: str, tooltip: str,
                            callback) -> Gtk.Button:
        """Кнопка окна с явной иконкой; если её нет в теме — символ текстом."""
        btn = Gtk.Button()
        btn.set_relief(Gtk.ReliefStyle.NONE)
        btn.set_focus_on_click(False)
        btn.set_tooltip_text(tooltip)
        btn.connect("clicked", lambda *_: callback())
        MainWindow._set_window_button_icon(btn, icon_name, fallback)
        return btn

    @staticmethod
    def _set_window_button_icon(btn: Gtk.Button, icon_name: str,
                                fallback: str) -> None:
        for child in btn.get_children():
            btn.remove(child)
        theme = Gtk.IconTheme.get_default()
        if theme is not None and theme.has_icon(icon_name):
            btn.add(Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.BUTTON))
        else:
            btn.add(Gtk.Label(label=fallback))
        btn.show_all()

    def _toggle_maximized(self) -> None:
        if self.is_maximized():
            self.unmaximize()
        else:
            self.maximize()

    def _on_window_state_event(self, _widget, event) -> bool:
        if event.changed_mask & Gdk.WindowState.MAXIMIZED:
            if event.new_window_state & Gdk.WindowState.MAXIMIZED:
                self._set_window_button_icon(self.btn_max,
                                             "window-restore-symbolic", "▣")
                self.btn_max.set_tooltip_text("Восстановить")
            else:
                self._set_window_button_icon(self.btn_max,
                                             "window-maximize-symbolic", "□")
                self.btn_max.set_tooltip_text("Развернуть")
        return False

    def _build_connect_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.set_border_width(12)

        grid = Gtk.Grid()
        grid.set_column_spacing(12)
        grid.set_row_spacing(8)
        page.pack_start(grid, False, False, 0)

        # Профиль
        grid.attach(_dim(Gtk.Label(label="Профиль:", xalign=0)), 0, 0, 1, 1)
        self.combo_profile = Gtk.ComboBoxText()
        self.combo_profile.set_hexpand(True)
        self.combo_profile.connect("changed", self._on_profile_combo_changed)
        grid.attach(self.combo_profile, 1, 0, 1, 1)
        btn_profiles = Gtk.Button(label="Профили…")
        btn_profiles.set_tooltip_text("Открыть список ключей")
        btn_profiles.connect("clicked",
                             lambda *_: self.notebook.set_current_page(PAGE_PROFILES))
        grid.attach(btn_profiles, 2, 0, 1, 1)

        # Режим
        grid.attach(_dim(Gtk.Label(label="Режим:", xalign=0)), 0, 1, 1, 1)
        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.radio_vpn = Gtk.RadioButton.new_with_label_from_widget(
            None, "Системный VPN (wg-quick, нужен пароль root)")
        self.radio_socks = Gtk.RadioButton.new_with_label_from_widget(
            self.radio_vpn, "SOCKS5-прокси (без root)")
        self.radio_vpn.connect("toggled", self._on_mode_toggled)
        mode_box.pack_start(self.radio_vpn, False, False, 0)
        mode_box.pack_start(self.radio_socks, False, False, 0)
        grid.attach(mode_box, 1, 1, 2, 1)

        # Кнопка подключения
        self.btn_connect = Gtk.Button(label="Подключить")
        self.btn_connect.get_style_context().add_class("suggested-action")
        self.btn_connect.set_size_request(220, 40)
        self.btn_connect.connect("clicked", self._on_connect_clicked)
        grid.attach(self.btn_connect, 0, 2, 1, 1)

        self.lbl_state = Gtk.Label(label="Готово к подключению", xalign=0)
        self.lbl_state.set_hexpand(True)
        self.lbl_state.set_line_wrap(True)
        grid.attach(self.lbl_state, 1, 2, 2, 1)

        # Статус
        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        page.pack_start(sep, False, False, 0)

        info = Gtk.Grid()
        info.set_column_spacing(12)
        info.set_row_spacing(6)
        page.pack_start(info, False, False, 0)

        info.attach(_dim(Gtk.Label(label="Состояние:", xalign=0)), 0, 0, 1, 1)
        self.lbl_conn_state = Gtk.Label(label="не подключено", xalign=0)
        info.attach(self.lbl_conn_state, 1, 0, 2, 1)

        info.attach(_dim(Gtk.Label(label="Активных:", xalign=0)), 0, 1, 1, 1)
        self.lbl_active = Gtk.Label(label="0", xalign=0)
        info.attach(self.lbl_active, 1, 1, 2, 1)

        info.attach(_dim(Gtk.Label(label="Трафик:", xalign=0)), 0, 2, 1, 1)
        self.lbl_traffic = Gtk.Label(label="↓0.00 МБ / ↑0.00 МБ", xalign=0)
        info.attach(self.lbl_traffic, 1, 2, 2, 1)

        info.attach(_dim(Gtk.Label(label="Туннель:", xalign=0)), 0, 3, 1, 1)
        tunnel_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_tunnel = Gtk.Label(label="—", xalign=0)
        tunnel_box.pack_start(self.lbl_tunnel, True, True, 0)
        self.btn_copy_socks = Gtk.Button(label="Копировать SOCKS5")
        self.btn_copy_socks.set_no_show_all(True)
        self.btn_copy_socks.connect("clicked", self._on_copy_socks)
        tunnel_box.pack_start(self.btn_copy_socks, False, False, 0)
        info.attach(tunnel_box, 1, 3, 2, 1)

        info.attach(_dim(Gtk.Label(label="TURN-creds:", xalign=0)), 0, 4, 1, 1)
        self.lbl_creds = Gtk.Label(label="—", xalign=0)
        info.attach(self.lbl_creds, 1, 4, 2, 1)

        info.attach(_dim(Gtk.Label(label="Скорость:", xalign=0)), 0, 5, 1, 1)
        speed_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_speed = Gtk.Label(label="—", xalign=0)
        # Значение слева (как в остальных строках), кнопка сразу за ним.
        speed_box.pack_start(self.lbl_speed, False, False, 0)
        self.btn_speed = Gtk.Button(label="Проверить")
        self.btn_speed.set_tooltip_text(
            "Замер пинга, скачивания и отдачи через текущий туннель.\n"
            "Тратит ~20 МиБ скачивания и ~4 МиБ отдачи.")
        self.btn_speed.connect("clicked", self._on_speed_clicked)
        speed_box.pack_start(self.btn_speed, False, False, 0)
        info.attach(speed_box, 1, 5, 2, 1)

        # Превью журнала — в карточке, чтобы не сливалось со страницей
        self.view_preview, self.buf_preview, scr_preview = _log_view()
        scr_preview.set_size_request(-1, 190)
        scr_preview.set_shadow_type(Gtk.ShadowType.NONE)
        preview_frame = Gtk.Frame(label="Последние события")
        preview_frame.add(scr_preview)
        page.pack_start(preview_frame, True, True, 0)

        return page

    def _build_profiles_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        page.set_border_width(12)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_size_request(260, -1)

        # Поиск: нужен при десятках ключей — фильтрует по имени и серверу.
        self.entry_search = Gtk.Entry()
        self.entry_search.set_placeholder_text("Поиск ключей…")
        self.entry_search.set_icon_from_icon_name(
            Gtk.EntryIconPosition.PRIMARY, "system-search-symbolic")
        self.entry_search.connect("changed", self._on_search_changed)
        left.pack_start(self.entry_search, False, False, 0)

        self.lbl_count = Gtk.Label(xalign=0)
        self.lbl_count.set_markup("<small>0 ключей</small>")
        self.lbl_count.get_style_context().add_class("dim-label")
        left.pack_start(self.lbl_count, False, False, 0)

        # Главное действие страницы: добавить новые подключения.
        btn_add = Gtk.Button(label="Добавить подключение…")
        btn_add.get_style_context().add_class("suggested-action")
        btn_add.set_tooltip_text(
            "Вставить ключи из бота, целое сообщение или файл с ключами")
        btn_add.connect("clicked", self._on_profile_import)
        left.pack_start(btn_add, False, False, 0)

        # «Новый» и «Удалить» — одна связанная группа, как в GNOME.
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.get_style_context().add_class("linked")
        for label, handler, css in (
                ("Новый", self._on_profile_new, None),
                ("Удалить", self._on_profile_delete, "destructive-action")):
            b = Gtk.Button(label=label)
            if css:
                b.get_style_context().add_class(css)
            b.connect("clicked", handler)
            btn_box.pack_start(b, True, True, 0)
        left.pack_start(btn_box, False, False, 0)

        btn_stale = Gtk.Button(label="Удалить неактивные…")
        btn_stale.set_tooltip_text(
            "Убрать ключи, которыми не пользовались дольше выбранного срока.")
        btn_stale.connect("clicked", self._on_delete_stale)
        left.pack_start(btn_stale, False, False, 0)

        # Список занимает всё оставшееся место: кнопки сверху, у строк —
        # только имя и сервер, чтобы держались при сотнях ключей.
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.connect("row-selected", self._on_profile_row_selected)
        # Фильтр поиска — штатный механизм GtkListBox: строки не пересоздаём
        # на каждую букву (при сотнях ключей это заметная задержка).
        self.listbox.set_filter_func(self._filter_row)
        scrolled.add(self.listbox)
        left.pack_start(scrolled, True, True, 0)
        page.pack_start(left, False, False, 0)

        # Форма
        form_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        form_scroll = Gtk.ScrolledWindow()
        form_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        form_scroll.add(form_box)

        grid = Gtk.Grid()
        grid.set_column_spacing(10)
        grid.set_row_spacing(6)

        # ── Главное действие: вставить ссылку ───────────────────────────────
        link_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_link = Gtk.Entry()
        self.entry_link.set_hexpand(True)
        self.entry_link.set_placeholder_text(
            "Ссылка на звонок VK, wdtt://connect?… или несколько ключей — Enter")
        self.entry_link.connect("activate", self._on_profile_link_apply)
        btn_apply = Gtk.Button(label="Вставить")
        btn_apply.get_style_context().add_class("suggested-action")
        btn_apply.connect("clicked", self._on_profile_link_apply)
        link_box.pack_start(self.entry_link, True, True, 0)
        link_box.pack_start(btn_apply, False, False, 0)
        form_box.pack_start(link_box, False, False, 0)

        lbl_hint = Gtk.Label(xalign=0)
        lbl_hint.set_line_wrap(True)
        lbl_hint.set_markup(
            "<small>Одна ссылка = один профиль. Несколько ключей можно "
            "вставить сразу — через пробел или с новой строки. Сервер, пароль "
            "и настройки берутся из текущего профиля.</small>")
        form_box.pack_start(lbl_hint, False, False, 0)

        form_box.pack_start(grid, False, False, 0)

        def row(r: int, title: str, widget: Gtk.Widget) -> None:
            grid.attach(_dim(Gtk.Label(label=title, xalign=0)), 0, r, 1, 1)
            grid.attach(widget, 1, r, 1, 1)

        self.entry_name = Gtk.Entry()
        row(0, "Название:", self.entry_name)

        self.entry_peer = Gtk.Entry()
        self.entry_peer.set_placeholder_text("host:порт (например node.example.ru:56000)")
        row(1, "Сервер:", self.entry_peer)

        pass_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.entry_password = Gtk.Entry()
        self.entry_password.set_visibility(False)
        self.entry_password.set_hexpand(True)
        chk = Gtk.CheckButton(label="показать")
        chk.connect("toggled",
                    lambda c: self.entry_password.set_visibility(c.get_active()))
        pass_box.pack_start(self.entry_password, True, True, 0)
        pass_box.pack_start(chk, False, False, 0)
        row(2, "Пароль:", pass_box)

        self.view_hashes = Gtk.TextView()
        self.view_hashes.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.view_hashes.set_monospace(True)
        self.view_hashes.get_style_context().add_class("text-field")
        self.view_hashes.set_tooltip_text(
            "Ссылки на звонки VK или голые хеши — через запятую или с новой строки")
        hash_scr = Gtk.ScrolledWindow()
        hash_scr.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        hash_scr.set_size_request(-1, 68)
        hash_scr.add(self.view_hashes)
        row(3, "Хеши VK-звонков:", hash_scr)

        self.chk_auto_call = Gtk.CheckButton(
            label="Создавать звонок VK автоматически (хеши не нужны)")
        self.chk_auto_call.set_tooltip_text(
            "GUI сам создаст звонок через аккаунт VK и будет использовать его "
            "для TURN-кредов. Нужен вход во вкладке VK.")
        self.chk_auto_call.connect("toggled", self._on_auto_call_toggled)
        row(4, "", self.chk_auto_call)

        advanced = Gtk.Grid()
        advanced.set_column_spacing(10)
        advanced.set_row_spacing(6)
        row(5, "Дополнительно:", advanced)

        self.spin_workers = Gtk.SpinButton.new_with_range(1, 64, 1)
        advanced.attach(_dim(Gtk.Label(label="Потоков:", xalign=0)), 0, 0, 1, 1)
        advanced.attach(self.spin_workers, 1, 0, 1, 1)

        self.spin_per_hash = Gtk.SpinButton.new_with_range(1, 10, 1)
        advanced.attach(_dim(Gtk.Label(label="На ссылку:", xalign=0)), 2, 0, 1, 1)
        advanced.attach(self.spin_per_hash, 3, 0, 1, 1)

        self.spin_port = Gtk.SpinButton.new_with_range(1, 65535, 1)
        advanced.attach(_dim(Gtk.Label(label="Лок. порт:", xalign=0)), 0, 1, 1, 1)
        advanced.attach(self.spin_port, 1, 1, 1, 1)

        self.entry_socks = Gtk.Entry()
        self.entry_socks.set_placeholder_text("127.0.0.1:1080")
        advanced.attach(_dim(Gtk.Label(label="SOCKS5:", xalign=0)), 2, 1, 1, 1)
        advanced.attach(self.entry_socks, 3, 1, 1, 1)

        self.combo_obfs = Gtk.ComboBoxText()
        for v, t in (("audio", "audio"), ("video", "video")):
            self.combo_obfs.append(v, t)
        advanced.attach(_dim(Gtk.Label(label="Маскировка:", xalign=0)), 0, 2, 1, 1)
        advanced.attach(self.combo_obfs, 1, 2, 1, 1)

        self.entry_dns = Gtk.Entry()
        self.entry_dns.set_placeholder_text("yandex")
        advanced.attach(_dim(Gtk.Label(label="DNS VK:", xalign=0)), 2, 2, 1, 1)
        advanced.attach(self.entry_dns, 3, 2, 1, 1)

        self.entry_turn_port = Gtk.Entry()
        self.entry_turn_port.set_placeholder_text("пусто = из creds VK")
        advanced.attach(_dim(Gtk.Label(label="Порт TURN:", xalign=0)), 0, 3, 1, 1)
        advanced.attach(self.entry_turn_port, 1, 3, 1, 1)

        self.combo_turn_tp = Gtk.ComboBoxText()
        for v, t in (("", "авто (udp → tcp)"), ("udp", "udp"), ("tcp", "tcp")):
            self.combo_turn_tp.append(v, t)
        self.combo_turn_tp.set_tooltip_text(
            "Транспорт до TURN-релея VK.\n"
            "«авто»: сначала UDP, при DTLS-таймауте один повтор через TCP.\n"
            "TCP помогает при блокировках UDP, но обычно медленнее.")
        advanced.attach(_dim(Gtk.Label(label="Транспорт:", xalign=0)), 2, 3, 1, 1)
        advanced.attach(self.combo_turn_tp, 3, 3, 1, 1)

        self.chk_dns_tunnel = Gtk.CheckButton(label="DNS через туннель")
        self.chk_dns_tunnel.set_tooltip_text(
            "Подменять системный DNS на DNS из конфига сервера (обычно "
            "1.1.1.1). Так DNS-запросы не уходят к провайдеру/роутеру "
            "мимо VPN. Если в локальной сети есть свой DNS с именами "
            "устройств, выключите.")
        advanced.attach(self.chk_dns_tunnel, 0, 4, 4, 1)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for label, handler, css in (
            ("Сохранить", self._on_profile_save, "suggested-action"),
            ("Добавить…", self._on_profile_import, None),
            ("Экспорт ссылки", self._on_profile_export, None),
        ):
            b = Gtk.Button(label=label)
            if css:
                b.get_style_context().add_class(css)
            b.connect("clicked", handler)
            btn_row.pack_start(b, False, False, 0)
        form_box.pack_start(btn_row, False, False, 0)

        page.pack_start(form_scroll, True, True, 0)
        return page

    def _build_log_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.set_border_width(12)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_clear = Gtk.Button(label="Очистить")
        btn_clear.get_style_context().add_class("flat")
        btn_clear.connect("clicked", lambda *_: self._clear_log())
        self.chk_autoscroll = Gtk.CheckButton(label="Автопрокрутка")
        self.chk_autoscroll.set_active(True)
        bar.pack_start(btn_clear, False, False, 0)
        bar.pack_start(self.chk_autoscroll, False, False, 0)
        page.pack_start(bar, False, False, 0)

        self.view_log, self.buf_log, scr = _log_view()
        page.pack_start(scr, True, True, 0)
        return page

    # ── Сигналы ─────────────────────────────────────────────────────────────

    def _wire_signals(self) -> None:
        self.client.connect("line", lambda _c, line: self._append_log(line))
        self.client.connect("stats", self._on_stats)
        self.client.connect("vk-auth", self._on_vk_auth_required)
        self.client.connect("captcha", self._on_captcha_request)
        self.client.connect("anon-disabled", self._on_anon_disabled)
        self.client.connect("config-saved", self._on_config_saved)
        self.client.connect("no-reply", self._on_no_reply)
        self.client.connect("config-failed", self._on_config_failed)
        self.client.connect("auth-error", self._on_auth_error)
        self.client.connect("exited", self._on_client_exited)
        self.vk_tab.connect("session-changed", self._on_session_changed)
        self.vk_tab.connect("config-link", self._on_config_link)
        self.vk_tab.connect("log", self._append_log)

    # ── Журнал ──────────────────────────────────────────────────────────────

    def _append_log(self, text: str) -> bool:
        text = _scrub_text(str(text))   # секреты не должны жить в журнале
        if len(text) > 2000:
            text = text[:2000] + " …"
        stamp = time.strftime("%H:%M:%S")
        self._log_lines.append(f"{stamp}  {text}")
        _persist_log(stamp, text)

        tag = None
        low = text.lower()
        if any(s in low for s in ("ошибк", "error", "failed", "panic", "fatal")):
            tag = "err"
        elif "warn" in low or "предупрежд" in low:
            tag = "warn"
        elif text.startswith("[GUI]"):
            tag = "gui"
        elif "[КАПЧА]" in text or "[VK Auth]" in text or "[VK" in text:
            tag = "vk"

        line = f"{stamp}  {text}\n"
        end = self.buf_log.get_end_iter()
        if tag:
            self.buf_log.insert_with_tags_by_name(end, line, tag)
        else:
            self.buf_log.insert(end, line)
        self._trim_log_buffer()
        if self.chk_autoscroll.get_active():
            try:
                self.view_log.scroll_to_iter(self.buf_log.get_end_iter(),
                                             0.0, False, 0.0, 1.0)
            except Exception:  # noqa: BLE001
                pass

        preview = "".join(f"{l}\n" for l in list(self._log_lines)[-15:])
        self.buf_preview.set_text(preview)
        return False

    def _trim_log_buffer(self) -> None:
        """Не давать TextBuffer расти без границ.

        Сессия живёт часами, а строки журнала тут бывают длинными: без
        обрезки виджет съедает память и тормозит прокрутку.
        """
        try:
            total = self.buf_log.get_line_count()
            if total <= LOG_BUF_MAX:
                return
            start = self.buf_log.get_iter_at_line(total - LOG_BUF_KEEP)
            end = self.buf_log.get_end_iter()
            self.buf_log.delete(start, end)
        except Exception:  # noqa: BLE001 — обрезка не должна ломать журнал
            pass

    def _clear_log(self) -> None:
        self.buf_log.set_text("")
        self._log_lines.clear()
        self.buf_preview.set_text("")

    # ── Состояние / статистика ──────────────────────────────────────────────

    def _set_state(self, text: str) -> None:
        self.lbl_state.set_text(text)
        self.status_state.set_text(text)
        kind = _state_kind(text)
        # Цвет и плашка в заголовке: состояние читается с любой вкладки.
        self.lbl_conn_state.set_markup(
            f'<span foreground="{_STATE_COLORS[kind]}">'
            f"{GLib.markup_escape_text(text)}</span>")
        ctx = self.pill_box.get_style_context()
        for cls in ("state-on", "state-busy", "state-err"):
            ctx.remove_class(cls)
        if kind != "off":
            ctx.add_class(f"state-{kind}")
        self.pill_state.set_text(_pill_text(kind, text))

    def _set_connect_mode(self, connected: bool) -> None:
        """Кнопка главного действия: «Подключить» — акцентная,
        «Отключить» — красная (действие останавливает туннель)."""
        ctx = self.btn_connect.get_style_context()
        ctx.remove_class("suggested-action")
        ctx.remove_class("destructive-action")
        ctx.add_class("destructive-action" if connected else "suggested-action")
        self.btn_connect.set_label("Отключить" if connected else "Подключить")

    def _on_stats(self, _client, data: dict) -> None:
        self.lbl_active.set_text(str(data["active"]))
        traffic = f"↓{data['down']:.2f} МБ / ↑{data['up']:.2f} МБ"
        self.lbl_traffic.set_text(traffic)
        self.status_stats.set_text(f"активных: {data['active']}  {traffic}")

    def _update_creds_label(self) -> bool:
        lines = self.joiner.status_lines()
        self.lbl_creds.set_text("  |  ".join(lines) if lines else "—")
        return True

    # ── Профили: combo / форма ──────────────────────────────────────────────

    def _refresh_profile_combo(self) -> None:
        """Перестроить выпадающий список. Гасит «changed»: иначе выборка
        запускает полную перестройку формы и списка прямо внутри
        remove_all()/append() — GTK падает (SIGSEGV)."""
        was = self._form_loading
        self._form_loading = True
        try:
            self.combo_profile.remove_all()
            for p in self.store.profiles:
                self.combo_profile.append(p.id, p.name)
            if self.store.active_id:
                self.combo_profile.set_active_id(self.store.active_id)
        finally:
            self._form_loading = was

    def _on_profile_combo_changed(self, combo: Gtk.ComboBoxText) -> None:
        pid = combo.get_active_id()
        if not pid or self._form_loading:
            return
        if pid != self.store.active_id:
            self.store.active_id = pid
            self.store.save()
        profile = self.store.active
        if profile:
            self._load_form(profile)
        # Список НЕ перестраиваем: мы можем быть внутри его row-selected.
        self._select_listbox_row()

    def _row_for(self, profile_id: str | None) -> Gtk.ListBoxRow | None:
        for row in self.listbox.get_children():
            if getattr(row, "profile_id", None) == profile_id:
                return row
        return None

    def _select_listbox_row(self) -> None:
        """Подвинуть выделение в списке, не трогая строки."""
        row = self._row_for(self.store.active_id)
        if row is None or self.listbox.get_selected_row() is row:
            return
        was = self._form_loading
        self._form_loading = True
        try:
            self.listbox.select_row(row)
        finally:
            self._form_loading = was

    def _on_search_changed(self, *_args) -> None:
        """Фильтр списка по имени/серверу.

        Строки НЕ пересоздаём: меняем только предикат штатного фильтра
        GtkListBox, иначе на каждой букве при сотнях ключей GTK разбирал
        бы и собирал бы строки заново.
        """
        self._apply_search_filter()

    def _filter_row(self, row) -> bool:
        """Предикат фильтра GtkListBox. Только читает — трогать список
        из него нельзя (правило против SIGSEGV)."""
        pid = getattr(row, "profile_id", None)
        if pid is None:
            return True            # заглушка «ключей нет» — показываем всегда
        profile = self.store.get(pid)
        return bool(profile) and self._matches_search(profile)

    def _apply_search_filter(self) -> None:
        """Переоценить видимость строк и обновить счётчик."""
        try:
            self.listbox.invalidate_filter()
        except Exception:  # noqa: BLE001 — фильтр не должен ломать страницу
            pass
        self._update_count_label()

    def _update_count_label(self) -> None:
        total = len(self.store.profiles)
        shown = sum(1 for p in self.store.profiles if self._matches_search(p))
        if shown == total:
            text = f"<small>{total} ключей</small>"
        else:
            text = f"<small>показано {shown} из {total}</small>"
        self.lbl_count.set_markup(text)

    def _matches_search(self, p: Profile) -> bool:
        needle = (self.entry_search.get_text() or "").strip().lower()
        if not needle:
            return True
        hay = f"{p.name} {p.peer}".lower()
        return needle in hay

    def _refresh_listbox(self) -> None:
        """Полная перестройка строк. Вызывать ТОЛЬКО извне обработчиков
        listbox (сохранение/создание/удаление/импорт/поиск)."""
        was = self._form_loading
        self._form_loading = True
        try:
            for child in self.listbox.get_children():
                self.listbox.remove(child)
            for p in self.store.profiles:
                # Строку строим для каждого ключа, а не только для
                # подходящих под поиск: иначе поиск пришлось бы делать
                # перестройкой всего списка на каждое нажатие клавиши.
                row = Gtk.ListBoxRow()
                row.profile_id = p.id  # type: ignore[attr-defined]
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
                name = Gtk.Label(label=p.name, xalign=0)
                name.set_ellipsize(Pango.EllipsizeMode.END)
                name.set_margin_start(8)
                name.set_margin_end(8)
                name.set_margin_top(6)
                box.pack_start(name, False, False, 0)
                sub = Gtk.Label(xalign=0)
                sub.set_markup(f"<small>{GLib.markup_escape_text(p.peer or '—')}</small>")
                sub.set_margin_start(8)
                sub.set_margin_end(8)
                sub.set_margin_bottom(6)
                box.pack_start(sub, False, False, 0)
                row.add(box)
                self.listbox.add(row)
            if not self.store.profiles:
                # Пустое состояние: без подсказки список выглядел бы
                # как поломка, а не как «ещё ничего не добавлено».
                empty = Gtk.ListBoxRow()
                empty.profile_id = None  # type: ignore[attr-defined]
                empty.set_selectable(False)
                empty.set_activatable(False)
                hint = Gtk.Label(label="Пока нет ключей —\n"
                                       "вставите ссылку в поле справа")
                hint.set_justify(Gtk.Justification.CENTER)
                hint.set_margin_top(24)
                hint.set_margin_bottom(24)
                hint.get_style_context().add_class("dim-label")
                empty.add(hint)
                self.listbox.add(empty)
            self.listbox.show_all()
            # show_all() показал бы и те строки, что убраны поиском.
            self._apply_search_filter()
            row = self._row_for(self.store.active_id)
            if row is not None:
                self.listbox.select_row(row)
        finally:
            self._form_loading = was

    def _on_profile_row_selected(self, _listbox, row) -> None:
        if row is None or self._form_loading:
            return
        pid = getattr(row, "profile_id", None)
        profile = self.store.get(pid) if pid else None
        if not profile:
            return
        if profile.id != self.store.active_id:
            self.store.active_id = profile.id
            self.store.save()
        if self.combo_profile.get_active_id() != profile.id:
            was = self._form_loading
            self._form_loading = True
            try:
                self.combo_profile.set_active_id(profile.id)
            finally:
                self._form_loading = was
        # Список НЕ перестраиваем: мы внутри row-selected этой же строки.
        self._load_form(profile)

    def _load_active_profile_to_form(self) -> None:
        profile = self.store.active
        if profile:
            self._load_form(profile)
        if self._row_for(self.store.active_id) is None:
            self._refresh_listbox()
        else:
            self._select_listbox_row()

    def _load_form(self, p: Profile) -> None:
        was = self._form_loading
        self._form_loading = True
        try:
            self.entry_name.set_text(p.name)
            self.entry_peer.set_text(p.peer)
            self.entry_password.set_text(p.password)
            self.view_hashes.get_buffer().set_text(p.hashes)
            self.chk_auto_call.set_active(p.auto_call)
            self.view_hashes.set_sensitive(not p.auto_call)
            self.spin_workers.set_value(p.workers)
            self.spin_per_hash.set_value(p.account_per_hash)
            self.spin_port.set_value(p.listen_port)
            self.entry_socks.set_text(p.socks_addr)
            self.combo_obfs.set_active_id(
                p.obfs if p.obfs in ("audio", "video") else "audio")
            self.entry_dns.set_text(p.go_dns)
            self.entry_turn_port.set_text(p.turn_port)
            self.combo_turn_tp.set_active_id(p.turn_transport or "")
            self.chk_dns_tunnel.set_active(p.dns_tunnel)
            self.radio_vpn.set_active(p.mode != "socks")
            self.radio_socks.set_active(p.mode == "socks")
        finally:
            # Ошибка в одном виджете не должна навсегда «замораживать»
            # обработчики changed/row-selected.
            self._form_loading = was

    def _form_to_profile(self, p: Profile) -> Profile:
        p.name = self.entry_name.get_text().strip() or "Без имени"
        p.peer = self.entry_peer.get_text().strip()
        p.password = self.entry_password.get_text()
        buf = self.view_hashes.get_buffer()
        p.hashes = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
        p.auto_call = self.chk_auto_call.get_active()
        p.workers = int(self.spin_workers.get_value())
        p.account_per_hash = int(self.spin_per_hash.get_value())
        p.listen_port = int(self.spin_port.get_value())
        p.socks_addr = self.entry_socks.get_text().strip() or "127.0.0.1:1080"
        p.obfs = self.combo_obfs.get_active_id() or "audio"
        p.go_dns = self.entry_dns.get_text().strip() or "yandex"
        p.turn_port = self.entry_turn_port.get_text().strip()
        p.turn_transport = self.combo_turn_tp.get_active_id() or ""
        p.dns_tunnel = self.chk_dns_tunnel.get_active()
        p.mode = "socks" if self.radio_socks.get_active() else "vpn"
        return p

    def _current_profile(self) -> Profile | None:
        p = self.store.active
        if p is None:
            return None
        return self._form_to_profile(p)

    def _on_mode_toggled(self, *_args) -> None:
        if self._form_loading:
            return
        p = self.store.active
        if p is None:
            return
        p.mode = "socks" if self.radio_socks.get_active() else "vpn"
        self.store.save()

    def _on_auto_call_toggled(self, _chk: Gtk.CheckButton) -> None:
        """Автозвонок заменяет хеши — поле ввода приглушаем, не стирая."""
        if self._form_loading:
            return
        self.view_hashes.set_sensitive(not self.chk_auto_call.get_active())

    # ── Кнопки профилей ─────────────────────────────────────────────────────

    def _on_profile_new(self, *_args) -> None:
        # Сервер/пароль/настройки переносим от текущего профиля:
        # новый «ключ» должен отличаться только хешем звонка.
        p = derived_profile(self.store.active, f"Профиль {len(self.store.profiles) + 1}")
        self.store.add(p)
        self._refresh_profile_combo()
        self._refresh_listbox()
        self._load_form(p)
        self.entry_link.grab_focus()

    def _on_profile_delete(self, *_args) -> None:
        p = self.store.active
        if p is None:
            return
        dlg = Gtk.MessageDialog(
            transient_for=self, flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.YES_NO,
            text=f"Удалить профиль «{p.name}»?")
        resp = dlg.run()
        dlg.destroy()
        if resp != Gtk.ResponseType.YES:
            return
        if self._profile is p and self.client.is_running:
            # Иначе forceFinish оборвёт TURN-креды живого подключения.
            _error_dialog(self, "Профиль подключён",
                          "Сначала отключитесь, затем удаляйте профиль.")
            return
        call_id = p.auto_call_id
        call_hash = p.auto_call_hash
        p.auto_call_id = ""
        p.auto_call_hash = ""
        self.store.remove(p.id)
        self._finish_call_async(call_id, p.name, call_hash)
        self._refresh_profile_combo()
        self._refresh_listbox()
        self._load_active_profile_to_form()

    def _on_delete_stale(self, *_args) -> None:
        """Удалить ключи, которыми не пользовались. Один диалог на всё."""
        if len(self.store.profiles) <= 1:
            _info_dialog(self, "Неактивные ключи",
                         "Нечего удалять — всего один ключ.")
            return
        dlg = Gtk.Dialog(title="Удалить неактивные ключи",
                         transient_for=self, flags=Gtk.DialogFlags.MODAL)
        # add_buttons принимает пары «текст, id» — иначе TypeError.
        dlg.add_buttons("Отмена", Gtk.ResponseType.CANCEL,
                        "Удалить", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(8)
        box.set_border_width(10)
        box.pack_start(Gtk.Label(
            label="Какие ключи считать неактивными?", xalign=0),
            False, False, 0)
        combo = Gtk.ComboBoxText()
        for key, title in (
            ("never", "Никогда не подключались"),
            ("7", "Не использовались больше 7 дней"),
            ("30", "Не использовались больше 30 дней"),
            ("90", "Не использовались больше 90 дней"),
        ):
            combo.append(key, title)
        combo.set_active(0)
        box.pack_start(combo, False, False, 0)
        preview = Gtk.Label(xalign=0)
        preview.set_line_wrap(True)
        box.pack_start(preview, False, False, 0)

        now = time.time()

        def cutoff() -> float:
            key = combo.get_active_id() or "never"
            return 0.0 if key == "never" else now - int(key) * 86400

        def candidates() -> list[Profile]:
            lim = cutoff()
            connected = (self._profile.id
                         if self.client.is_running and self._profile else "")
            return [p for p in self.store.profiles
                    if p.id not in (self.store.active_id, connected)
                    and p.last_used < lim]

        def update_preview(*_a) -> bool:
            victims = candidates()
            names = ", ".join(f"«{p.name}»" for p in victims[:6])
            if len(victims) > 6:
                names += f" и ещё {len(victims) - 6}"
            preview.set_text(
                f"Будет удалено: {len(victims)}\n{names}" if victims
                else "Подходящих ключей нет.")
            return False

        combo.connect("changed", update_preview)
        update_preview()
        dlg.show_all()
        resp = dlg.run()
        dlg.destroy()
        if resp != Gtk.ResponseType.OK:
            return
        victims = candidates()
        if not victims:
            return
        confirm = Gtk.MessageDialog(
            transient_for=self, flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.YES_NO,
            text=f"Удалить {len(victims)} неактивных ключей?")
        ok = confirm.run() == Gtk.ResponseType.YES
        confirm.destroy()
        if not ok:
            return
        for p in victims:
            call_id = p.auto_call_id
            call_hash = p.auto_call_hash
            p.auto_call_id = ""
            p.auto_call_hash = ""
            self.store.remove(p.id)
            self._finish_call_async(call_id, p.name, call_hash)
        self._refresh_profile_combo()
        self._refresh_listbox()
        self._load_active_profile_to_form()
        self._append_log(f"[GUI] Удалено неактивных ключей: {len(victims)}")

    def _finish_call_async(self, call_id: str, name: str = "",
                           call_hash: str = "") -> None:
        """Завершить автозвонок в фоне: сеть не должна блокировать GTK."""
        call_id = (call_id or "").strip()
        if not call_id:
            return

        def work() -> None:
            try:
                self.joiner.session = (self.vk_tab.get_session()
                                       or self.joiner.session)
                self.joiner.finish_call(call_id)
                if call_hash:
                    # Кеш кредов завершённого звонка больше не нужен.
                    self.joiner.invalidate(call_hash)
                GLib.idle_add(self._append_log,
                              f"[GUI] Автозвонок профиля «{name}» завершён")
            except Exception as exc:  # noqa: BLE001 — профиль уже удалён
                GLib.idle_add(self._append_log,
                              f"[GUI] не завершить автозвонок: {exc}")

        threading.Thread(target=work, daemon=True).start()

    def _on_profile_save(self, *_args) -> None:
        base = self.store.active
        was_auto = base.auto_call if base is not None else False
        p = self._current_profile()
        if p is None:
            return
        if not p.peer:
            _error_dialog(self, "Нет адреса сервера", "Укажите адрес сервера: host:порт.")
            return
        if (self._profile is p and self.client.is_running
                and p.auto_call != was_auto):
            # Переключение режима на живом профиле либо оборвёт звонок,
            # либо оставит его без учёта до следующего сохранения.
            p.auto_call = was_auto
            self._form_loading = True
            self.chk_auto_call.set_active(was_auto)
            self.view_hashes.set_sensitive(not was_auto)
            self._form_loading = False
            _error_dialog(self, "Профиль подключён",
                          "Режим звонка нельзя менять во время подключения. "
                          "Сначала отключитесь.")
            return
        call_id = ""
        call_hash = ""
        if not p.auto_call and (p.auto_call_hash or p.auto_call_id):
            call_id = p.auto_call_id
            call_hash = p.auto_call_hash
            p.auto_call_id = ""
            p.auto_call_hash = ""
        self.store.update(p)
        self._refresh_profile_combo()
        self._refresh_listbox()
        self._finish_call_async(call_id, p.name, call_hash)
        self._append_log(f"[GUI] Профиль «{p.name}» сохранён")

    def _on_profile_import(self, *_args) -> None:
        """Диалог «Добавить подключение»: вставка ключей, файл, живой счётчик.

        Открывается кнопкой «Добавить подключение…» (список ключей) и
        кнопкой «Добавить…» в форме. Пока пользователь печатает, внизу
        видно, сколько ключей уже распознано.
        """
        dlg = Gtk.Dialog(title="Добавить подключение", transient_for=self,
                         flags=Gtk.DialogFlags.MODAL)
        # add_buttons принимает пары «текст, id» — иначе TypeError.
        dlg.add_buttons("Из файла…", Gtk.ResponseType.APPLY,
                        "Отмена", Gtk.ResponseType.CANCEL,
                        "Добавить", Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        # «Добавить» — основное действие, подсвечиваем акцентом.
        ok_btn = dlg.get_widget_for_response(Gtk.ResponseType.OK)
        if ok_btn is not None:
            ok_btn.get_style_context().add_class("suggested-action")
        box = dlg.get_content_area()
        box.set_spacing(8)
        box.set_border_width(10)

        hint = Gtk.Label(xalign=0)
        hint.set_line_wrap(True)
        hint.set_markup(
            "<small>Одна ссылка — один ключ. Подходит целое сообщение бота, "
            "несколько ключей сразу (пробел, перенос или <tt>;</tt>), "
            "ссылка на звонок VK либо голый хеш.</small>")
        box.pack_start(hint, False, False, 0)

        view = Gtk.TextView()
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_monospace(True)
        view.get_style_context().add_class("text-field")
        scr = Gtk.ScrolledWindow()
        scr.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scr.set_size_request(560, 180)
        scr.add(view)
        box.pack_start(scr, False, False, 0)

        preview = Gtk.Label(xalign=0)
        preview.set_line_wrap(True)
        box.pack_start(preview, False, False, 0)

        buf = view.get_buffer()

        def buf_text() -> str:
            start, end = buf.get_bounds()
            return buf.get_text(start, end, True)

        def update_preview(*_a) -> None:
            """Живой счётчик: сколько ключей получится добавить."""
            text = buf_text()
            if not text.strip():
                preview.set_markup(
                    "<small>Вставьте ключ — здесь сразу будет видно, "
                    "сколько подключений распознано.</small>")
                return
            profiles, errors = parse_links(text, self.store.active)
            if not profiles:
                msg = errors[0] if errors else "не разобрано"
                preview.set_markup(
                    f'<span foreground="#ff6b81"><small>'
                    f"{GLib.markup_escape_text(msg)}</small></span>")
                return
            names = ", ".join(f"«{p.name}»" for p in profiles[:3])
            if len(profiles) > 3:
                names += f" и ещё {len(profiles) - 3}"
            tail = ""
            if errors:
                tail = (f' · <span foreground="#ffb454"><small>не разобрано: '
                        f"{len(errors)}</small></span>")
            preview.set_markup(
                f'<span foreground="#3ddc97"><small>Распознано: '
                f"{len(profiles)}</small></span> — "
                f"{GLib.markup_escape_text(names)}{tail}")

        buf.connect("changed", update_preview)
        update_preview()

        dlg.show_all()
        while True:
            resp = dlg.run()
            if resp != Gtk.ResponseType.APPLY:
                break
            self._load_keys_file(view)   # «Из файла…» — и снова к вставке
        text = buf_text()
        dlg.destroy()
        if resp != Gtk.ResponseType.OK:
            return
        profiles, errors = parse_links(text, self.store.active)
        if not profiles:
            _error_dialog(self, "Ничего не разобрано",
                          "\n".join(errors) or LINK_HELP)
            return
        added = self._adopt_profiles(profiles)
        for p in profiles:
            self._append_log(f"[GUI] Добавлено подключение «{p.name}»")
        if errors:
            for e in errors[:5]:
                self._append_log(f"[GUI] пропущено: {e}")
        _info_dialog(
            self, "Добавлено",
            f"Новых подключений: {added} из {len(profiles)} распознанных"
            + (f"\nНе разобрано ссылок: {len(errors)}" if errors else ""))

    def _load_keys_file(self, view: Gtk.TextView) -> None:
        """Прочитать файл с ключами (.txt) в поле вставки диалога."""
        fc = Gtk.FileChooserDialog(title="Файл с ключами", parent=self,
                                   action=Gtk.FileChooserAction.OPEN)
        fc.add_buttons("Отмена", Gtk.ResponseType.CANCEL,
                       "Открыть", Gtk.ResponseType.OK)
        for name, pattern in (("Текстовые файлы (*.txt, *.md)", "*.txt"),
                              ("Markdown (*.md)", "*.md")):
            filt = Gtk.FileFilter()
            filt.set_name(name)
            filt.add_pattern(pattern)
            fc.add_filter(filt)
        any_filt = Gtk.FileFilter()
        any_filt.set_name("Любой файл")
        fc.add_filter(any_filt)
        if fc.run() == Gtk.ResponseType.OK:
            path = fc.get_filename()
            try:
                data = Path(path).read_text(encoding="utf-8",
                                            errors="replace")
            except OSError as exc:
                _error_dialog(self, "Не прочитать файл", str(exc))
            else:
                # Ограничение на случай случайного выбора большого файла.
                view.get_buffer().set_text(data[:500_000])
        fc.destroy()

    def _adopt_profile(self, profile: Profile) -> Profile:
        """Добавить один профиль (обёртка над пачкой, см. _adopt_profiles)."""
        self._adopt_profiles([profile])
        if not profile.peer or not profile.password:
            return profile
        for p in self.store.profiles:
            if p.peer == profile.peer and p.password == profile.password:
                return p
        return profile

    def _adopt_profiles(self, profiles: list[Profile]) -> int:
        """Добавить пачку профилей с одним обновлением списка.

        Дедупликация по паре «адрес + пароль», а не по хешам VK: два разных
        VPN-ключа часто дают одни и те же хеши звонков, но разные пароли и
        серверы — склеивать их нельзя. Повторная вставка той же ссылки
        дубликатов не плодит, а новые хеши добавляются к своему ключу.

        Важно для большого количества ключей: список и combo перестраиваются
        один раз на всю пачку, а не на каждый профиль.
        """
        added = 0
        for profile in profiles:
            target = None
            if profile.peer and profile.password:
                for p in self.store.profiles:
                    if p.peer == profile.peer and p.password == profile.password:
                        target = p
                        break
            if target is None:
                self.store.add(profile)
                added += 1
                continue
            # Обновляем только то, что пришло именно из ссылки: остальные
            # поля профиля-ссылки унаследованы от активного профиля, и
            # перезаписывать ими настройки найденного ключа нельзя.
            given = getattr(profile, "_from_link", set())
            for f in ("workers", "listen_port", "mode", "socks_addr",
                      "account_per_hash", "obfs", "go_dns",
                      "turn_port", "turn_transport", "dns_tunnel",
                      "diag_key"):
                if f in given:
                    setattr(target, f, getattr(profile, f))
            if profile.name and "name" in given:
                target.name = profile.name
            target.hashes = ",".join(dict.fromkeys(
                target.hash_list() + profile.hash_list()))
            self.store.update(target)
        self._refresh_profile_combo()
        self._refresh_listbox()
        active = self.store.active
        if active is not None:
            self._load_form(active)
        return added

    def _on_profile_link_apply(self, *_args) -> None:
        text = self.entry_link.get_text().strip()
        if not text:
            _error_dialog(self, "Пустая ссылка",
                          "Вставьте ссылку на звонок VK, wdtt://… или qwdtt://config?…")
            return
        profiles, errors = parse_links(text, self.store.active)
        if not profiles:
            _error_dialog(self, "Не разобрана ссылка",
                          "\n".join(errors) or LINK_HELP)
            return
        added = self._adopt_profiles(profiles)
        self.entry_link.set_text("")
        names = ", ".join(f"«{p.name}»" for p in profiles[:3])
        if len(profiles) > 3:
            names += f" и ещё {len(profiles) - 3}"
        mark = f"новых: {added}" if added else "все уже были — обновлены"
        self._append_log(f"[GUI] Профили {names}: {mark}")
        for e in errors[:5]:
            self._append_log(f"[GUI] пропущено: {e}")
        self.notebook.set_current_page(PAGE_PROFILES)

    def _on_profile_export(self, *_args) -> None:
        p = self._current_profile()
        if p is None:
            return
        if not p.peer:
            _error_dialog(self, "Нет адреса сервера", "Сначала заполните адрес сервера.")
            return
        link = build_link(p)
        clipboard = Gdk.Display.get_default().get_clipboard()  # type: ignore[union-attr]
        try:
            clipboard.set_text(link, -1)
            copied = "Ссылка скопирована в буфер обмена."
        except Exception:  # noqa: BLE001
            copied = "Скопируйте ссылку вручную."
        _info_dialog(self, "Ссылка профиля", f"{link}\n\n{copied}")

    # ── VK ──────────────────────────────────────────────────────────────────

    def _on_session_changed(self, _tab, has_session: bool) -> None:
        self.joiner.session = self.vk_tab.get_session()
        self.joiner.reset_auth()
        if has_session:
            self._append_log("[GUI] Сессия VK сохранена")
        self._update_creds_label()

    def _on_config_link(self, _tab, uri: str) -> None:
        profile, err = parse_any_link(uri, self.store.active)
        if profile is None:
            _error_dialog(self, "Ссылка не разобрана", err)
            return
        dlg = Gtk.MessageDialog(
            transient_for=self, flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.YES_NO,
            text=f"Импортировать профиль «{profile.name}» ({profile.peer})?")
        resp = dlg.run()
        dlg.destroy()
        if resp == Gtk.ResponseType.YES:
            self._adopt_profile(profile)
            self.notebook.set_current_page(PAGE_PROFILES)

    def _ensure_vk_session(self) -> bool:
        session = self.vk_tab.get_session()
        if session is None or session.is_empty:
            _info_dialog(
                self, "Нужен вход в VK",
                "Без аккаунта VK нельзя получить TURN-креды.\n\n"
                "Откройте вкладку VK, войдите в аккаунт и нажмите "
                "«Сохранить сессию».")
            self.notebook.set_current_page(PAGE_VK)
            return False
        if not session.logged_in:
            dlg = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.QUESTION,
                buttons=Gtk.ButtonsType.YES_NO,
                text="Похоже, вход в VK не выполнен")
            dlg.format_secondary_text(
                "Среди кук нет remixsid — токен VK вряд ли получится.\n"
                "Всё равно подключить?")
            resp = dlg.run()
            dlg.destroy()
            if resp != Gtk.ResponseType.YES:
                self.notebook.set_current_page(PAGE_VK)
                return False
        self.joiner.session = session
        return True

    # ── Подключение ─────────────────────────────────────────────────────────

    def _on_connect_clicked(self, *_args) -> None:
        if self._connecting or self.client.is_running or self._stopping:
            self._disconnect()
        else:
            self._connect()

    def _connect(self, auto_retry: bool = False) -> None:
        profile = (self._profile if auto_retry and self._profile is not None
                   else self._current_profile())
        if profile is None:
            _error_dialog(self, "Нет профиля", "Создайте профиль во вкладке «Профили».")
            return
        if not profile.peer or not profile.password:
            _error_dialog(self, "Профиль неполный",
                          "Нужны адрес сервера и пароль подключения.")
            self.notebook.set_current_page(PAGE_PROFILES)
            return
        if not profile.hash_list() and not profile.auto_call:
            _error_dialog(self, "Нет звонка VK",
                          "Укажите хотя бы один хеш VK-звонка или включите "
                          "«Создавать звонок VK автоматически».")
            self.notebook.set_current_page(PAGE_PROFILES)
            return
        if not paths.CLIENT_BIN.exists():
            _error_dialog(self, "Клиент не найден",
                          f"Не найден бинарник {paths.CLIENT_BIN}.\n"
                          "Соберите его или укажите переменную QWDTT_CLIENT.")
            return
        if profile.mode == "vpn" and not os.path.exists(WG_QUICK):
            _error_dialog(self, "Нет wg-quick",
                          "Для системного VPN нужен пакет wireguard-tools. "
                          "Либо переключитесь на SOCKS5.")
            return
        if not self._ensure_vk_session():
            return

        if not auto_retry:
            self._transport_retried = False
            self._transport_override = ""
        self._transport_retrying = auto_retry
        transport = self._transport_override or profile.turn_transport
        self._profile = profile
        self._connecting = True
        self._stopping = False
        self._user_disconnect = False
        self._config_received = False
        self._no_reply_logged = False
        self._config_failed_logged = False
        self._auth_error_logged = False
        # Не сбрасываем _wg_up_started: если прошлый wg-quick ещё ждёт
        # пароль, новый запуск должен встать в очередь, а не стартовать
        # параллельно на том же интерфейсе.
        self._connect_gen += 1
        gen = self._connect_gen
        self.btn_connect.set_sensitive(False)
        self._set_state("Получение TURN-creds…")
        self._append_log(f"[GUI] Подключение: {profile.name} ({profile.peer}), "
                         f"режим {profile.mode}")
        if transport == "tcp":
            if auto_retry:
                self._append_log(
                    "[GUI] Повтор с TURN через TCP: он надёжнее при "
                    "блокировках UDP, но обычно медленнее.")
            else:
                self._append_log(
                    "[GUI] TURN через TCP: надёжнее при блокировках, но "
                    "обычно медленнее UDP. Если скорость низкая, выберите "
                    "«авто (udp → tcp)» или «udp».")
        elif not transport:
            self._append_log(
                "[GUI] TURN-транспорт: авто (UDP; при таймауте DTLS — "
                "один повтор через TCP).")
        hash_count = 1 if profile.auto_call else len(profile.hash_list())
        if hash_count:
            effective = min(profile.workers,
                            profile.account_per_hash * hash_count)
            if effective < profile.workers:
                self._append_log(
                    f"[GUI] Потоков: запрошено {profile.workers}, будет "
                    f"{effective} — в режиме аккаунта VK не больше "
                    f"{profile.account_per_hash} на одну ссылку.")
        threading.Thread(target=self._prefetch_worker,
                         args=(profile, gen, transport), daemon=True).start()

    def _prefetch_worker(self, profile: Profile, gen: int,
                         transport: str = "") -> None:
        hashes = profile.hash_list()
        try:
            self.joiner.session = self.vk_tab.get_session() or self.joiner.session
            if profile.auto_call:
                h, creds = self._auto_call_creds(profile)
                hashes = [h]
                creds_map = {h: creds}
            else:
                creds_map = fetch_all(
                    self.joiner, hashes,
                    lambda h: profile.device_id_for(h))
        except VkAuthError as exc:
            GLib.idle_add(self._connect_failed, f"VK: {exc}", gen)
            return
        except Exception as exc:  # noqa: BLE001
            GLib.idle_add(self._connect_failed,
                          f"{exc.__class__.__name__}: {exc}", gen)
            return
        if gen != self._connect_gen:
            return              # пользователь уже отменил подключение

        run_dir = paths.run_dir_for(profile.id)
        creds_file = run_dir / "vk-creds.json"
        try:
            # os.open с правами: write_text сначала создаёт 0644 (umask)
            # и лишь потом chmod — а тут лежат access_token'ы VK.
            fd = os.open(creds_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                         0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(VkJoiner.creds_file_payload(creds_map))
            creds_file.chmod(0o600)   # старый файл мог иметь чужие права
        except OSError as exc:
            GLib.idle_add(self._connect_failed, f"не записать creds: {exc}", gen)
            return

        wg_conf = run_dir / "wg-turn.conf"
        try:
            if wg_conf.exists():
                wg_conf.unlink()          # старый конфиг не должен обмануть wg-quick
        except OSError:
            pass

        argv = self._build_argv(profile, hashes, creds_file, transport)
        GLib.idle_add(self._start_client, argv, run_dir, profile, gen)

    def _auto_call_creds(self, profile: Profile) -> tuple[str, dict]:
        """TURN-creds для автоматически созданного звонка.

        Старый хеш переиспользуем, пока VK его принимает: так один профиль
        не плодит звонки при каждом переподключении. Если звонок закрылся —
        создаём новый через calls.start.
        """
        h = (profile.auto_call_hash or "").strip()
        if h:
            try:
                creds = self.joiner.fetch(h, profile.device_id_for(h))
                GLib.idle_add(self._append_log,
                              f"[GUI] Автозвонок {h[:8]}…: креды получены")
                return h, creds
            except VkAuthError as exc:
                low = str(exc).lower()
                if "сеть:" in low or "не json" in low:
                    raise       # сеть/VK недоступны — новый звонок не поможет
                GLib.idle_add(self._append_log,
                              f"[GUI] Автозвонок {h[:8]}… не подошёл "
                              f"({exc}) — создаю новый")

        GLib.idle_add(self._append_log,
                      "[GUI] Создаю звонок VK через аккаунт…")
        h, call_id, _link = self.joiner.start_call()
        profile.auto_call_hash = h
        profile.auto_call_id = call_id
        # Запись профиля — в GTK-потоке: здесь мы в фоновом, а ProfileStore
        # не рассчитан на одновременный save из двух потоков.
        GLib.idle_add(self._persist_auto_call, profile.id, h, call_id)
        GLib.idle_add(self._append_log,
                      f"[GUI] Звонок VK создан: {h[:8]}… (id {call_id[:8]}…)")

        creds = self.joiner.fetch(h, profile.device_id_for(h))
        return h, creds

    def _persist_auto_call(self, profile_id: str, h: str,
                           call_id: str) -> bool:
        """Сохранить созданный звонок; профиль мог быть удалён за это время."""
        p = self.store.get(profile_id)
        if p is None:
            self._finish_call_async(call_id, "", h)
            return False
        if p.auto_call_hash == h and p.auto_call_id == call_id:
            return False
        p.auto_call_hash = h
        p.auto_call_id = call_id
        try:
            self.store.save()
        except OSError as exc:
            self._append_log(f"[GUI] не сохранить автозвонок: {exc}")
        return False

    @staticmethod
    def _build_argv(profile: Profile, hashes: list[str], creds_file: Path,
                    turn_transport: str | None = None) -> list[str]:
        """argv клиента. turn_transport переопределяет транспорт профиля
        (нужно для разового авто-повтора UDP → TCP)."""
        transport = (profile.turn_transport if turn_transport is None
                     else turn_transport)
        argv = [
            str(paths.CLIENT_BIN),
            "-peer", profile.peer,
            "-vk", ",".join(hashes),
            "-password", profile.password,
            "-listen", f"127.0.0.1:{profile.listen_port}",
            "-n", str(profile.workers),
            "-account-per-hash", str(profile.account_per_hash),
            "-mode", profile.mode,
            "-vk-auth", "account",
            "-vk-creds-file", str(creds_file),
            "-device-id", paths.machine_id(),
            "-obfs", profile.obfs,
            "-go-dns", profile.go_dns,
            "-captcha-mode", "auto",
        ]
        if profile.turn_port:
            argv += ["-port", profile.turn_port]
        if transport:
            argv += ["-turn-transport", transport]
        if profile.mode == "socks":
            argv += ["-socks", profile.socks_addr]
        return argv

    def _start_client(self, argv: list[str], run_dir: Path, profile: Profile,
                      gen: int) -> bool:
        if (self._shutting_down or self._stopping
                or gen != self._connect_gen):
            self._append_log(f"[GUI] Подключение «{profile.name}» отменено")
            return False
        self._wg_conf = run_dir / "wg-turn.conf"
        self._append_log("[GUI] Запуск: " + _scrub_argv(argv))
        if not self.client.start(argv, run_dir):
            if gen == self._connect_gen:
                self._connecting = False
                self._transport_retrying = False
                self.btn_connect.set_sensitive(True)
                self._set_state("Не удалось запустить клиент")
            return False
        self._transport_retrying = False
        self._connecting = False
        self._set_connect_mode(True)
        self.btn_connect.set_sensitive(True)
        self._touch_profile(profile)
        if profile.mode == "vpn":
            self._set_state("Клиент запущен, туннель ещё не поднят — "
                            "ждём WireGuard-конфиг…")
        else:
            self._set_state("Клиент запущен, SOCKS5 ещё не поднят — "
                            "ждём ответ сервера…")
        self._update_creds_label()
        return False

    def _touch_profile(self, profile: Profile) -> None:
        """Запомнить момент использования — по нему потом считаем,
        какие ключи неактивны и их можно удалить."""
        try:
            profile.last_used = time.time()
            self.store.update(profile)
        except Exception:  # noqa: BLE001 — не мешать подключению
            pass

    def _connect_failed(self, message: str, gen: int) -> bool:
        if gen != self._connect_gen:
            return False           # ошибка устаревшей попытки
        self._connecting = False
        self._transport_retrying = False
        self.btn_connect.set_sensitive(True)
        self._set_connect_mode(False)
        self._set_state("Ошибка подключения")
        self._append_log(f"[GUI] {message}")
        _error_dialog(self, "Не удалось подключиться", message)
        return False

    # ── События клиента ─────────────────────────────────────────────────────

    def _maybe_retry_transport(self) -> bool:
        """Авто-транспорт: после DTLS-таймаута один раз перезапустить с TCP.

        Срабатывает только для профилей с пустым turn_transport («авто»):
        явные «udp» и «tcp» пользователь выбрал сам. Повторяем один раз за
        подключение; после config-failed/auth-error не вызывается.
        """
        if getattr(self, "_transport_retrying", False):
            return False
        profile = getattr(self, "_profile", None)
        if profile is None or getattr(profile, "turn_transport", "") != "":
            return False
        if (getattr(self, "_transport_override", "")
                or getattr(self, "_transport_retried", False)
                or getattr(self, "_config_received", False)
                or getattr(self, "_wg_up_started", False)
                or self._wg_we_up):
            return False
        self._transport_retried = True
        self._transport_retrying = True
        self._append_log(
            "[GUI] UDP не получил конфиг (DTLS-таймаут) — один раз "
            "пробую TURN через TCP. TCP надёжнее при блокировках, но "
            "обычно медленнее.")
        self._set_state("UDP не прошёл — пробую TCP…")
        try:
            self.btn_connect.set_sensitive(False)
        except AttributeError:
            pass
        self._stopping = True          # старый клиент уже не должен слать события
        self._connect_gen += 1
        retry_gen = self._connect_gen

        def worker() -> None:
            try:
                self.client.stop(timeout=6)
            finally:
                GLib.idle_add(self._finish_transport_retry, retry_gen)

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _finish_transport_retry(self, retry_gen: int) -> bool:
        if self._shutting_down or retry_gen != self._connect_gen:
            self._transport_retrying = False
            return False
        self._stopping = False
        self._transport_override = "tcp"
        self._transport_retrying = True
        self._connect(auto_retry=True)
        if not self._connecting:
            # Проверка профиля не прошла — не оставляем кнопку выключенной.
            self._transport_retrying = False
            self.btn_connect.set_sensitive(True)
            self._set_state("Отключено")
        return False

    def _on_no_reply(self, _client, _line: str) -> bool:
        """Первый DTLS-таймаут: показать «нет ответа» вместо вечного ожидания.

        Клиент продолжает ретраи и может подключиться позже — состояние
        станет зелёным, когда придёт wg-turn.conf. Но пользователь должен
        видеть, что процесса клиента недостаточно для VPN.
        """
        if (self._stopping or self._shutting_down or self._wg_we_up
                or self._no_reply_logged or self._config_failed_logged
                or self._auth_error_logged
                or getattr(self, "_config_received", False)
                or not self.client.is_running):
            return False
        self._no_reply_logged = True
        if "чтение ответа конфига: EOF" in _line or "Reader: EOF" in _line:
            reason = "сервер оборвал ответ/конфиг"
        else:
            reason = "сервер не отвечает на DTLS"
        self._set_state("Нет рабочего VPN — проверьте пароль и сервер")
        mode = self._profile.mode if self._profile else "vpn"
        if mode == "vpn":
            detail = ("wg-turn не поднят, трафик идёт напрямую — это ещё "
                      "не подключение.")
        else:
            detail = "SOCKS5 не начнёт работать, пока сервер не ответит."
        self._append_log(
            f"[GUI] {reason}: {detail} Проверьте, что на VPS "
            "запущена серверная часть qWDTT (wdtt-server), а не только "
            "mrtt/csqtt, и что адрес, порт и пароль доступа указаны верно. "
            "Затем нажмите «Проверить».")
        retry = getattr(self, "_maybe_retry_transport", None)
        if retry is not None:
            retry()
        return False

    def _on_config_failed(self, _client, line: str) -> bool:
        """Сервер принял DTLS, но закрыл сессию до выдачи wg-turn.conf.

        Это не «нет ответа»: рукопожатие прошло, значит VK/TURN и ключ
        WRAP подошли. Но команду GETCONF peer не обработал и закрыл
        соединение. Так ведёт себя не только wdtt-server с отказом в
        доступе, но и любой другой DTLS-сервис на этом порту (например,
        mrtt/csqtt), поэтому в журнал пишем конкретные шаги проверки.
        """
        if (self._stopping or self._shutting_down or self._wg_we_up
                or self._config_failed_logged or not self.client.is_running):
            return False
        self._config_failed_logged = True
        self._set_state("Сервер принял DTLS, но не выдал конфиг — "
                        "проверьте, что это wdtt-server")
        self._append_log(
            "[GUI] Сервер принял DTLS, но закрыл сессию, не выдав "
            f"wg-turn.conf: {line.strip()[:160]}. wg-turn не поднят, трафик "
            "идёт напрямую. Проверьте на VPS: 1) на этом UDP-порту слушает "
            "именно wdtt-server: sudo ss -lunp | grep :ПОРТ; 2) в журнале "
            "сервера есть запрос GETCONF: sudo journalctl -u wdtt -n 200 "
            "--no-pager (имя службы может отличаться). Если порт занят "
            "mrtt/csqtt или другим DTLS-сервисом, он завершит рукопожатие, "
            "но не знает команду qWDTT — освободите порт или укажите порт "
            "qWDTT. Если слушает wdtt-server, частая причина — пароль "
            "привязан к другому устройству или исчерпан лимит устройств.")
        return False

    def _on_auth_error(self, _client, line: str) -> bool:
        """Сервер явно отклонил доступ (FATAL_AUTH) — показать причину."""
        if (self._stopping or self._shutting_down or self._wg_we_up
                or self._auth_error_logged or not self.client.is_running):
            return False
        self._auth_error_logged = True
        reason = line.strip()
        if "|" in reason:
            reason = reason.split("|", 1)[0].strip()
        self._set_state("Доступ отклонён — проверьте пароль и привязку "
                        "устройства")
        self._append_log(
            f"[GUI] Сервер отклонил подключение: {reason[:200]}. Это ответ "
            "именно wdtt-server (не таймаут и не обрыв). Проверьте пароль "
            "доступа в профиле и лимит устройств для этого пароля в боте "
            "qWDTT; при смене пароля обновите профиль.")
        return False

    def _on_config_saved(self, _client, path: str) -> bool:
        self._append_log(f"[GUI] Конфиг WireGuard сохранён: {path}")
        if (self._stopping or self._shutting_down
                or not self.client.is_running):
            return False
        self._config_received = True
        if self._profile is None or self._profile.mode != "vpn":
            if self._profile is not None and self._profile.mode == "socks":
                self._set_state(f"SOCKS5 активен: {self._profile.socks_addr}")
                self.btn_copy_socks.show()
                self.lbl_tunnel.set_text(f"SOCKS5 {self._profile.socks_addr}")
            return False
        conf = Path(path)
        self._wg_conf = conf
        if self._wg_up_started:
            if self._wg_up_gen == self._connect_gen:
                return False       # этот туннель уже поднимается
            # Предыдущая попытка всё ещё ждёт пароль pkexec. Два wg-quick
            # на один интерфейс одновременно запускать нельзя — начнём,
            # когда она завершится (см. _resume_pending_wg).
            self._pending_wg_conf = conf
            self._append_log("[GUI] Жду завершения предыдущего wg-quick…")
            return False
        self._begin_wg_up(conf)
        return False

    def _begin_wg_up(self, conf: Path) -> None:
        self._wg_up_started = True
        self._wg_up_gen = self._connect_gen
        self._pending_wg_conf = None
        self._set_state("Поднимаем wg-quick — введите пароль root…")
        gen = self._connect_gen
        profile = self._profile
        peer = profile.peer if profile else ""
        dns_tunnel = profile.dns_tunnel if profile else True
        socks_addr = profile.socks_addr if profile else ""
        bypass_box: list[str] = []
        dns_box: list[str] = []

        def done(ok: bool, out: str) -> None:
            if ok:
                for note in check_routing(peer, bypass_box, dns_box,
                                          dns_tunnel, socks_addr):
                    GLib.idle_add(self._append_log, note)
            GLib.idle_add(self._wg_up_finished, ok, out, gen, conf)

        def work() -> None:
            # Резолв peer и правка конфига — вне GTK-потока: DNS может ждать.
            bypass, bnotes = bypass_ips(conf, peer)
            bypass_box[:] = bypass
            notes = bnotes + prepare_wg_conf(conf, bypass,
                                             dns_tunnel=dns_tunnel)
            dns_box[:] = read_dns_servers(conf)
            for note in notes:
                GLib.idle_add(self._append_log, note)
            wg_up(conf, done)

        threading.Thread(target=work, daemon=True).start()

    def _resume_pending_wg(self) -> bool:
        """Запустить отложенный подъём после старого wg-quick."""
        conf = self._pending_wg_conf
        self._pending_wg_conf = None
        if conf is None:
            return False
        if (self._stopping or self._shutting_down or self._wg_up_started
                or not self.client.is_running or self._profile is None
                or self._profile.mode != "vpn"):
            return False
        self._append_log("[GUI] Продолжаю подъём туннеля после wg-quick")
        self._begin_wg_up(conf)
        return False

    def _wg_up_finished(self, ok: bool, out: str, gen: int,
                        conf: Path) -> bool:
        if out.strip():
            for line in out.strip().splitlines()[-6:]:
                self._append_log(f"[wg-quick] {line}")
        if gen == self._wg_up_gen:
            # Снимаем флаг только со своего поколения: иначе поздний
            # callback старой попытки разблокирует новый wg-quick.
            self._wg_up_started = False
            self._wg_up_gen = 0
        stale = (gen != self._connect_gen or self._stopping
                 or self._shutting_down)
        if stale or not self.client.is_running:
            # Пользователь уже отключился / запустил другое подключение
            # или клиент успел упасть, пока pkexec показывал пароль.
            # Поднятый в этот момент туннель нельзя оставлять: он уведёт
            # трафик в никуда.
            if ok:
                if self._stopping or self._shutting_down:
                    # _disconnect/_begin_shutdown дождались флага и сами
                    # снимут туннель — не показываем второй pkexec.
                    return False
                self._append_log("[GUI] устаревший wg-quick завершён — "
                                 "снимаю туннель")

                def down_done(ok2: bool, _out: str) -> None:
                    GLib.idle_add(
                        self._append_log,
                        "[GUI] устаревший туннель снят" if ok2
                        else "[GUI] не удалось снять устаревший туннель")
                    GLib.idle_add(self._resume_pending_wg)

                wg_down(conf, down_done)
            else:
                self._resume_pending_wg()
            return False
        if ok:
            self._wg_we_up = True
            self._set_state("Подключено (системный VPN)")
            self.lbl_tunnel.set_text("wg-turn поднят")
            self.btn_copy_socks.hide()
            self._append_log("[GUI] Туннель поднят")
        else:
            self._wg_we_up = False
            self._set_state("Ошибка wg-quick")
            _error_dialog(self, "wg-quick не смог поднять туннель", out)
        self._resume_pending_wg()
        return False

    def _on_vk_auth_required(self, _client, h: str) -> bool:
        if (self._stopping or self._shutting_down
                or not self.client.is_running):
            return False
        key = (h, self._connect_gen)
        if key in self._inflight_vk:
            return False
        self._inflight_vk.add(key)
        self._append_log(f"[GUI] Клиент запросил свежие TURN-creds ({h[:8]}…)")
        threading.Thread(target=self._refresh_creds_worker,
                         args=(h, self._connect_gen), daemon=True).start()
        return False

    def _refresh_creds_worker(self, h: str, gen: int) -> None:
        # ВАЖНО: функция крутится в отдельном потоке, а GTK не потокобезопасен.
        # Поэтому все записи в журнал — только через GLib.idle_add.
        def log(msg: str) -> None:
            GLib.idle_add(self._append_log, msg)

        profile = self._profile
        if profile is None:
            self._inflight_vk.discard((h, gen))
            return
        attempt = 0
        while (self.client.is_running and gen == self._connect_gen
               and attempt < 4):
            attempt += 1
            try:
                self.joiner.session = self.vk_tab.get_session() or self.joiner.session
                creds = self.joiner.fetch(h, profile.device_id_for(h))
                if gen != self._connect_gen:
                    break          # уже подключились к другому профилю
                if not self.client.send(VkJoiner.encode_line(h, creds)):
                    log("[GUI] клиент уже остановлен — creds не отправлены")
                    break
                ms = self.joiner.last_fetch_ms.get(h, 0)
                log(f"[GUI] TURN-creds обновлены для {h[:8]}… за {ms} мс")
                break
            except VkAuthError as exc:
                log(f"[GUI] VK: {exc} (попытка {attempt}/4)")
                time.sleep(15)
            except Exception as exc:  # noqa: BLE001
                log(f"[GUI] ошибка обновления creds: {exc} "
                    f"(попытка {attempt}/4)")
                time.sleep(15)
        else:
            if self.client.is_running and gen == self._connect_gen:
                log("[GUI] не удалось получить creds — отменяю ожидание")
                self.client.send(f"TURN_CREDS|error:{h}")
        self._inflight_vk.discard((h, gen))
        GLib.idle_add(self._update_creds_label)

    def _on_captcha_request(self, _client, mode: str, redirect_uri: str,
                            _session_token: str) -> bool:
        timeout = 10 if mode == "auto" else 60
        self._append_log(f"[КАПЧА] запрос {mode}, открываю страницу "
                         f"(ждём {timeout} с)")
        self.notebook.set_current_page(PAGE_VK)

        def done(token: str | None) -> None:
            if token:
                self._append_log("[КАПЧА] решена ✓")
                self.client.send(f"CAPTCHA_RESULT|{token}")
            else:
                self._append_log("[КАПЧА] таймаут — клиент попробует ещё раз")
                self.client.send("CAPTCHA_RESULT|error:timeout")

        self.vk_tab.solve_captcha(redirect_uri, timeout, done)
        return False

    def _on_anon_disabled(self, _client, msg: str) -> bool:
        self._append_log(f"[GUI] VK отключил анонимные звонки: {msg}")
        _error_dialog(self, "VK требует аккаунт",
                      "Анонимные звонки отключены. Войдите в аккаунт VK во "
                      "вкладке VK и повторите подключение.")
        self.notebook.set_current_page(PAGE_VK)
        self._disconnect()
        return False

    def _on_client_exited(self, _client, code: int) -> bool:
        self._append_log(f"[GUI] Клиент завершился (код {code})")
        if self._shutting_down:
            return False
        retrying = getattr(self, "_transport_retrying", False)
        if not self._user_disconnect and not self._stopping and not retrying:
            if self._no_reply_logged:
                self._set_state("Нет рабочего VPN — проверьте сервер")
            else:
                self._set_state("Клиент остановлен"
                                + ("" if code == 0 else f" (код {code})"))
            if code != 0:
                _error_dialog(self, "Клиент завершился",
                              f"wdtt-client вернул код {code}. Подробности — во "
                              "вкладке «Журнал».")
        if self._wg_we_up and not self._stopping:
            self._wg_we_up = False
            conf = self._wg_conf or (paths.run_dir_for(self.store.active_id)
                                     / "wg-turn.conf")
            self._append_log(f"[GUI] причина снятия туннеля: клиент завершился "
                             f"(код {code})")

            def done(ok: bool, out: str) -> None:
                GLib.idle_add(lambda: self._append_log(
                    f"[GUI] туннель снят: {'ok' if ok else out.strip()[:200]}"))

            wg_down(conf, done)
        if not self._stopping and not retrying:
            self._set_connect_mode(False)
            self.btn_connect.set_sensitive(True)
            self._connecting = False
        return False

    # ── Отключение / выход ──────────────────────────────────────────────────

    def _disconnect(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        self._user_disconnect = True
        self._transport_retrying = False
        self._transport_override = ""
        self._connect_gen += 1        # отменяем prefetch/старый wg-quick
        self._pending_wg_conf = None
        was_up = self._wg_we_up
        wg_inflight = self._wg_up_started and not self._wg_we_up
        self._wg_we_up = False
        self.btn_connect.set_sensitive(False)
        self._set_state("Останавливаю…")
        self.vk_tab.cancel_captcha()
        self._append_log("[GUI] причина снятия туннеля: отключение по "
                         "пользователю")

        def worker() -> None:
            self.client.stop()
            if wg_inflight:
                # pkexec мог ещё показывать пароль; дождёмся результата,
                # иначе туннель поднимется уже после «Отключено».
                deadline = time.time() + 30
                while self._wg_up_started and time.time() < deadline:
                    time.sleep(0.1)
            if was_up or (wg_inflight and interface_exists()):
                conf = self._wg_conf or (paths.run_dir_for(self.store.active_id)
                                         / "wg-turn.conf")
                event = threading.Event()
                result: dict[str, object] = {}

                def done(ok: bool, out: str) -> None:
                    result["ok"] = ok
                    result["out"] = out
                    event.set()

                wg_down(conf, done)
                event.wait(120)
                out = str(result.get("out") or "")
                if out.strip():
                    for line in out.strip().splitlines()[-4:]:
                        GLib.idle_add(self._append_log, f"[wg-quick] {line}")
            GLib.idle_add(self._finish_disconnect)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_disconnect(self) -> bool:
        self._stopping = False
        self._connecting = False
        self._transport_retrying = False
        self._set_connect_mode(False)
        self.btn_connect.set_sensitive(True)
        self._set_state("Отключено")
        self.btn_copy_socks.hide()
        self.lbl_tunnel.set_text("wg-turn не поднят"
                                 if not interface_exists() else "wg-turn поднят")
        return False

    def _on_copy_socks(self, *_args) -> None:
        addr = (self._profile.socks_addr if self._profile else "127.0.0.1:1080")
        clipboard = Gdk.Display.get_default().get_clipboard()  # type: ignore[union-attr]
        try:
            clipboard.set_text(addr, -1)
            self._append_log(f"[GUI] {addr} скопирован в буфер обмена")
        except Exception:  # noqa: BLE001
            _info_dialog(self, "SOCKS5", addr)

    # ── Скорость ───────────────────────────────────────────────────────────

    def _on_speed_clicked(self, *_args) -> None:
        """Замер скорости в фоне: GTK-вызовы — только через idle_add."""
        if self._speed_running:
            return
        profile = self._profile
        connected = self.client.is_running or self._connecting
        proxy: str | None = None
        if connected and profile is not None and profile.mode == "socks":
            proxy = profile.socks_addr
        if not connected:
            self._append_log("[GUI] Скорость: замер БЕЗ туннеля "
                             "(не подключено) — цифры прямого канала")
        elif proxy:
            self._append_log(f"[GUI] Скорость: через SOCKS5 {proxy}")
        else:
            self._append_log("[GUI] Скорость: через системный VPN")

        self._speed_running = True
        self.btn_speed.set_sensitive(False)
        self.btn_speed.set_label("Замер…")
        self.lbl_speed.set_text("идёт замер…")
        threading.Thread(target=self._speed_worker, args=(proxy,),
                         daemon=True).start()

    def _speed_worker(self, proxy: str | None) -> None:
        from . import speed
        result = speed.run(proxy)

        def done() -> bool:
            self._speed_running = False
            self.btn_speed.set_sensitive(True)
            self.btn_speed.set_label("Проверить")
            ping = result["ping_ms"]
            ping_txt = f"{ping:.0f} мс" if ping else "—"
            if result["error"] and not result["down_bps"]:
                self.lbl_speed.set_text(f"ошибка: {result['error'][:60]}")
                self._append_log(f"[GUI] Скорость: {result['error']}")
                return False
            text = (f"пинг {ping_txt}  ↓ {result['down_text']}"
                    f"  ↑ {result['up_text']}")
            self.lbl_speed.set_text(text)
            msg = (f"Скорость (пинг {ping_txt}): "
                   f"↓ {result['down_text']} за {result['down_s']:.1f} с, "
                   f"↑ {result['up_text']} за {result['up_s']:.1f} с")
            if result["error"]:
                msg += f", частично: {result['error']}"
            self._append_log(f"[GUI] {msg}")
            return False

        GLib.idle_add(done)

    # ── Выход ───────────────────────────────────────────────────────────────

    def _on_delete_event(self, *_args) -> bool:
        self.begin_shutdown()
        return True   # разрушаем сами, когда всё остановлено

    def begin_shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        self._transport_retrying = False
        self._connect_gen += 1        # отменяем prefetch
        self._pending_wg_conf = None
        self.btn_connect.set_sensitive(False)
        self._set_state("Выход…")
        was_up = self._wg_we_up
        wg_inflight = self._wg_up_started and not self._wg_we_up
        self._wg_we_up = False
        if was_up:
            self._append_log("[GUI] причина снятия туннеля: выход из приложения")

        def worker() -> None:
            self.client.stop()
            if wg_inflight:
                # wg-quick мог ещё ждать пароль в pkexec: не выходим,
                # пока не узнаем, поднялся ли туннель.
                deadline = time.time() + 30
                while self._wg_up_started and time.time() < deadline:
                    time.sleep(0.1)
            if was_up or (wg_inflight and interface_exists()):
                conf = self._wg_conf or (paths.run_dir_for(self.store.active_id)
                                         / "wg-turn.conf")
                event = threading.Event()
                wg_down(conf, lambda *_: event.set())
                event.wait(120)
            GLib.idle_add(self._really_quit)

        if self.client.is_running or was_up or wg_inflight:
            threading.Thread(target=worker, daemon=True).start()
        else:
            GLib.idle_add(self._really_quit)

    def _really_quit(self) -> bool:
        try:
            if self._creds_updater:
                GLib.source_remove(self._creds_updater)
                self._creds_updater = 0
        except Exception:  # noqa: BLE001 — источник мог уже исчезнуть
            pass
        self.destroy()
        return False


# ── Приложение ───────────────────────────────────────────────────────────────

class QWDTTApp(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id="ru.qwdtt.gui",
                         flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window: MainWindow | None = None

    def do_activate(self) -> None:
        if self.window is None:
            self.window = MainWindow(self)
        self.window.present()


def main(argv: list[str] | None = None) -> int:
    _enable_crash_log()
    paths.ensure_dirs()
    # Старые версии писали команду запуска целиком — вычищаем пароли
    # из уже накопленных журналов (gui.log и ротации).
    _scrub_log_file(LOG_FILE)
    _scrub_log_file(LOG_FILE.with_suffix(".log.1"))
    paths.restrict(LOG_FILE)
    paths.restrict(LOG_FILE.with_suffix(".log.1"))
    app = QWDTTApp()

    def on_sigint() -> bool:
        if app.window is not None:
            app.window.begin_shutdown()
        else:
            app.quit()
        return GLib.SOURCE_REMOVE

    try:
        try:
            from gi.repository import GLibUnix
            add_signal = GLibUnix.signal_add
        except ImportError:
            add_signal = GLib.unix_signal_add  # старый PyGObject
        add_signal(GLib.PRIORITY_DEFAULT, signal.SIGINT, on_sigint)
        add_signal(GLib.PRIORITY_DEFAULT, signal.SIGTERM, on_sigint)
    except (AttributeError, ValueError):
        pass

    return app.run(argv or sys.argv)


if __name__ == "__main__":
    sys.exit(main())
