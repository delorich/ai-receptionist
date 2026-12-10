# Подключение каналов

Все адаптеры тонкие: принимают сообщение клиента, вызывают ядро (`POST /handle`, заголовок `X-Api-Key`)
и отправляют ответ обратно. Логика записи, график и прайс живут только в ядре (`src/core/brain.py`).

Ядро: `py -X utf8 src/core/api.py` слушает `127.0.0.1:8765`. Секрет API создаётся при первом запуске
в `data/api_secret.txt` и читается адаптерами оттуда (в репозиторий не попадает).

## Telegram (`src/channels/telegram_client/bot.py`)

`py -X utf8 -u src/channels/telegram_client/bot.py <biz_id>`

- Токен бота: `src/channels/telegram_client/clients/<biz_id>.token` (одна строка из @BotFather).
- Владелец привязывается один раз: бот кладёт одноразовый код в `clients/<biz_id>.owner_code.txt`,
  владелец открывает ссылку или пишет `/owner КОД`. После 5 неверных попыток uid блокируется на сутки.
- Запись, отмена и «нужен человек» приходят владельцу. Ответ владельца (reply) уходит клиенту, бот молчит в чате 3 часа.
  `/bot` ответом возвращает бота, `/pause` ставит паузу.
- Режим Telegram Business: бот отвечает в личных чатах владельца; если владелец написал сам, пауза 3 часа.
- Напоминания клиентам за 24 ч и 2 ч.

## Instagram Direct (`src/channels/instagram/`)

1. Положите «Instagram app secret» в `src/channels/instagram/app_secret.txt`, токен из «Generate token»
   в `src/channels/instagram/clients/<biz_id>.token.txt`.
2. `py -X utf8 src/channels/instagram/ig_setup.py <biz_id> [--test-mode]` создаст `app.json` и `clients/<biz_id>.json`,
   подпишет аккаунт на вебхуки `messages, messaging_postbacks` и удалит `.txt` с секретами.
3. `py -X utf8 -u src/channels/instagram/server.py` (порт 8770) и HTTPS-туннель до него. В Meta укажите
   Callback URL `https://<туннель>/ig/webhook` и Verify token из вывода `ig_setup.py`.

Что делает сервер: проверка подписи `X-Hub-Signature-256`, быстрый `200`, дедупликация по `mid`,
эхо владельца из приложения Instagram ставит паузу 3 часа, текст режется на части до 1000 байт,
напоминания уходят только внутри 24-часового окна Meta (иначе владельцу приходит «напомните сами»),
долгий токен продлевается раз в ~20 дней. `test_mode` отвечает только тем, кто написал `#тест`.

## WhatsApp (`src/channels/wa_client/index.mjs`)

`cd src/channels/wa_client && npm install && node index.mjs <biz_id> <номер_клиента>`

Первый запуск печатает код привязки устройства (WhatsApp, «Связанные устройства», «Привязка по номеру телефона»).
Группы и статусы игнорируются, если владелец ответил с телефона, бот молчит 3 часа. Адаптер на Node.js
в репозитории автотестами не покрыт.

## Бизнес

Один бизнес = один файл `businesses/<biz_id>.json` (пример: `demo/businesses/lavanda.json`):
услуги, цены, мастера, график, FAQ, тон. Всё, что бот может говорить о ценах, берётся отсюда.
