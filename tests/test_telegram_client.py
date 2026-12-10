"""Тест Telegram-канала клиента на имитации (без реального Telegram и без Gemini).
py -X utf8 tests/test_telegram_client.py"""
import io, os, sys, tempfile, time, contextlib, threading, datetime as dt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import mocks  # noqa: E402
sys.path.insert(0, ROOT)
from demo.sandbox import make_home  # noqa: E402
HOME = make_home("tgc_")

core, tg = mocks.Core(), mocks.Telegram()
TMP = tempfile.mkdtemp(prefix="tgc_test_")
os.environ.update(CORE_URL=core.url, TG_API_BASE=tg.url, TG_CLIENTS_DIR=TMP)
sys.path.insert(0, os.path.join(ROOT, "src", "channels", "telegram_client"))
sys.path.insert(0, os.path.join(ROOT, "src", "channels"))
import bot as tgbot  # noqa: E402

BIZ = "lavanda"
CLIENT, CLIENT_KZ, OWNER = 5001, 5002, 7001
OK, FAIL = [], []


def check(name, cond):
    (OK if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name)


def msg(chat, text, uid=None, reply_to=None, lang="ru", typ="private", **extra):
    m = {"message_id": int(time.time() * 1000) % 10**6, "chat": {"id": chat, "type": typ},
         "from": {"id": uid or chat, "first_name": f"U{chat}", "username": f"user{chat}", "language_code": lang}, **extra}
    if text is not None:
        m["text"] = text
    if reply_to:
        m["reply_to_message"] = {"message_id": reply_to}
    return {"message": m}


out = io.StringIO()
with contextlib.redirect_stdout(out):
    b = tgbot.Bot(BIZ, token=tg.token)
log1 = out.getvalue()

print("1. Привязка владельца")
code_file = os.path.join(TMP, f"{BIZ}.owner_code.txt")
check("код владельца лежит в файле", os.path.exists(code_file))
code = b.st.d["owner_code"]
check("в файле есть команда с кодом", f"/owner {code}" in open(code_file, encoding="utf-8").read())
check("код не попал в лог", code not in log1)
b.on_update(msg(OWNER, "/owner 000000" if code != "000000" else "/owner 111111"))
check("неверный код отклонён", OWNER not in b.st.d["owners"] and "не подошёл" in tg.sent(OWNER)[-1]["text"])
b.on_update(msg(OWNER, f"/owner {code}"))
check("верный код -> владелец", OWNER in b.st.d["owners"])
check("файл кода удалён, код одноразовый", not os.path.exists(code_file) and b.st.d["owner_code"] == "")

b.st.d["owners"].remove(OWNER); b.st.d["owner_code"] = "424242"; b.me = {"username": "test_biz_bot"}; b.write_owner_file()
check("ссылка в одно нажатие в файле", "https://t.me/test_biz_bot?start=own424242" in open(code_file, encoding="utf-8").read())
b.on_update(msg(OWNER, "/start own424242"))
check("ссылка ?start=own<код> -> владелец", OWNER in b.st.d["owners"] and not os.path.exists(code_file))

print("2. Диалог клиента через ядро (рус)")
tg.clear(); core.clear()
b.on_update(msg(CLIENT, "/start"))
check("/start -> приветствие на русском", "Здравствуйте" in tg.sent(CLIENT)[-1]["text"])
b.on_update(msg(CLIENT, "Сколько стоит маникюр?"))
h = core.find("/handle")
check("ядро вызвано с chat_key tgc<chat>", h and h[-1][2]["chat_key"] == f"tgc{CLIENT}" and h[-1][2]["biz_id"] == BIZ)
check("ответ ядра ушёл клиенту", tg.sent(CLIENT)[-1]["text"].startswith(f"AI[tgc{CLIENT}]"))
check("перед ответом 'печатает'", bool(tg.find("/sendChatAction")))

