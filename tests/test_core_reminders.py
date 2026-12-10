"""Ядро: напоминания делятся по каналам (prefix), каналы не съедают чужие. py -X utf8 tests/test_core_reminders.py"""
import os, sys, datetime as dt
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from core import brain

N = brain.now()
def bk(chat, hours):
    return {"chat": chat, "status": "active", "start": (N + dt.timedelta(hours=hours)).isoformat(), "reminded": [],
            "service": "Маникюр", "master": "Айгерим", "duration": 60, "name": "А", "phone": "1"}
DB = [bk("wa77000000001", 1.5), bk("tg12345", 1.5), bk("tgc555", 1.5), bk("ig1789", 20), bk("tgc556", 30)]
brain.bookings = lambda biz_id: DB          # без реальных файлов
brain.jsave = lambda path, data: None
fails = []
def check(name, cond):
    print(("  ✔ " if cond else "  ✘ ") + name); cond or fails.append(name)

r = brain.due_reminders("x")                 # как зовут WhatsApp и демо-бот (без prefix)
check("без prefix: WA и демо получают свои", {b["chat"] for _, b in r} == {"wa77000000001", "tg12345"})
check("без prefix: tgc/ig не тронуты", DB[2]["reminded"] == [] and DB[3]["reminded"] == [])
r = brain.due_reminders("x", "tgc")
check("prefix=tgc: только tgc555 (2 ч и 24 ч сразу)", [b["chat"] for _, b in r] == ["tgc555", "tgc555"] and sorted(t for t, _ in r) == ["24h", "2h"])
r = brain.due_reminders("x", "ig")
check("prefix=ig: ig1789 за 24 ч", [(t, b["chat"]) for t, b in r] == [("24h", "ig1789")])
check("повторный вызов ничего не шлёт", brain.due_reminders("x", "ig") == [] and brain.due_reminders("x") == [])
check("запись через 30 ч ещё не напоминается", brain.due_reminders("x", "tgc") == [])
print("ИТОГ ядро/напоминания:", "ok" if not fails else f"ПРОВАЛ {fails}"); sys.exit(1 if fails else 0)
