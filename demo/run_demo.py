"""Демо за минуту, без ключей и интернета:  py -X utf8 demo/run_demo.py

Гоняет НАСТОЯЩЕЕ ядро (src/core/brain.py: расписание, запись, страж ответа, события владельцу, напоминания)
с имитацией модели (demo/mock_model.py) на вымышленном салоне «Лаванда». Данные — во временной папке.
Последний блок показывает очередь моделей на поддельных ответах Google: 429, медленная модель, дубль на другую.
"""
import datetime as dt
import io
import json
import os
import sys
import time
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from demo.sandbox import make_home  # noqa: E402


def _when_word(brain):
    """«завтра», а если завтра воскресенье (выходной) — «в понедельник»."""
    return "завтра" if (brain.now() + dt.timedelta(days=1)).weekday() != 6 else "в понедельник"


def run(verbose=True):
    home = make_home("aiadmin_demo_")
    from core import brain
    from demo.mock_model import MockModel

    out = {"home": home, "events": [], "replies": {}}

    def p(*a):
        if verbose:
            print(*a)

    def say(chat, text, show_events=True):
        t0 = time.time()
        r = brain.handle("lavanda", chat, text)
        p(f"  Клиент: {text}")
        p(f"  Бот:    {r['reply']}   [{time.time() - t0:.2f} с]")
        for e in r["events"]:
            body = brain.fmt_booking(e["booking"]) if "booking" in e else e.get("text", "")
            p(f"          -> владельцу в Telegram: {e['type']}: {body}")
            out["events"].append(e["type"])
        out["replies"].setdefault(chat, []).append(r["reply"])
        return r

    def title(s):
        p(f"\n=== {s} ===")

    brain.MODEL = MockModel("lavanda")
    day = _when_word(brain)

    title("1. Цена -> окна -> запись (ядро само считает свободные окна)")
    for t in ("Здравствуйте! Сколько стоит маникюр с покрытием?", f"А {day} после обеда можно?",
              "Давайте в 15:00 к Айгерим", "Алия, 87000000001"):
        say("demo1", t)

    title("2. Тот же вопрос на казахском")
    for t in ("Сәлеметсіз бе, тұрақ бар ма?",):
        say("demo2", t)

    title("3. Занятое время: ядро отказывает, модель получает причину и предлагает другое")
    brain.MODEL = MockModel("lavanda", careless=True)
    for t in (f"Запишите на маникюр с гель-лаком {day} в 15:00 к Айгерим, Дина, 87000000002",):
        say("demo3", t)
    brain.MODEL = MockModel("lavanda")

    title("4. Скидка: ничего не обещаем, зовём администратора")
    say("demo4", "А скидку можно?")

    title("5. Модель ошиблась с ценой: страж ответа сверяет с прайсом и подменяет ответ")
    brain.MODEL = MockModel("lavanda", hallucinate=True)
    r = say("demo5", "Сколько стоит маникюр без покрытия?")
    out["guard"] = r["reply"] == brain.MGR
    brain.MODEL = MockModel("lavanda")

    title("6. Отмена записи")
    say("demo1", "Хочу отменить запись")

    title("7. Очередь моделей (поддельные ответы Google, сети нет)")
    brain.MODEL = None
    brain.CFG["gemini_hedge_sec"] = 0.6
    brain.CFG["gemini_deadline_sec"] = 15
    brain._USED.clear(); brain._COOL.clear()
    t0, log = time.time(), []

    def fake_once(url, data, timeout):
        m = url.split("/models/")[1].split(":")[0]
        log.append(f"{time.time() - t0:4.1f} с  запрос -> {m}")
        if m == "gemini-flash-lite-latest":
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b'{"error":{"details":[{"retryDelay":"30s"}]}}'))
        if m == "gemini-3.5-flash-lite":
            time.sleep(2.5)
        return {"reply": f"ответила {m}", "action": "none"}

    brain._gemini_once = fake_once
    ans = brain.gemini("system", [{"role": "user", "text": "привет"}])
    p("  " + "\n  ".join(log))
    p(f"  итог через {time.time() - t0:.1f} с: {ans['reply']}")
    p("  модели на паузе после ошибки:", ", ".join(m for m, until in brain._COOL.items() if until > time.time()))
    out["queue_winner"] = ans["reply"]

    bookings = brain.bookings("lavanda")
    out["bookings"] = [(b["service"], b["master"], b["status"]) for b in bookings]
    p("\nИТОГ: записи в хранилище:", out["bookings"])
    return out


if __name__ == "__main__":
    res = run()
    ok = ("booking" in res["events"] and "cancel" in res["events"] and res["guard"]
          and res["queue_winner"] == "ответила gemini-3.1-flash-lite")
    print("ИТОГ: демо", "OK" if ok else "ПРОВАЛ")
    sys.exit(0 if ok else 1)
