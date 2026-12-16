"""Супервизор wdtt-client: запуск, разбор stdout, запись команд в stdin."""
from __future__ import annotations

import re
import subprocess
import threading
from pathlib import Path

from gi.repository import GLib, GObject

# [СТАТИСТИКА] Активных: 8 | Трафик: 12.34 МБ | ↓10.00 МБ / ↑2.34 МБ
STATS_RE = re.compile(
    r"\[СТАТИСТИКА\]\s*Активных:\s*(\d+)\s*\|\s*Трафик:\s*([\d.]+)\s*МБ\s*"
    r"\|\s*↓([\d.]+)\s*МБ\s*/\s*↑([\d.]+)\s*МБ"
)

CONFIG_SAVED_MARK = "[КОНФИГ] Сохранён в wg-turn.conf"

# Клиент не получил ответ сервера на DTLS. Один и тот же текст приходит
# от каждого воркера, поэтому сигнал нужен один на запуск: GUI покажет
# «сервер не отвечает» вместо бесконечного «ждём конфиг».
NO_REPLY_MARK = "WRAP_AUTH_TIMEOUT"

# Сервер может закрыть relay-сессию до ответа без WRAP_AUTH_TIMEOUT.
# «Ошибка конфига: EOF» обрабатывается отдельным сигналом config-failed:
# там уже был DTLS и причина другая. Эти строки — запасной вариант для
# воркеров, которые не дошли до запроса конфига.
NO_REPLY_MARKS = (
    NO_REPLY_MARK,
    "Ошибка Reader: EOF",
    "transport reader: EOF",
)

# Сервер принял DTLS, но закрыл сессию до выдачи wg-turn.conf. Клиент
# печатает это на каждом воркере, поэтому сигнал — один на запуск:
# иначе GUI так и останется на «ждём конфиг».
CONFIG_ERROR_MARK = "Ошибка конфига"

# Сервер явно отказал в доступе (неверный пароль, привязка к другому
# устройству, лимит). Клиент печатает это как FATAL_AUTH; GUI должен
# показать причину, а не общее «нет конфига».
AUTH_ERROR_MARK = "FATAL_AUTH"


class ClientSupervisor(GObject.Object):
    """Один запущенный wdtt-client. Сигналы приходят в главном потоке GLib."""

    __gsignals__ = {
        # обычная строка журнала
        "line": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # {"active": int, "total": float, "down": float, "up": float}
        "stats": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # клиент просит свежие TURN-creds для хеша
        "vk-auth": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # CAPTCHA_SOLVE|<mode>|<redirect_uri>|<session_token>
        "captcha": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),
        # VK отключил анонимные звонки — нужен аккаунт
        "anon-disabled": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # клиент сохранил wg-turn.conf (путь)
        "config-saved": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # сервер не ответил на DTLS (строка ошибки клиента)
        "no-reply": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # сервер ответил, но закрыл сессию без wg-turn.conf
        "config-failed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # сервер отклонил пароль/устройство (FATAL_AUTH)
        "auth-error": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # клиент завершился (код возврата)
        "exited": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
    }

    def __init__(self) -> None:
        super().__init__()
        self.proc: subprocess.Popen | None = None
        self.cwd: Path | None = None
        self._stdin_lock = threading.Lock()
        self._reader: threading.Thread | None = None
        # Номер запуска: события старого процесса не должны попасть в UI
        # уже после нового подключения (иначе «exited» старого клиента
        # сбрасывает состояние свежего).
        self._gen = 0
        self._no_reply_emitted = False
        self._config_failed_emitted = False
        self._auth_error_emitted = False

    # ── Запуск / остановка ──────────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, argv: list[str], cwd: Path) -> bool:
        if self.is_running:
            return False
        self.cwd = Path(cwd)
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(self.cwd),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as exc:
            self.emit("line", f"[GUI] Не удалось запустить клиент: {exc}")
            self.proc = None
            return False
        self._gen += 1
        self._no_reply_emitted = False
        self._config_failed_emitted = False
        self._auth_error_emitted = False
        self.proc = proc
        self._reader = threading.Thread(target=self._read_loop,
                                        args=(proc, self._gen), daemon=True)
        self._reader.start()
        return True

    def _read_loop(self, proc: subprocess.Popen, gen: int) -> None:
        if proc.stdout is None:
            return
        try:
            for raw in proc.stdout:
                line = raw.rstrip("\n")
                GLib.idle_add(self._handle_line, line, gen)
        finally:
            code = proc.wait()
            GLib.idle_add(self._handle_exit, code, gen)

    def stop(self, timeout: float = 6.0) -> None:
        """Мягкая остановка: STOP → ожидание → terminate → kill."""
        proc = self.proc
        if proc is None:
            return
        if proc.poll() is None:
            self.send("STOP")
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass
        if self.proc is proc:
            self.proc = None

    def send(self, command: str) -> bool:
        proc = self.proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False
        with self._stdin_lock:
            try:
                proc.stdin.write(command.rstrip("\n") + "\n")
                proc.stdin.flush()
                return True
            except (OSError, ValueError):
                return False

    # ── Разбор stdout (главный поток) ───────────────────────────────────────

    def _handle_line(self, line: str, gen: int) -> bool:
        if gen != self._gen:
            return False       # строка уже остановленного клиента
        m = STATS_RE.search(line)
        if m:
            self.emit("stats", {
                "active": int(m.group(1)),
                "total": float(m.group(2)),
                "down": float(m.group(3)),
                "up": float(m.group(4)),
            })
            return False  # статистику в журнал не дублируем

        if line.startswith("VK_AUTH_REQUIRED|"):
            h = line[len("VK_AUTH_REQUIRED|"):].strip()
            if h:
                self.emit("vk-auth", h)
            return False

        if line.startswith("CAPTCHA_SOLVE|"):
            parts = line[len("CAPTCHA_SOLVE|"):].split("|", 2)
            if len(parts) == 3:
                self.emit("captcha", parts[0], parts[1], parts[2])
            elif len(parts) == 2:
                self.emit("captcha", "selected", parts[0], parts[1])
            else:
                self.send("CAPTCHA_RESULT|error:invalid CAPTCHA_SOLVE format")
            return False

        if line.startswith("VK_ANON_DISABLED|"):
            self.emit("anon-disabled", line[len("VK_ANON_DISABLED|"):].strip())
            return False

        if CONFIG_SAVED_MARK in line and self.cwd is not None:
            self.emit("config-saved", str(self.cwd / "wg-turn.conf"))

        if AUTH_ERROR_MARK in line:
            if not self._auth_error_emitted:
                self._auth_error_emitted = True
                self.emit("auth-error", line)
        elif CONFIG_ERROR_MARK in line:
            if not self._config_failed_emitted:
                self._config_failed_emitted = True
                self.emit("config-failed", line)

        # Общий «нет ответа» не нужен, если уже есть точная причина:
        # отказ доступа или закрытие сессии после принятого DTLS. Иначе
        # через ~150 мс после config-failed клиент печатает transport
        # reader: EOF и GUI показывает вторую, менее точную ошибку.
        if (not self._no_reply_emitted
                and not self._config_failed_emitted
                and not self._auth_error_emitted
                and any(mark in line for mark in NO_REPLY_MARKS)):
            self._no_reply_emitted = True
            self.emit("no-reply", line)

        if line.strip():
            self.emit("line", line)
        return False

    def _handle_exit(self, code: int, gen: int) -> bool:
        if gen == self._gen:
            self.emit("exited", code)
        return False