print("3. Казахский")
b.on_update(msg(CLIENT_KZ, "/start", lang="kk"))
check("/start с языком kk -> приветствие на казахском", "Сәлеметсіз бе" in tg.sent(CLIENT_KZ)[-1]["text"])
b.on_update(msg(CLIENT_KZ, "Сәлеметсіз бе, тұрақ бар ма?"))
check("язык чата запомнен как kz", b.st.lang(CLIENT_KZ) == "kz")
core.down = True
b.on_update(msg(CLIENT_KZ, "Ертең бос уақыт бар ма?"))
core.down = False
check("ядро упало -> вежливый ответ на казахском", "техникалық" in tg.sent(CLIENT_KZ)[-1]["text"])
check("и владелец предупреждён", "Ядро не ответило" in tg.sent(OWNER)[-1]["text"])
b.on_update(msg(CLIENT_KZ, None, photo=[{"file_id": "x"}]))
check("фото без подписи -> 'только текст' на казахском", "тек мәтінді" in tg.sent(CLIENT_KZ)[-1]["text"])

print("4. Запись / отмена / человек -> владельцу")
tg.clear()
b.on_update(msg(CLIENT, "Да, запиши меня на 15:00, Алия 87000000001"))
ow = tg.sent(OWNER)
check("владелец получил '✅ Новая запись' с именем клиента", ow and "Новая запись" in ow[-1]["text"] and f"@user{CLIENT}" in ow[-1]["text"])
b.on_update(msg(CLIENT, "Хочу отменить запись"))
check("владелец получил '❌ Отмена'", "Отмена" in tg.sent(OWNER)[-1]["text"])
b.on_update(msg(CLIENT, "Позовите человека, у меня жалоба"))
handoff = tg.sent(OWNER)[-1]
check("владелец получил '🙋 Нужен человек'", "Нужен человек" in handoff["text"])
notif_id = tg.mid  # message_id последнего уведомления владельцу

print("5. Владелец ответил сам -> пауза 3 ч")
tg.clear(); core.clear()
b.on_update(msg(OWNER, "Добрый день, это управляющая, сейчас решим!", reply_to=notif_id))
check("ответ владельца ушёл клиенту", tg.sent(CLIENT) and tg.sent(CLIENT)[-1]["text"].startswith("Добрый день, это управляющая"))
check("чат клиента на паузе ~3 ч", b.st.paused(CLIENT) and 2.9 * 3600 < b.st.d["paused"][str(CLIENT)] - time.time() <= 3 * 3600)
tg.clear(); core.clear()
b.on_update(msg(CLIENT, "Спасибо, жду"))
check("во время паузы ИИ молчит (ядро не вызвано)", not core.find("/handle") and not tg.sent(CLIENT))
fwd = tg.sent(OWNER)
check("сообщение клиента переслано владельцу", fwd and "Спасибо, жду" in fwd[-1]["text"])
fwd_id = tg.mid
b.on_update(msg(OWNER, "/bot", reply_to=fwd_id))
check("/bot ответом -> пауза снята", not b.st.paused(CLIENT))
b.on_update(msg(CLIENT, "А парковка есть?"))
check("после /bot ИИ снова отвечает", tg.sent(CLIENT)[-1]["text"].startswith("AI["))
b.on_update(msg(OWNER, "/pause", reply_to=fwd_id))
check("/pause ответом -> пауза без сообщения клиенту", b.st.paused(CLIENT))
b.st.resume(CLIENT)
tg.clear(); core.clear()
b.on_update(msg(OWNER, "Привет, хочу проверить бота"))
check("обычное сообщение владельца (не ответ) = тест как клиент", core.find("/handle") and core.find("/handle")[-1][2]["chat_key"] == f"tgc{OWNER}")
tg.blocked.add(str(CLIENT))
b.on_update(msg(OWNER, "Вы тут?", reply_to=fwd_id))
check("клиент заблокировал бота -> владелец узнал", "Не получилось" in tg.sent(OWNER)[-1]["text"])
tg.blocked.clear()

print("6. Группы игнорируются")
core.clear()
b.on_update(msg(-100500, "Сколько стоит?", uid=CLIENT, typ="supergroup"))
check("сообщение из группы не идёт в ядро", not core.find("/handle"))

