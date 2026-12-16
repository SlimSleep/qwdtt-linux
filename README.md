# qWDTT GUI — VPN через TURN-звонки VK (Linux)

Настольный клиент qWDTT для Linux: вход в VK **внутри приложения**, получение
TURN-кредов, профили подключений, системный VPN или SOCKS5 и живая статистика.
GUI — обёртка над `wdtt-client`; серверная часть — отдельный `wdtt-server`.

Стек: Python 3 + GTK3 + WebKit2 4.1/4.0 + `requests`, без pip-зависимостей.

## Быстрый старт

1. **Установите** (Arch/Manjaro, Debian/Ubuntu, Fedora, openSUSE):

   ```bash
   curl -fsSL https://github.com/SlimSleep/qwdtt-linux/raw/main/install.sh | bash
   ```

2. **Запустите** qWDTT из меню приложений или командой `qwdtt-gui`.
3. **Войдите в VK**: вкладка **VK** → войдите в аккаунт → «Сохранить сессию».
4. **Добавьте подключение**: вкладка **Профили** → «Добавить подключение…».
   Заполните вручную:
   * **Сервер** — `IP:56000` вашего VPS (DTLS-порт из qWDTT, по умолчанию 56000);
   * **Пароль** — пароль доступа qWDTT (не root/SSH и не пароль другой панели);
   * включите **«Создавать звонок VK автоматически»**.

   Ключ qWDTT вставлять **не обязательно** — он лишь удобный способ импорта
   готовых настроек. Без ключа работает тот же ручной профиль.
5. **Подключитесь**: вкладка **Подключение** → выберите режим → «Подключить».
   Дождитесь статуса **«Подключено (системный VPN)»** или адреса SOCKS5.

Проверка полного туннеля:

```bash
ip -4 route get 9.9.9.9   # должно быть dev wg-turn, а не eth0/wlan0
curl -4 https://ifconfig.me
```

