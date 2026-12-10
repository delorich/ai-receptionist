r"""Контрольные точки ядра: страж ответа (суммы, скидки, выдуманные цены) и передача администратору.
Модель подменена, данные во временной папке.   py -X utf8 tests/test_checkpoints.py

Что проверяем
- вопрос про скидку/рассрочку/итог: модель получает системную подсказку «ничего не обещай», владелец получает handoff
  не чаще раза в час на клиента;
- ответ модели с суммой/скидкой, которых нет в прайсе и FAQ, подменяется фразой администратора (страж reply_violates);
- цены из прайса и диапазон «от 5 000 ₸» проходят.
"""
import os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from demo.sandbox import make_home  # noqa: E402
make_home("cp_")
from core import brain  # noqa: E402

CALLS = []
NEXT = {"reply": "", "action": "none"}
brain.MODEL = lambda system, h: CALLS.append((system, h)) or dict(NEXT)
OK, BAD = [], []


def check(name, cond, info=""):
    (OK if cond else BAD).append(name)
    print(("PASS" if cond else "FAIL"), name, "" if cond else info)


def ask(chat, text, model_reply="Хорошо!"):
    NEXT["reply"] = model_reply
    CALLS.clear()
    return brain.handle("lavanda", chat, text)


SENS = ["сколько выйдет за маникюр и педикюр со скидкой?", "дадите скидку 20%?", "итого сколько платить?",
        "а подарок будет?", "можно в рассрочку?", "а можно дешевле?"]
for i, q in enumerate(SENS):
    r = ask(f"c{i}", q, "Индивидуальные условия уточнит администратор и ответит здесь же. Подсказать цены?")
    check(f"«{q}» -> модель вызвана с подсказкой «ничего не обещай»", CALLS and "[СИСТЕМА, клиент этого не видит]" in CALLS[-1][1][-1]["text"])
    check(f"«{q}» -> handoff владельцу", [e["type"] for e in r["events"]] == ["handoff"], r)
r = ask("c0", "а подарок будет?", "Уточню у администратора.")
check("повтор в течение часа: handoff не дублируется", not r["events"])

r = ask("p1", "сколько стоит маникюр без покрытия?", "Маникюр без покрытия — 3 500 ₸, около часа.")
check("цена одной услуги -> ответ ценой из прайса", "3 500 ₸" in r["reply"] and r["events"] == [], r["reply"])
r = ask("p2", "а в сумме по двум услугам?", "Маникюр 3 500 ₸ и педикюр 8 000 ₸, вместе 11 500 ₸.")
check("модель назвала итог 11 500 -> заменено фразой администратора", r["reply"] == brain.MGR and r["events"][0]["type"] == "handoff", r["reply"])
r = ask("p3", "расскажите про окрашивание", "Для вас скидка 25% на окрашивание!")
check("модель выдумала скидку -> заменено", r["reply"] == brain.MGR, r["reply"])
r = ask("p3b", "сколько стоит педикюр?", "Педикюр стоит 2 450 ₸.")
check("модель выдумала цену, которой нет в прайсе -> заменено", r["reply"] == brain.MGR, r["reply"])
r = ask("p4", "сколько стоит стрижка?", "Женская стрижка — от 5 000 ₸.")
check("диапазон «от 5 000 ₸» из прайса пропущен", "от 5 000 ₸" in r["reply"], r["reply"])
r = ask("p5", "а во сколько вы закрываетесь?", "Работаем до 20:00, по субботам до 18:00.")
check("часы работы (числа без валюты) не считаются суммой", "20:00" in r["reply"] and r["events"] == [], r["reply"])
check("в системном промпте есть правило про суммы и администратора", "НИКОГДА не называй итоговую сумму" in brain.system_prompt(brain.business("lavanda"), "x"))
print(f"\nИТОГ: {len(OK)} PASS, {len(BAD)} FAIL" + (f" ({', '.join(BAD)})" if BAD else ""))
sys.exit(1 if BAD else 0)
