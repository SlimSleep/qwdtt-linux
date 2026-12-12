"""Вкладка VK: вход в аккаунт (WebKit2), чтение сессии, решение капчи."""
from __future__ import annotations

import json
import time
from typing import Callable

import gi

gi.require_version("Gtk", "3.0")

from gi.repository import GLib, GObject, Gtk  # noqa: E402

from .paths import COOKIE_DB, VK_SESSION_FILE, restrict  # noqa: E402
from .vkapi import VkSession  # noqa: E402
from .webkit_compat import Soup, WebKit2  # noqa: E402

# Перехват ответа captchaNotRobot.check → success_token (порт interceptorJSCode
# из CaptchaWebViewManager.kt). Скрипт ставится на каждую страницу, но
# отправляет сообщение только на страницах капчи — остальным не мешает.
CAPTCHA_INTERCEPTOR = """
(function() {
    if (window.__wdtt_interceptor_installed) return;
    window.__wdtt_interceptor_installed = true;

    function post(obj) {
        try {
            window.webkit.messageHandlers.wdtt.postMessage(JSON.stringify(obj));
        } catch (e) {}
    }
    function handle(data) {
        if (!data) return;
        try {
            if (data.response && data.response.success_token) {
                post({type: "captcha", token: data.response.success_token});
            } else if (data.response && data.response.show_captcha_type === "slider") {
                post({type: "captcha_slider"});
            } else if (data.error) {
                post({type: "captcha_error", error: String(JSON.stringify(data.error))});
            }
        } catch (e) {}
    }

    if (typeof window.fetch === "function") {
        const origFetch = window.fetch;
        window.fetch = async function() {
            const args = arguments;
            const url = args[0] || "";
            const response = await origFetch.apply(this, args);
            if (typeof url === "string" && url.indexOf("captchaNotRobot.check") !== -1) {
                try { handle(await response.clone().json()); } catch (e) {}
            }
            return response;
        };
    }

    const origOpen = XMLHttpRequest.prototype.open;
    const origSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function(method, url) {
        this.__wdtt_url = url;
        return origOpen.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function() {
        const xhr = this;
        if (xhr.__wdtt_url && String(xhr.__wdtt_url).indexOf("captchaNotRobot.check") !== -1) {
            xhr.addEventListener("load", function() {
                try { handle(JSON.parse(xhr.responseText)); } catch (e) {}
            });
        }
        return origSend.apply(this, arguments);
    };
})();
""".strip()

START_URL = "https://vk.com/"
VK_CALLS_URL = "https://vk.ru/calls"

# WebKitGTK по умолчанию представляется Safari, и VK Calls отвечает
# «браузер устарел». Для VK это обычный Chrome — тот же UA использует
# wdtt-client (Chrome 146).
BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
)

# Свой срок у кук из vk-session.json не сохраняется (там только имя=значение) —
# ставим большой, чтобы WebKit положил их в постоянную БД, а не в сессионную.
COOKIE_MAX_AGE = 400 * 24 * 3600


def configure_cookie_storage() -> None:
    """Постоянное хранилище кук WebKit.

    Без set_persistent_storage WebKit держит куки только в памяти WebProcess:
    после перезапуска программы вход в VK теряется, хотя vk-session.json
    на месте. Вызывается до создания первого WebView.
    """
    try:
        cm = WebKit2.WebContext.get_default().get_cookie_manager()
        cm.set_persistent_storage(str(COOKIE_DB),
                                  WebKit2.CookiePersistentStorage.SQLITE)
        cm.set_accept_policy(WebKit2.CookieAcceptPolicy.ALWAYS)
    except Exception:  # noqa: BLE001
        return
    _restore_saved_cookies(cm)
    # WebKit создаёт cookies.sqlite сам (umask → 0644), а внутри — куки
    # сессии VK. Сузим права, когда файл уже появился.
    def _lock_db() -> bool:
        restrict(COOKIE_DB)
        return False
    GLib.timeout_add_seconds(5, _lock_db)