> **Важно:** на VPS должен быть запущен именно `wdtt-server` из
> [qWDTT](https://github.com/SpaceNeuroX/proxy-turn-vk-android) — вкладка
> «Серверы» в Android-приложении или каталог `server/`. mrtt, csqtt и обычный
> WireGuard-сервер **не заменяют** его: DTLS может отвечать, но конфиг
> WireGuard такой сервер не выдаст.

## Если не подключается

Сначала посмотрите статус и последние строки вкладки **Журнал**.

| Статус / строка | Что значит |
|---|---|
| `WRAP_AUTH_TIMEOUT`, «Нет ответа» | Сервер не ответил на WRAP/DTLS. Проверьте IP:порт, пароль и что `wdtt-server` запущен. Это ещё не подключение. |
| «Сервер принял DTLS, но не выдал конфиг», `Ошибка конфига: EOF` | Пароль и WRAP подошли, но сервер закрыл сессию до выдачи `wg-turn.conf`. Смотрите журнал сервера: причина на его стороне. |
| «Доступ отклонён», `FATAL_AUTH` | Сервер явно отказал: неверный пароль, истёк срок, пароль привязан к другому устройству или исчерпан лимит. |
| «Клиент запущен, ждём WireGuard-конфиг…» | Процесс работает, но туннеля ещё нет. Весь трафик идёт напрямую. |
| «Подключено», но IP домашний | Проверьте `ip -4 route get 9.9.9.9`; отключите HTTP/SOCKS-прокси в браузере — это отдельная настройка. |

Если тот же пароль уже работает на Android, а Linux получает «Доступ
отклонён» или `EOF`, проверьте в журнале сервера `device_mismatch` и
«достиг лимита устройств». У созданного пароля по умолчанию лимит —
одно устройство, и телефон мог занять его первым. Создайте отдельный
пароль для Linux или увеличьте лимит устройств; адрес и порт менять не
нужно.

Команды на VPS:

```bash
sudo systemctl status wdtt --no-pager
sudo journalctl -u wdtt -n 300 --no-pager
sudo ss -lunp | grep -E ':(56000|56001)\b'
```

Если служба называется иначе, подставьте её имя. В журнале `wdtt-server`
ищите строки `[WRAP]`, `[WG]`, `GETCONF`, `DENIED` и `device_mismatch`.
Пароли и хеши звонков в публичный issue не выкладывайте.

## Обновление

Повторный запуск установщика обновляет приложение и `wdtt-client`. Профили,
вход в VK, журнал и рабочие файлы сохраняются; зависимости повторно не
ставятся. Перед обновлением закройте qWDTT.

```bash
curl -fsSL https://github.com/SlimSleep/qwdtt-linux/raw/main/install.sh | bash
```

То же явно:

```bash
curl -fsSL https://github.com/SlimSleep/qwdtt-linux/raw/main/install.sh | bash -s -- --update
```

## Удаление

Полное удаление приложения, клиента, ярлыка, профилей, кук VK, журнала и
рабочих файлов:

```bash
curl -fsSL https://github.com/SlimSleep/qwdtt-linux/raw/main/install.sh | bash -s -- --uninstall
```

Системные пакеты (GTK, WebKit2, WireGuard) остаются. Перед удалением
закройте qWDTT.

## Профили и ключи

Профиль можно заполнить вручную (сервер, пароль, автозвонок) или вставить
готовый ключ. Поддерживаются:

* `wdtt://connect?v=1&host=…&dtls=…&wg=…&local=…&password=…&hashes=…&name=…`
  — ключ из бота qWDTT;
* `wdtt://host:56000:56001:9000:пароль:хеш` — короткий ключ;
* `qwdtt://config?name=…&peer=…&pass=…&hashes=…` — полный ключ;
* ссылка на звонок VK (`https://vk.com/call/join/…`) или голый хеш.

Можно вставить **несколько ключей сразу** — через пробел, запятую перед
схемой, `;` или с новой строки. Целое сообщение бота тоже разбирается:
ссылка находится внутри текста. Кнопка **«Из файла…»** импортирует `.txt`.

### Автозвонок без хешей

Если хешей нет, включите **«Создавать звонок VK автоматически»**. При
подключении GUI:

1. вызовет `calls.start` и создаст пустую комнату VK;
2. возьмёт для неё TURN-креды и передаст клиенту обычный `-vk`;
3. сохранит `auto_call_hash`/`auto_call_id` и будет переиспользовать звонок;
4. при удалении профиля или выключении режима завершит созданный им звонок
   через `calls.forceFinish`.

Звонить никому не нужно. Вход в VK обязателен: без него VK не выдаёт
TURN-креды. Автозвонок не использует WebView/WebRTC, поэтому работает и там,
где страница звонков VK пишет «браузер устарел».

## Режимы подключения

* **Системный VPN (wg-quick)** — клиент пишет `wg-turn.conf`, GUI поднимает
  его через `pkexec wg-quick up <файл>` (запрос пароля root). Полный туннель
  IPv4 (`AllowedIPs = 0.0.0.0/0`), DNS не меняется. Мимо туннеля идут только
  адрес сервера, TURN-релеи VK и DNS-серверы клиента — для них добавляются
  хост-руты `/32`.
* **SOCKS5-прокси** — без root: `127.0.0.1:1080` (userspace WireGuard внутри
  клиента). Адрес копируется кнопкой «Копировать SOCKS5».

При выходе из приложения клиент останавливается, а туннель, поднятый GUI,
снимается.

## Как получаются TURN-креды

Клиент в режиме `-vk-auth=account` живёт с кредами 9 минут и сам просит
свежие: в stdout приходит `VK_AUTH_REQUIRED|<hash>`, GUI отвечает строкой
`TURN_CREDS|<hash>|<base64(json)>` в stdin. Цепочка:

1. `POST login.<vk.ru|vk.com>/?act=web_token` с куками сессии → access_token;
2. `POST api.vk.ru/method/messages.getCallToken` → токен звонка;
3. `POST <ok>/fb.do auth.anonymLogin` → `session_key`;
4. `POST <ok>/fb.do vchat.joinConversationByLink` → `turn_server` (u/p/urls).

Креды кэшируются на 5 минут. Если VK запросит капчу, клиент шлёт
`CAPTCHA_SOLVE|…`, GUI открывает страницу капчи во вкладке VK и возвращает
`CAPTCHA_RESULT|…`.

## Ручная установка

Зависимости (только системные, pip не нужен):

| Дистрибутив | Команда |
|---|---|
| Arch / Garuda | `sudo pacman -S python python-gobject python-requests gtk3 webkit2gtk-4.1 wireguard-tools iproute2` |
| Debian / Ubuntu | `sudo apt install python3 python3-gi python3-requests gir1.2-gtk-3.0 gir1.2-webkit2-4.1 wireguard-tools iproute2` |
| Fedora | `sudo dnf install python3 python3-gobject python3-requests gtk3 webkit2gtk4.1 wireguard-tools iproute` |

Поддерживаются WebKit2 **4.1** (libsoup3) и **4.0** (libsoup2.4). Если
пакета `…-4.1` нет (старые Debian/Ubuntu), поставьте `gir1.2-webkit2-4.0`;
`install.sh` сам пробует варианты и подбирает версию Soup.

Для замера скорости в SOCKS5 нужен PySocks (`python3-socks` в Debian/Ubuntu,
`python-pysocks` в Arch, `python3-pysocks` в Fedora) — необязательный пакет.
Для системного VPN нужен polkit-агент с графическим запросом пароля
(в KDE — `polkit-kde-agent`, в GNOME он уже есть).

### wdtt-client

GUI ищет бинарник в таком порядке:

1. переменная окружения `QWDTT_CLIENT`;
2. `../wdtt-client` и `./wdtt-client` рядом с репозиторием;
3. `~/.local/bin/wdtt-client`, `/usr/local/bin/`, `/usr/bin/`, `$PATH`.

Установщик скачивает `wdtt-client` из
**[GitHub Releases](https://github.com/SlimSleep/qwdtt-linux/releases)**.
Текущий релиз собран из qWDTT **v1.5.1** и совместим с сервером v1.5.1.
Вручную:

```bash
mkdir -p ~/.local/bin
curl -fL -o ~/.local/bin/wdtt-client \
  https://github.com/SlimSleep/qwdtt-linux/releases/latest/download/wdtt-client
chmod +x ~/.local/bin/wdtt-client
```

## Файлы и безопасность

* `~/.config/qwdtt-gui/profiles.json` — профили, включая пароли;
* `~/.config/qwdtt-gui/vk-session.json` — куки VK;
* `~/.local/share/qwdtt-gui/cookies.sqlite` — постоянные куки WebKit2;
* `~/.local/share/qwdtt-gui/gui.log` — журнал (ротация после 512 КБ);
* `~/.local/share/qwdtt-gui/run/<профиль>/` — `vk-creds.json`, `wg-turn.conf`.

Все секретные файлы создаются с правами `0600`, каталоги — `0700`, права
поджимаются при каждом старте. Из журнала вырезаются `-password`, `-vk`,
`-device-id`, `-vk-creds-file`, `Device ID:`, `VK_AUTH_REQUIRED`,
`TURN_CREDS`, `PrivateKey`; старые журналы чистятся при запуске. Адрес
сервера, имя профиля и публичный ключ WireGuard остаются для диагностики.

Перед `wg-quick` из `wg-turn.conf` удаляются чужие `PreUp/PostUp/PreDown/
PostDown`, `SaveConfig`, `Table`, `FwMark`; IP для хост-рутов проверяются
на формат `a.b.c.d`. Навигация во вкладке VK разрешает `http(s)`, `about`,
`data`, `blob`; `file://` и прочие схемы блокируются.

Известное ограничение: пароль и хеши звонков передаются клиенту аргументами
командной строки (`-password`, `-vk`), поэтому пока клиент работает, их
видно в `ps` другим пользователям машины. В журнале и файлах их нет.

## Что нового

### 1.07

* **Без дублирования ошибок**: после `Ошибка конфига: EOF`
  (`config-failed`) или `FATAL_AUTH` (`auth-error`) GUI больше не
  показывает через ~150 мс общий `no-reply` на строку `transport
  reader: EOF`. Точный статус и плашка («Нет конфига» / «Отказ»)
  сохраняются.
* Из подсказки `no-reply` убрана устаревшая фраза про пароль/порт из
  ключа qWDTT — ручной профиль с адресом, портом и паролем полностью
  поддерживается.
* Тесты супервизора проверяют, что `config-failed`/`auth-error` не
  дублируются и подавляют общий `no-reply`.
* Версия `1.07` видна в нижней строке состояния.

### 1.06

* **Честный статус при отказе сервера**: `FATAL_AUTH` показывает
  «Доступ отклонён» с причиной (пароль, привязка устройства, лимит), а
  `Ошибка конфига: EOF` — «Сервер принял DTLS, но не выдал конфиг» с
  подсказкой посмотреть журнал `wdtt-server`.
* **README проще**: сверху установка → вход в VK → ручной профиль →
  подключение; ключ qWDTT больше не выглядит обязательным.
* **`wdtt-client` обновлён до qWDTT v1.5.1** — тот же протокол, что у
  актуального сервера.
* Версия `1.06` видна в нижней строке состояния.

### 1.05

* Первый `WRAP_AUTH_TIMEOUT` переводит плашку в «Нет ответа» и пишет, что
  `wg-turn` не поднят и трафик идёт напрямую.
* Из обхода убраны `1.1.1.1`/`8.8.8.8`; после `wg-quick up` GUI проверяет
  `ip -4 route get 9.9.9.9`.

### 1.04

* Журнал очищается от device-id и служебных строк VK; старые журналы
  чистятся при запуске.

### 1.03

* Убрана кнопка «VK Calls»: WebKitGTK без WebRTC не открывает страницу
  звонков. Для VPN используется автозвонок через API.

### 1.02

* Автоматический звонок VK через `calls.start`; хеши вручную не нужны.
* Свои кнопки окна и современный User-Agent в WebView.

## Проверено

```bash
python3 tests/test_supervisor.py   # статистика, creds, капча, no-reply, config-failed, auth-error
python3 tests/test_profiles.py     # ссылки: VK-URL, хеш, qwdtt://, wdtt://, сообщение бота
python3 tests/test_vkapi.py        # vk-session.json и права на куки
python3 tests/test_logs.py         # вычистка паролей, device-id и хешей из журнала
python3 tests/test_vpn.py          # wg-turn.conf: хуки, права, IP, полный туннель
python3 tests/test_theme.py        # CSS темы
bash tests/test_install.sh         # install.sh: синтаксис и шаги установки
```

## Лицензия

[MIT](LICENSE) — можно править, форкать и использовать свободно, если
сохранить упаковку авторства. Copyright (c) 2026 SlimSleep.

Сам `wdtt-client` и серверная часть qWDTT — не этот репозиторий и
распространяются на своих условиях.
