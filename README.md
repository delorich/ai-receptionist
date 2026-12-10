# ИИ-администратор для салонов, кафе и клиник

Чат-бот, который отвечает клиентам в Telegram, WhatsApp и Instagram Direct: называет цены строго по прайсу, находит свободные окна, записывает, напоминает и зовёт человека, когда вопрос выходит за рамки прайса. Отвечает по-русски и по-казахски.

Это публичная обезличенная версия рабочего проекта. Ядро, адаптеры каналов и тесты взяты из оригинала; данные бизнесов, ключи и переписка не публикуются. Демо идёт на вымышленном салоне «Лаванда» с имитацией модели, поэтому запускается **без ключей и без интернета**.

## Цифры

Только то, что можно проверить или что взято из рабочей версии.

| | |
|---|---|
| Оригинал | 32 модуля, 4 814 строк |
| Тесты Telegram-канала | 43 проверки |
| Время ответа в рабочей версии | 1,3–1,8 с |
| Персональные демо | подготовлены для 24 бизнесов, 14 разосланы |
| Языки | русский, казахский |
| Тесты в этом репозитории | 188 проверок в 9 файлах, все проходят без сети |

В репозиторий вошли ядро (`src/core`), три адаптера (`src/channels`), демо и тесты. Остальное из оригинала (служебные скрипты, данные бизнесов) не публикуется.

## Как это устроено

```mermaid
flowchart LR
    TG[Telegram] --> AD[Адаптер канала]
    WA[WhatsApp, Baileys] --> AD
    IG[Instagram Direct, вебхуки Meta] --> AD
    AD -->|POST /handle, X-Api-Key| API[core/api.py]
    API --> H[brain.handle]
    H --> SP[Системный промпт:<br/>прайс, график, FAQ,<br/>свободные окна, записи клиента]
    SP --> Q[Очередь моделей<br/>Gemini / Gemma]
    Q --> G{Страж ответа}
    G -->|ок| ACT[запись / отмена / передача человеку]
    G -->|сумма или скидка не из прайса| MGR[фраза администратора + handoff]
    ACT --> AD
    MGR --> AD
    ACT -.->|событие| OWN[Уведомление владельцу в Telegram]
    MGR -.->|событие| OWN
```

Ядро одно, адаптеры тонкие: приняли сообщение, спросили ядро, отправили ответ. Расписание, запись и защита от выдуманных цен живут в ядре, поэтому поведение одинаково во всех каналах.

### Очередь моделей

Бесплатные ключи Gemini ограничены по запросам в минуту на каждую модель, а Google иногда отвечает 429 и 503. Поэтому `brain.gemini()` работает как очередь с пулом из пяти моделей (`gemini_pool` в конфиге):

```mermaid
sequenceDiagram
    participant H as brain.handle
    participant P as пул моделей
    participant A as модель A
    participant B as модель B
    H->>P: взять свободную модель
    P->>A: запрос (лимит RPM учтён)
    Note over A: ответа нет дольше gemini_hedge_sec
    P->>B: дубль на ДРУГУЮ модель
    B-->>H: ответ (первый победил)
    Note over A: 429 или 503 → модель остывает<br/>(PerDay → до часа)
```

- На каждую модель свой лимит запросов в минуту; когда все заняты, запрос ждёт в очереди, а не получает отказ.
- После 429 модель «остывает» на время из `retryDelay`, после суточного лимита (`PerDay`) на час, после 503 на 2 секунды, после прочих ошибок на 15.
- Если ответа нет за `gemini_hedge_sec`, уходит дубль на другую модель, берётся первый ответ. В `config.example.json` порог 4 с (в коде значение по умолчанию 6 с).
- Запросы Gemma идут без `thinkingConfig`, который она не знает.
- Если за `gemini_deadline_sec` никто не ответил, клиент получает вежливое «небольшая техническая заминка», а причины сбоев пишутся в журнал.

### Проверка ответа

Модель возвращает JSON по схеме (`reply`, `action`, услуга, мастер, дата, время, имя, телефон), и ядро не верит ему на слово.

- **Страж цен.** `reply_violates` собирает все числа из прайса и FAQ. Если в ответе есть сумма с валютой или процентом, которых там нет, либо слова «скидка», «подарок», «рассрочка», «итого» без опоры на данные бизнеса, ответ подменяется нейтральной фразой администратора, владельцу уходит handoff.
- **Вопросы про скидки и суммы.** Модель получает скрытую подсказку «ничего не обещай, назови только то, что есть в FAQ, продолжи разговор», а владелец получает handoff (не чаще раза в час на клиента).
- **Запись проверяет ядро.** Услуга, мастер, формат даты, телефон (от 10 цифр), график и пересечения с чужими записями. Если запись отклонена, модель получает причину отказа и формирует ответ заново (одна повторная попытка). Повтор подтверждения не создаёт дубль.
- **Лимит на чат**: 20 сообщений в минуту и 300 в сутки, дальше ответ без вызова модели.

## Запустить демо за минуту

Нужен только Python 3.9+ (проверено на 3.12), сторонних пакетов нет.

