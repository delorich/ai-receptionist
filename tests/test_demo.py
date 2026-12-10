"""Демо целиком (demo/run_demo.py) без ключей и сети: запись, отмена, страж ответа, очередь моделей.
py -X utf8 tests/test_demo.py"""
import os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from demo.run_demo import run  # noqa: E402

OK, FAIL = [], []


def check(name, cond, info=""):
    (OK if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name + ("" if cond else f"  {info}"))


res = run(verbose=False)
check("запись создана (событие booking владельцу)", "booking" in res["events"])
check("запись отменена (событие cancel)", "cancel" in res["events"])
check("скидка -> handoff владельцу", res["events"].count("handoff") >= 2)
check("страж ответа подменил выдуманную цену", res["guard"])
check("в хранилище одна запись, она отменена", res["bookings"] == [("Маникюр с гель-лаком", "Айгерим", "cancelled")], res["bookings"])
check("казахский вопрос -> ответ на казахском", any("тегін" in r for r in res["replies"]["demo2"]))
check("занятое время: клиенту предложены альтернативы, второй записи нет",
      "Могу предложить" in res["replies"]["demo3"][0])
check("очередь моделей: 429 -> медленная -> дубль на третью", res["queue_winner"] == "ответила gemini-3.1-flash-lite")
print(f"\nPASS {len(OK)}, FAIL {len(FAIL)}")
sys.stdout.flush()
os._exit(1 if FAIL else 0)