def _restore_saved_cookies(cm: WebKit2.CookieManager) -> None:
    """Вернуть в WebKit куки из vk-session.json, если в БД их ещё нет.

    Нужно для перехода со старой версии (куки не сохранялись) и для
    переноса профиля на другую машину. Свои куки WebKit не затираем.
    """
    saved = VkSession.load(VK_SESSION_FILE)
    if saved is None or saved.is_empty:
        return
    cookies: list[Soup.Cookie] = []
    for domain, header in saved.cookies.items():
        base = domain if domain.startswith(".") else "." + domain
        for part in header.split(";"):
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            name, value = name.strip(), value.strip()
            if not name:
                continue
            try:
                cookie = Soup.Cookie.new(name, value, base, "/", COOKIE_MAX_AGE)
                cookie.set_secure(True)
                cookies.append(cookie)
            except Exception:  # noqa: BLE001
                continue
    if not cookies:
        return

    def check(manager, result, *args) -> None:
        try:
            existing = manager.get_all_cookies_finish(result) or []
        except Exception:  # noqa: BLE001
            return
        if any("vk." in (c.get_domain() or "") for c in existing):
            return  # в БД уже есть живые куки — файловые не подкладываем
        try:
            manager.replace_cookies(cookies, None, None, None)
        except Exception:  # noqa: BLE001
            pass

    try:
        cm.get_all_cookies(None, check, None)
    except Exception:  # noqa: BLE001
        pass