print("7. Напоминания 24 ч / 2 ч (только свои чаты tgc)")
tg.clear()
core.reminders = [
    {"chat": f"tgc{CLIENT}", "tag": "24h", "biz_name": "Лаванда", "service": "Маникюр", "master": "Айгерим", "at": "20.11 15:00", "text": "x"},
    {"chat": f"tgc{CLIENT_KZ}", "tag": "2h", "biz_name": "Лаванда", "service": "Маникюр", "master": "Айгерим", "at": "20.11 15:00", "text": "x"},
    {"chat": "wa77001112233", "tag": "2h", "biz_name": "Лаванда", "service": "Маникюр", "master": "Айгерим", "at": "20.11 15:00", "text": "x"},
]
b.reminders_once()
r1, r2 = tg.sent(CLIENT), tg.sent(CLIENT_KZ)
check("напоминание за 24 ч клиенту (рус)", r1 and "завтра" in r1[-1]["text"] and "Лаванда" in r1[-1]["text"])
check("напоминание за 2 ч клиенту (каз)", r2 and "2 сағаттан кейін" in r2[-1]["text"])
check("WhatsApp-напоминание не тронуто", any(r["chat"].startswith("wa") for r in core.reminders) and len(tg.sent()) == 2)

print("8. Telegram Business (Premium владельца)")
BOWNER, BCLIENT = 8001, 8002
tg.clear(); core.clear()
b.st.d["owners"].append(BOWNER)  # Business-подключение принимается только от привязанного через /owner
b.on_update({"business_connection": {"id": "BC1", "user": {"id": BOWNER, "first_name": "Owner"}, "user_chat_id": BOWNER,
                                     "date": 0, "rights": {"can_reply": True}, "is_enabled": True}})
check("подключение сохранено (владелец уже привязан)", "BC1" in b.st.d["biz_conn"] and BOWNER in b.st.d["owners"])


def bmsg(chat, uid, text, bot=False):
    m = {"message_id": 1, "business_connection_id": "BC1", "chat": {"id": chat, "type": "private"},
         "from": {"id": uid, "first_name": "X"}, "text": text}
    if bot:
        m["sender_business_bot"] = {"id": 999}
    return {"business_message": m}


b.on_update(bmsg(BCLIENT, BCLIENT, "Здравствуйте, есть окно на завтра?"))
s = tg.sent(BCLIENT)
check("ответ в личке владельца через business_connection_id", s and s[-1].get("business_connection_id") == "BC1")
b.on_update(bmsg(BCLIENT, BOWNER, "ответ бота", bot=True))
check("сообщение, отправленное ботом, не ставит паузу", not b.st.paused(BCLIENT))
b.on_update(bmsg(BCLIENT, BOWNER, "Здравствуйте! Это Айгерим, сейчас посмотрю"))
check("владелец написал сам -> пауза 3 ч", b.st.paused(BCLIENT))
core.clear()
b.on_update(bmsg(BCLIENT, BCLIENT, "Хорошо"))
check("в паузе бот в личке владельца молчит", not core.find("/handle"))
core.reminders = [{"chat": f"tgc{BCLIENT}", "tag": "2h", "biz_name": "Лаванда", "service": "Маникюр", "master": "Айгерим", "at": "20.11 15:00", "text": "x"}]
tg.clear(); b.reminders_once()
check("напоминание в business-чат идёт через подключение", tg.sent(BCLIENT) and tg.sent(BCLIENT)[-1].get("business_connection_id") == "BC1")
b.on_update({"business_connection": {"id": "BC1", "user": {"id": BOWNER}, "user_chat_id": BOWNER, "date": 0, "is_enabled": False}})
check("отключение Business убирает подключение", "BC1" not in b.st.d["biz_conn"])

print("9. Цикл getUpdates + токен не в логах")
core.clear(); tg.clear()
tg.updates = [{"update_id": 41, **msg(CLIENT, "Во сколько вы открываетесь?")}]
b.st.d["offset"] = 0
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    th = threading.Thread(target=b.run, daemon=True); th.start()
    for _ in range(50):
        if core.find("/handle"):
            break
        time.sleep(0.1)
    time.sleep(0.3)
check("апдейт из getUpdates обработан", bool(core.find("/handle")))
check("offset сохранён (апдейт не обработается дважды)", b.st.d["offset"] == 42)
check("токен не встречается в логах", tg.token not in buf.getvalue() + log1 + out.getvalue())

print(f"\nИТОГ Telegram-канал: {len(OK)} ок, {len(FAIL)} провал")
for f in FAIL:
    print("  ПРОВАЛ:", f)
sys.exit(1 if FAIL else 0)
