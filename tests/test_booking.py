"""Ядро записи: график, пересечения, подбор мастера, дубли, отмена, напоминания, поведение стража при записи.
Модель — MockModel (demo/mock_model.py), сети и ключей нет.   py -X utf8 tests/test_booking.py"""
import datetime as dt, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from demo.sandbox import make_home  # noqa: E402
make_home("book_")
from core import brain  # noqa: E402
from demo.mock_model import MockModel  # noqa: E402

BIZ = "lavanda"
OK, FAIL = [], []


def check(name, cond, info=""):
    (OK if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + ("" if cond else f"  {info}"))


biz = brain.business(BIZ)
today = brain.now().date()
workday = next(today + dt.timedelta(days=i) for i in range(2, 10) if (today + dt.timedelta(days=i)).weekday() != 6)
sunday = next(today + dt.timedelta(days=i) for i in range(1, 8) if (today + dt.timedelta(days=i)).weekday() == 6)
at = lambda day, hhmm: dt.datetime.combine(day, dt.time(*map(int, hhmm.split(":"))), brain.TZ)  # noqa: E731

print("1. График и пересечения")
check("рабочий день, время внутри графика -> можно", brain.slot_ok(biz, "Айгерим", at(workday, "14:00"), 60))
check("воскресенье (выходной) -> нельзя", not brain.slot_ok(biz, "Айгерим", at(sunday, "14:00"), 60))
check("до открытия -> нельзя", not brain.slot_ok(biz, "Айгерим", at(workday, "09:00"), 60))
check("услуга не влезает до закрытия -> нельзя", not brain.slot_ok(biz, "Айгерим", at(workday, "19:00"), 90))
check("прошедшее и «через 10 минут» -> нельзя", not brain.slot_ok(biz, "Айгерим", brain.now() + dt.timedelta(minutes=10), 60))
check("_ranges склеивает подряд идущие часы",
      brain._ranges(["10:00", "11:00", "12:00", "15:00"], 60) == "начало в любой час с 10:00 до 12:00 включительно; начало в 15:00")
check("в сетке окон на неделю есть «выходной»", "выходной" in brain.free_slots_text(biz))

print("2. Запись через диалог")
brain.MODEL = MockModel(BIZ)
day_word = {0: "в понедельник", 1: "во вторник", 2: "в среду", 3: "в четверг", 4: "в пятницу", 5: "в субботу"}[workday.weekday()]
iso = workday.isoformat()


def talk(chat, *msgs):
    r = None
    for m in msgs:
        r = brain.handle(BIZ, chat, m)
    return r


r = talk("c1", f"Запишите на маникюр с гель-лаком {iso} в 14:00 к Айгерим", "Алия, 87000000001")
b = [x for x in brain.bookings(BIZ) if x["chat"] == "c1"]
check("создана одна активная запись нужной услуги и мастера", len(b) == 1 and b[0]["status"] == "active" and b[0]["master"] == "Айгерим"
      and b[0]["service"] == "Маникюр с гель-лаком" and b[0]["start"].startswith(f"{iso}T14:00"), (r, b))
check("владельцу ушло событие booking", [e["type"] for e in r["events"]] == ["booking"])
check("напоминания: пока не отправлены", b[0]["reminded"] == [])

print("3. Занято: другой клиент на то же время к тому же мастеру")
brain.MODEL = MockModel(BIZ, careless=True)
r = talk("c2", f"Запишите на маникюр с гель-лаком {iso} в 14:00 к Айгерим, Дина, 87000000002")
check("вторая запись не создана", len([x for x in brain.bookings(BIZ) if x["chat"] == "c2"]) == 0)
check("клиенту предложено другое время (повторная попытка модели)", "уже занято" in r["reply"] and "Могу предложить" in r["reply"], r["reply"])
brain.MODEL = MockModel(BIZ)
r = talk("c3", f"Запишите на маникюр с гель-лаком {iso} в 14:00, Мария, 87000000003")
b3 = [x for x in brain.bookings(BIZ) if x["chat"] == "c3"]
check("без выбора мастера ядро берёт свободного (Дану), а не отказывает", len(b3) == 1 and b3[0]["master"] == "Дана", b3)