class VkTab(Gtk.Box):
    """Страница входа в VK + решение капчи + чтение кук сессии."""

    __gsignals__ = {
        # (есть_ли_сессия) — родитель обновляет индикатор
        "session-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
        # ссылка qwdtt://config, открытая в WebView — предложить импорт
        "config-link": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # сообщение для журнала GUI (блокировки навигации и т.п.)
        "log": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.set_border_width(8)

        # До создания WebView: куки должны ложиться в постоянную БД.
        configure_cookie_storage()

        self._session: VkSession | None = VkSession.load(VK_SESSION_FILE)
        self._session_saved = time.time()
        self._captcha_cb: Callable[[str | None], None] | None = None
        self._captcha_timer: int | None = None
        self._cookie_refresh: int | None = None
        self._reading_cookies = False

        # ── панель навигации ────────────────────────────────────────────────
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        nav.get_style_context().add_class("linked")
        self.btn_back = Gtk.Button.new_from_icon_name("go-previous-symbolic", Gtk.IconSize.BUTTON)
        self.btn_fwd = Gtk.Button.new_from_icon_name("go-next-symbolic", Gtk.IconSize.BUTTON)
        self.btn_reload = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
        self.btn_home = Gtk.Button.new_from_icon_name("go-home-symbolic", Gtk.IconSize.BUTTON)
        for w in (self.btn_back, self.btn_fwd, self.btn_reload, self.btn_home):
            w.set_relief(Gtk.ReliefStyle.NONE)
            nav.pack_start(w, False, False, 0)
        self.btn_home.connect("clicked", lambda *_: self.webview.load_uri(START_URL))
        self.btn_calls = Gtk.Button(label="VK Calls")
        self.btn_calls.set_tooltip_text(
            "Открыть страницу звонков VK — здесь можно создать ссылку "
            "на новый звонок")
        self.btn_calls.set_relief(Gtk.ReliefStyle.NONE)
        self.btn_calls.connect(
            "clicked", lambda *_: self.webview.load_uri(VK_CALLS_URL))
        self.entry_url = Gtk.Entry()
        self.entry_url.set_hexpand(True)
        self.entry_url.set_placeholder_text("https://vk.com/")
        self.entry_url.connect("activate", self._on_url_activate)
        toolbar.pack_start(nav, False, False, 0)
        toolbar.pack_start(self.btn_calls, False, False, 0)
        toolbar.pack_start(self.entry_url, True, True, 0)
        self.pack_start(toolbar, False, False, 0)

        # ── строка состояния сессии ─────────────────────────────────────────
        status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_session = Gtk.Label(xalign=0)
        self.lbl_session.set_hexpand(True)
        self.btn_refresh_cookies = Gtk.Button(label="Сохранить сессию")
        self.btn_refresh_cookies.connect("clicked", self._on_save_session)
        status_box.pack_start(self.lbl_session, True, True, 0)
        status_box.pack_start(self.btn_refresh_cookies, False, False, 0)
        self.pack_start(status_box, False, False, 0)

        # ── WebView ─────────────────────────────────────────────────────────
        self.ucm = WebKit2.UserContentManager.new()
        self.ucm.register_script_message_handler("wdtt")
        self.ucm.connect("script-message-received", self._on_js_message)
        self.ucm.add_script(WebKit2.UserScript.new(
            CAPTCHA_INTERCEPTOR,
            WebKit2.UserContentInjectedFrames.ALL_FRAMES,
            WebKit2.UserScriptInjectionTime.START,
            None, None,
        ))

        self.webview = WebKit2.WebView(user_content_manager=self.ucm)
        settings = self.webview.get_settings()
        settings.set_enable_developer_extras(True)
        # Подмена UA обязательна: иначе VK Calls считает WebKitGTK старым
        # Safari и не даёт создать звонок.
        try:
            settings.set_user_agent(BROWSER_UA)
        except (AttributeError, TypeError):
            pass
        self.webview.set_hexpand(True)
        self.webview.set_vexpand(True)

        self.btn_back.connect("clicked", lambda *_: self.webview.go_back())
        self.btn_fwd.connect("clicked", lambda *_: self.webview.go_forward())
        self.btn_reload.connect("clicked", lambda *_: self.webview.reload())
        self.webview.connect("load-changed", self._on_load_changed)
        self.webview.connect("decide-policy", self._on_decide_policy)
        self.webview.connect("notify::uri", self._on_uri_changed)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.add(self.webview)
        self.pack_start(scrolled, True, True, 0)

        self._update_session_label()
        # Стартовую страницу грузим только при первом показе вкладки:
        # загрузка в нереализованной (скрытой) странице ноутбука даёт
        # WebKit внутренние ошибки и лишнюю нагрузку на WebProcess.
        self._start_loaded = False
        self.connect("map", self._on_mapped)

    def _on_mapped(self, *_args) -> None:
        if self._start_loaded:
            return
        self._start_loaded = True
        self.webview.load_uri(START_URL)

    # ── Навигация ───────────────────────────────────────────────────────────

    def _on_url_activate(self, entry: Gtk.Entry) -> None:
        url = entry.get_text().strip()
        if not url:
            return
        if "://" not in url:
            url = "https://" + url
        self.webview.load_uri(url)

    def _on_uri_changed(self, *_args) -> None:
        uri = self.webview.get_uri() or ""
        if uri and not uri.startswith("data:"):
            self.entry_url.set_text(uri)

    def _on_decide_policy(self, view, decision, decision_type) -> bool:
        if decision_type not in (WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
                                 WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION):
            return False
        nav = decision.get_navigation_action()
        uri = nav.get_request().get_uri() or ""
        if uri.startswith("qwdtt://") or uri.startswith("qwdtt:config"):
            decision.ignore()
            # Ссылку-конфиг подсовывает страница, а не пользователь, только
            # если её отдают без клика: мимоходом не грузим чужие профили.
            if nav.is_user_gesture():
                self.emit("config-link", uri)
            else:
                self.emit("log", "[VK] заблокирована ссылка qwdtt:// "
                                 "без действия пользователя")
            return True
        scheme = uri.split(":", 1)[0].lower()
        if scheme not in ("http", "https", "about", "data", "blob"):
            # file:// и прочие локальные схемы в окне с куками VK не
            # должны открываться ни по адресной строке, ни по клику.
            decision.ignore()
            self.emit("log", f"[VK] заблокирована схема «{scheme}»: {uri[:80]}")
            return True
        if decision_type == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            # Всплывающих окон не заводим: в окне с сессией VK это лишняя
            # поверхность, а нужный контент всегда открывается в этой вкладке.
            decision.ignore()
            return True
        return False

    def _on_load_changed(self, view, event) -> None:
        if event == WebKit2.LoadEvent.STARTED:
            self.btn_back.set_sensitive(view.can_go_back())
            self.btn_fwd.set_sensitive(view.can_go_forward())
        elif event == WebKit2.LoadEvent.FINISHED:
            self.btn_back.set_sensitive(view.can_go_back())
            self.btn_fwd.set_sensitive(view.can_go_forward())
            # Каждая загрузка — повод перечитать куки (вдруг только что вошли).
            if self._cookie_refresh:
                GLib.source_remove(self._cookie_refresh)
            self._cookie_refresh = GLib.timeout_add_seconds(2, self._refresh_session)

    # ── Сессия VK ───────────────────────────────────────────────────────────

    def get_session(self) -> VkSession | None:
        return self._session

    def _refresh_session(self) -> bool:
        self._cookie_refresh = None
        self.read_session(self._on_session_read)
        return False

    def _on_session_read(self, session: VkSession | None) -> None:
        if session is None or session.is_empty:
            self.lbl_session.set_markup(
                '<span foreground="#c0392b">Сессия VK: нет — войдите в аккаунт</span>')

    def read_session(self, callback: Callable[[VkSession | None], None]) -> None:
        """Собрать куки login.vk.ru / login.vk.com (асинхронно) и отдать callback."""
        if self._reading_cookies:
            return
        self._reading_cookies = True
        cm = WebKit2.WebContext.get_default().get_cookie_manager()
        found: dict[str, str] = {}
        pending = ["vk.ru", "vk.com"]

        def make_cb(domain: str):
            def cb(manager, result, *args):
                try:
                    cookies = manager.get_cookies_finish(result)
                except Exception:  # noqa: BLE001
                    cookies = []
                if cookies:
                    found[domain] = "; ".join(
                        f"{c.get_name()}={c.get_value()}" for c in cookies
                    )
                pending.remove(domain)
                if not pending:
                    self._reading_cookies = False
                    self._finish_session(found, callback)
            return cb

        for domain in list(pending):
            cm.get_cookies(f"https://login.{domain}/", None, make_cb(domain))

    def _finish_session(self, found: dict[str, str],
                        callback: Callable[[VkSession | None], None]) -> None:
        if found:
            ua = ""
            try:
                ua = self.webview.get_settings().get_user_agent() or ""
            except Exception:  # noqa: BLE001
                pass
            session = VkSession(found, ua)
            changed = (self._session is None
                       or self._session.cookies != session.cookies)
            self._session = session
            if changed or time.time() - self._session_saved > 60:
                session.save(VK_SESSION_FILE)
                self._session_saved = time.time()
                self._update_session_label()
                if changed:
                    self.emit("session-changed", True)
        callback(self._session)

    def _on_save_session(self, *_args) -> None:
        self.read_session(self._on_manual_save)

    def _on_manual_save(self, session: VkSession | None) -> None:
        if session is None or session.is_empty:
            self.lbl_session.set_markup(
                '<span foreground="#c0392b">Сессия VK не найдена — войдите в аккаунт</span>')
        else:
            session.save(VK_SESSION_FILE)
            self._session_saved = time.time()
            self._update_session_label()
            self.emit("session-changed", True)

    def _update_session_label(self) -> None:
        s = self._session
        if s is None or s.is_empty:
            self.lbl_session.set_markup(
                '<span foreground="#c0392b">Сессия VK: нет — войдите в аккаунт</span>')
        elif not s.logged_in:
            domains = ", ".join(sorted(s.cookies))
            self.lbl_session.set_markup(
                f'<span foreground="#d35400">Куки есть ({domains}), но вход не '
                'выполнен — войдите в аккаунт</span>')
        else:
            domains = ", ".join(sorted(s.cookies))
            when = time.strftime("%H:%M", time.localtime(self._session_saved))
            self.lbl_session.set_markup(
                f'<span foreground="#27ae60">Сессия VK: вошли ({domains}), сохранена {when}</span>')

    # ── Сообщения из JS ─────────────────────────────────────────────────────

    def _on_js_message(self, _manager, result) -> None:
        try:
            value = result.get_js_value()
            raw = value.to_string() if value.is_string() else value.to_json(0)
            payload = json.loads(raw)
        except Exception:  # noqa: BLE001
            return
        if payload.get("type") == "captcha" and self._captcha_cb:
            token = str(payload.get("token") or "")
            if token:
                self._finish_captcha(token)

    # ── Капча ───────────────────────────────────────────────────────────────

    @property
    def captcha_pending(self) -> bool:
        return self._captcha_cb is not None

    def solve_captcha(self, redirect_uri: str, timeout_s: int,
                      on_result: Callable[[str | None], None]) -> None:
        """Открыть страницу капчи и ждать success_token; on_result(None) = таймаут."""
        self.cancel_captcha()
        self._captcha_cb = on_result
        self._captcha_timer = GLib.timeout_add_seconds(timeout_s, self._on_captcha_timeout)
        self._start_loaded = True
        self.webview.load_uri(redirect_uri)

    def cancel_captcha(self) -> None:
        if self._captcha_timer:
            GLib.source_remove(self._captcha_timer)
            self._captcha_timer = None
        self._captcha_cb = None

    def _on_captcha_timeout(self) -> bool:
        self._captcha_timer = None
        cb = self._captcha_cb
        self._captcha_cb = None
        if cb:
            cb(None)
        return False

    def _finish_captcha(self, token: str) -> None:
        if self._captcha_timer:
            GLib.source_remove(self._captcha_timer)
            self._captcha_timer = None
        cb = self._captcha_cb
        self._captcha_cb = None
        if cb:
            cb(token)
