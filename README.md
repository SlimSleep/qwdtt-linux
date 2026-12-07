# qWDTT GUI — VPN через TURN-звонки VK (Linux)

Настольная обёртка над `wdtt-client`: вход в VK **внутри приложения** (WebKit2),
получение настоящих TURN-кредов аккаунта, профили («ключи») с импортом/экспортом
`qwdtt://config`, два режима подключения и живая статистика.

Стек: Python 3 + GTK3 + WebKit2 4.1 + `requests` (без pip-зависимостей).

## Установка

Зависимости (только системные, pip не нужен):

| Дистрибутив | Команда |
|-------------|---------|
| Arch / Garuda | `sudo pacman -S python python-gobject python-requests gtk3 webkit2gtk-4.1 wireguard-tools openresolv` |
| Debian / Ubuntu | `sudo apt install python3 python3-gi python3-requests gir1.2-gtk-3.0 gir1.2-webkit2-4.1 wireguard-tools openresolv` |
| Fedora | `sudo dnf install python3 python3-gobject python3-requests gtk3 webkit2gtk4.1 wireguard-tools openresolv` |

Дополнительно для режима «Системный VPN»: агент polkit с графическим запросом
пароля (в KDE — `polkit-kde-agent`, в GNOME он уже есть).

### wdtt-client

GUI — только обёртка, ей нужен бинарник `wdtt-client`. Он ищется в таком
порядке:

1. переменная окружения `QWDTT_CLIENT`;
2. рядом с репозиторием: `../wdtt-client` и `./wdtt-client`;
3. `~/.local/bin/wdtt-client`, `/usr/local/bin/`, `/usr/bin/`, `$PATH`.