print("4. Правила _try_book")
ev = []
base = {"service": "Укладка", "master": "", "date": iso, "time": "11:00", "client_name": "Тест", "client_phone": "87000000004"}
check("одна мастер у услуги -> выбирается сама", brain._try_book(biz, "t1", dict(base), ev) is None and brain.bookings(BIZ)[-1]["master"] == "Сауле")
check("то же подтверждение повторно -> не дублируется, ошибки нет",
      brain._try_book(biz, "t1", dict(base), []) is None and sum(1 for x in brain.bookings(BIZ) if x["chat"] == "t1") == 1)
check("сокращённое имя мастера распознаётся", brain._try_book(biz, "t2", dict(base, service="Педикюр", master="Дан", time="17:00"), []) is None)
check("неизвестная услуга -> причина отказа", "не найдена" in brain._try_book(biz, "t3", dict(base, service="Массаж"), []))
check("короткий телефон -> просим номер", "телефон" in brain._try_book(biz, "t3", dict(base, client_phone="123"), []))
check("кривая дата -> причина отказа", "формате" in brain._try_book(biz, "t3", dict(base, date="завтра"), []))
check("чужой мастер для услуги -> перечень допустимых", "должен быть одним из" in brain._try_book(biz, "t3", dict(base, service="Педикюр", master="Сауле"), []))
check("воскресенье -> «недоступно»", "недоступно" in brain._try_book(biz, "t3", dict(base, date=sunday.isoformat()), []))

print("5. Отмена и напоминания")
brain.MODEL = MockModel(BIZ)
r = talk("c1", "Хочу отменить запись")
check("запись отменена, владельцу ушло cancel", [e["type"] for e in r["events"]] == ["cancel"]
      and [x["status"] for x in brain.bookings(BIZ) if x["chat"] == "c1"] == ["cancelled"])
r = talk("c9", "Хочу отменить запись")
check("нет активных записей -> честный ответ без события", r["events"] == [] and "не нашла" in r["reply"])
soon = dt.datetime.now(brain.TZ) + dt.timedelta(hours=1.5)
bs = brain.bookings(BIZ)
bs.append({"id": "rem1", "chat": "tg777", "service": "Укладка", "master": "Сауле", "start": soon.isoformat(), "duration": 60,
           "name": "Р", "phone": "1", "status": "active", "created": "", "reminded": []})
brain.jsave(brain._p("data", f"bookings_{BIZ}.json"), bs)
got = brain.due_reminders(BIZ)
check("запись через 1,5 ч: уходят напоминания 24 ч и 2 ч", sorted(t for t, x in got if x["id"] == "rem1") == ["24h", "2h"])
check("повторно не напоминаем", not [1 for t, x in brain.due_reminders(BIZ) if x["id"] == "rem1"])

print("6. Лимит сообщений и история")
calls = []
brain.MODEL = lambda s, h: calls.append(1) or {"reply": "ок", "action": "none"}
rs = [brain.handle(BIZ, "flood", f"м{i}")["reply"] for i in range(22)]
check("20 сообщений в минуту доходят до модели, дальше — вежливая пауза", len(calls) == 20 and "очень часто" in rs[20] and "очень часто" in rs[21])
for i in range(30):
    brain.handle(BIZ, "hist", f"сообщение {i}")
h = brain.jload(brain._p("data", f"history_{BIZ}.json"), {})["hist"]
check(f"история чата обрезается до {brain.HIST_MAX}", len(h) == brain.HIST_MAX)

print(f"\nPASS {len(OK)}, FAIL {len(FAIL)}")
sys.exit(1 if FAIL else 0)