```
git clone https://github.com/delorich/ai-receptionist && cd ai-receptionist
py -X utf8 demo/run_demo.py          # Windows;  python3 demo/run_demo.py  на Linux и macOS
py -X utf8 tests/run_all.py          # все тесты
```

`run_demo.py` прогоняет семь сценариев на настоящем ядре: цена, окна и запись; вопрос на казахском; занятое время; скидка; выдуманная цена модели (её ловит страж); отмена; очередь моделей на поддельных ответах Google (429, медленная модель, дубль).

Время в выводе демо относится к локальной обработке, а не к модели: ответ имитации приходит мгновенно. Данные демо создаются во временной папке, в репозитории ничего не пишется.

## Тесты

Сети и ключей не нужно, каналы проверяются на локальных имитациях Telegram Bot API, Graph API Instagram и ядра.

| Файл | Что проверяет | Проверок |
|---|---|---|
| `test_telegram_client.py` | привязка владельца, диалог, казахский, пауза после ответа владельца, Telegram Business, напоминания, offset | 43 |
| `test_instagram.py` | подпись вебхука, дедупликация, эхо владельца, окно 24 ч, резка по 1000 байт, продление токена, тестовый режим | 43 |
| `test_booking.py` | график, пересечения, подбор мастера, дубли, отмена, напоминания, лимит сообщений | 27 |
| `test_checkpoints.py` | страж цен, скидки, handoff раз в час | 20 |
| `test_model_pool.py` | RPM, остывание, дубль при задержке, срок, разбор ответа Gemini | 20 |
| `test_security.py` | ключ API, Content-Type, блокировка перебора кода владельца, Business от чужого id | 13 |
| `test_demo.py` | демо целиком | 8 |
| `test_ig_setup.py` | первичная настройка Instagram без утечки секретов | 8 |
| `test_core_reminders.py` | напоминания не путаются между каналами | 6 |

Не покрыто автотестами: Node.js-адаптер WhatsApp и работа с настоящими API Telegram, Meta и Google (здесь только имитации).

## Структура

```
src/core/brain.py        ядро: промпт, окна, запись, очередь моделей, страж ответа
src/core/api.py          HTTP API ядра (/handle, /reminders, /health), ключ X-Api-Key
src/channels/            chan_common.py, telegram_client/, instagram/, wa_client/
demo/                    вымышленный салон «Лаванда», имитация модели, run_demo.py
tests/                   тесты и имитации внешних API
docs/CHANNELS.md         подключение каналов
config.example.json      пример настроек (ключи только плейсхолдеры)
```

## Свой бизнес и настоящая модель

1. Скопируйте `config.example.json` в `config.json` и впишите `gemini_api_key` (или задайте переменную `GEMINI_API_KEY`).
2. Положите описание бизнеса в `businesses/<id>.json` по образцу `demo/businesses/lavanda.json`.
3. Запустите `py -X utf8 src/core/api.py` и нужный адаптер, см. [docs/CHANNELS.md](docs/CHANNELS.md).

Корень данных переопределяется переменной `AIADMIN_HOME`. `config.json`, `data/`, токены и состояния каналов исключены через `.gitignore`.

## Лицензия

MIT, см. [LICENSE](LICENSE).

---

# English summary

**AI receptionist for salons, cafés and clinics.** A chatbot for Telegram, WhatsApp and Instagram Direct that answers in Russian and Kazakh, quotes prices strictly from the business's price list, finds free slots, books, reminds 24 h and 2 h ahead, and hands off to a human when a question falls outside the data.

This is a public, anonymised version of a working project. The core, channel adapters and tests come from the original; business data, keys and conversations are not published. The demo runs on a fictional salon ("Lavanda") with a mocked model, so it needs **no API keys and no internet**.

**Facts.** The original has 32 modules and 4,814 lines. The Telegram channel has 43 tests. Replies take 1.3–1.8 s in the working version. Personal demos were prepared for 24 businesses, 14 of them sent out. This repository contains the core, three channel adapters, the demo and 188 checks in 9 test files.

**Model queue.** `brain.gemini()` keeps a pool of five Gemini/Gemma models, each with its own requests-per-minute budget. A model that returns 429/503 cools down; if a model is slow, a duplicate request goes to a *different* model and the first answer wins; if every model is busy the request waits in a queue; if nothing answers before the deadline the customer gets a polite fallback.

**Reply validation.** A guard compares every amount and discount in the model's reply with the price list and FAQ. A reply that quotes a sum or discount not present in the data is replaced with a neutral "the administrator will confirm" message and the owner is notified. Booking is validated by the core (service, master, date format, phone, working hours, overlaps); on rejection the model gets the reason and regenerates its reply once.

**Run the demo in a minute** (Python 3.9+, no dependencies):

```
py -X utf8 demo/run_demo.py     # python3 demo/run_demo.py on Linux/macOS
py -X utf8 tests/run_all.py
```

Not covered by automated tests: the Node.js WhatsApp adapter and the live Telegram, Meta and Google APIs (only local mocks are used). MIT licensed.