Скачать бинарник можно с **[GitHub Releases](https://github.com/SlimSleep/qwdtt-linux/releases)**:

```bash
mkdir -p ~/.local/bin
curl -fL -o ~/.local/bin/wdtt-client \
  https://github.com/SlimSleep/qwdtt-linux/releases/download/v1.0.0/wdtt-client
chmod +x ~/.local/bin/wdtt-client
```

Если бинарник не найден, приложение покажет диалог с этим же текстом.

### Запуск

```bash
./qwdtt-gui
# или
python3 -m qwdtt_gui.main
```

Постоянная иконка в меню приложений:

```bash
install -Dm644 contrib/qwdtt-gui.desktop ~/.local/share/applications/qwdtt-gui.desktop
update-desktop-database ~/.local/share/applications 2>/dev/null || true
```

## Вкладки

| Вкладка    | Что делает |
|------------|------------|
| **Подключение** | Выбор профиля и режима, кнопка «Подключить», состояние, активные потоки, трафик, туннель, TURN-creds, превью журнала. |
| **VK**     | WebView: вход в аккаунт VK. Куки хранятся **постоянно** (SQLite WebKit в `~/.local/share/qwdtt-gui/cookies.sqlite`) и дублируются в `~/.config/qwdtt-gui/vk-session.json` — вход переживает перезапуск приложения. Кнопка «Сохранить сессию» — принудительное чтение кук. Здесь же решается Smart Captcha, если её запросит клиент. |
| **Профили**| Несколько «ключей». Создание = **вставить одну ссылку**: на звонок VK (`https://vk.com/call/join/…`), голый хеш, короткий ключ из бота `wdtt://host:56000:56001:9000:пароль:хеш` или полный ключ `qwdtt://config?...` — сервер, пароль и настройки подставятся сами. Экспорт — кнопка «Экспорт ссылки». |
| **Журнал** | Полный лог `wdtt-client` с цветами и автопрокруткой. |

## Режимы подключения

* **Системный VPN (wg-quick)** — клиент пишет `wg-turn.conf`, GUI поднимает его
  через `pkexec wg-quick up <файл>` (запрос пароля root). Полный туннель
  (`AllowedIPs = 0.0.0.0/0`), DNS меняется на время подключения.
* **SOCKS5-прокси** — без root: `127.0.0.1:1080` (userspace WireGuard внутри
  клиента). Адрес копируется кнопкой «Копировать SOCKS5».

При выходе из приложения клиент останавливается, а туннель (если поднимали мы)
снимается — иначе трафик ушёл бы в чёрную дыру.

## Как получаются TURN-креды

Клиент в режиме `-vk-auth=account` живёт с кредами **9 минут** и сам просит
свежие: в stdout приходит `VK_AUTH_REQUIRED|<hash>`. GUI отвечает строкой
`TURN_CREDS|<hash>|<base64(json)>` в stdin. Цепочка получения (порт
`VkApiJoin.kt` + `VkCallLiveness.kt`):

1. `POST login.<vk.ru|vk.com>/?act=web_token` с куками сессии → access_token;
2. `POST api.vk.ru/method/messages.getCallToken` → токен звонка + `api_base_url` OK;
3. `POST <ok>/fb.do auth.anonymLogin` → `session_key`;
4. `POST <ok>/fb.do vchat.joinConversationByLink` → `turn_server` (u/p/urls).

Креды кэшируются на 5 минут, чтобы не долбить API при повторных запросах.
При старте подключения creds берутся заранее и кладутся в `vk-creds-file`
(`…/run/<профиль>/vk-creds.json`), чтобы клиент стартовал сразу с рабочими
кредами.

Если VK запросит капчу, клиент шлёт `CAPTCHA_SOLVE|<mode>|<redirect_uri>|<token>` —
GUI открывает страницу капчи во вкладке VK и возвращает `CAPTCHA_RESULT|<token>`
(при таймауте — `error:timeout`, клиент повторит).

## Профили и ссылки

Создание профиля — **одна ссылка**, остальное подставляется само:

* `https://vk.com/call/join/<хеш>` — ссылка на звонок VK (понимаются также
  `m.vk.ru`, `vk.ru`, вариант без `https://`);
* «голый» хеш звонка, если ссылки под рукой нет;
* `wdtt://host:56000:56001:9000:пароль:хеш` — короткий ключ из Telegram-бота
  (порядок: хост, DTLS-порт, WG-порт, TUN-порт, пароль, хеш; клиенту нужны
  хост + DTLS-порт, остальное серверное);
* `qwdtt://config?name=…&peer=…&pass=…&hashes=…` — полный ключ
  (та же форма, что у Android-приложения).

Сервер, пароль, потоки, режим и маскировка берутся из текущего профиля —
заполнять руками не нужно. Повторная вставка той же ссылки не плодит
дубликаты: хеши объединяются в существующем профиле.

Экспорт — кнопка «Экспорт ссылки» на странице профилей. Ту же ссылку можно
открыть прямо в WebView (перехватывается `qwdtt://`-ссылка) либо вставить в
поле «Вставить».

Файлы:

* `~/.config/qwdtt-gui/profiles.json` — профили;
* `~/.config/qwdtt-gui/vk-session.json` — куки VK (0600);
* `~/.local/share/qwdtt-gui/cookies.sqlite` — постоянное хранилище кук WebKit2;
* `~/.local/share/qwdtt-gui/run/<профиль>/` — рабочий каталог клиента:
  `vk-creds.json`, `wg-turn.conf`.

## Поля профиля

| Поле | Значение |
|------|----------|
| Сервер | `host:порт` VPS (`-peer`) |
| Пароль | пароль подключения (`-password`) |
| Хеши VK | ссылки/хеши звонков через запятую (`-vk`) |
| Потоков | `-n` (в режиме аккаунта фактически ≤ 8 на ссылку — квота VK 10) |
| На ссылку | `-account-per-hash` (1–10) |
| Лок. порт | `-listen 127.0.0.1:<порт>` — сюда смотрит `Endpoint` из `wg-turn.conf` |
| Маскировка | `-obfs audio/video` |
| DNS VK | `-go-dns yandex/cloudflare/google/…` |
| Порт TURN | `-port` — **пусто = порт из creds VK**. Нужен только если TURN-сервер свой: жёстко заданный `9000` ломает обычные адреса VK (`3478`). |
| Транспорт | `-turn-transport` (авто/udp/tcp) |

## Проверено

```bash
python3 tests/test_supervisor.py   # супервизор: статистика, creds, капча, STOP
python3 tests/test_profiles.py     # ссылки: VK-URL, хеш, qwdtt://, наследование
```

Заглушка клиента `tests/stub_client.py` прогоняет весь протокол stdin/stdout
без сети и без VK.

## Диагностика

* **«не удалось получить токен VK»** — во вкладке VK не выполнен вход
  (нет `remixsid`). Войдите и нажмите «Сохранить сессию».
* **`turn_unreachable` / `TURN Allocate … failed`** — VK не отдаёт UDP-relay:
  проверьте, что в журнале адреса TURN берутся из creds VK, а не из поля
  «Порт TURN».
* **wg-quick не поднялся** — нужен `wireguard-tools`, `openresolv` и полагент
  (в KDE — `polkit-kde-agent`); вывод wg-quick попадает в журнал.
* **Туннель остался после падения** — GUI при старте покажет
  «wg-turn поднят», а при подключении переподнимет его заново.

## Лицензия

[MIT](LICENSE) — можно править, форкить и использовать свободно, если
сохранить упаковку авторства. Copyright (c) 2026 SlimSleep.

Отдельно: сам `wdtt-client` (бинарник в Releases) и серверная часть —
не этот репозиторий и распространяются на своих условиях.
