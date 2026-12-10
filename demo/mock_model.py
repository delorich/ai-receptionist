"""Имитация модели для демо и тестов: отвечает правилами в том же формате (SCHEMA из core/brain.py), что и Gemini.

Никакой сети и ключей. Подключается так:  brain.MODEL = MockModel("lavanda")

Это не «умный» бот, а стенд: он достаточно связно ведёт диалог про прайс, окна, запись, отмену и передачу
администратору, чтобы прогнать вокруг него настоящее ядро (расписание, запись, страж ответа, события владельцу).

Режимы:
  hallucinate=True  выдумывает цену и скидку (проверка стража reply_violates);
  careless=True     не сверяется с окнами и записывает на занятое время (проверка повторной попытки в brain.handle).
"""
import datetime as dt
import re

from core import brain

KZ_RX = re.compile(r"[әғқңөұүһі]|сәлем|салем|рахмет|қанша|бар ма|жазыл|ертең", re.I)
SERVICE_RX = [(r"педик", "Педикюр"), (r"стриж", "Женская стрижка"), (r"окраш|покрас", "Окрашивание"),
              (r"укладк", "Укладка"), (r"маник|гель|покрыт", None)]   # None -> маникюр: с гель-лаком или без
DAY_RX = [(r"\b(?:пн|понедельник\w*)\b", 0), (r"\b(?:вт|вторник\w*)\b", 1), (r"\b(?:ср|сред[ауые]\w*)\b", 2),
          (r"\b(?:чт|четверг\w*)\b", 3), (r"\b(?:пт|пятниц\w*)\b", 4), (r"\b(?:сб|суббот\w*)\b", 5),
          (r"\b(?:вс|воскресен\w*)\b", 6)]
SYS = "[СИСТЕМА, клиент этого не видит]"
NAME_RX = re.compile(r"(?:меня зовут|я)\s+([А-ЯЁӘҒҚҢӨҰҮҺІ][а-яёәғқңөұүһі]+)|([А-ЯЁӘҒҚҢӨҰҮҺІ][а-яёәғқңөұүһі]+)[,\s]+\+?\d{3}")
PHONE_RX = re.compile(r"\+?\d[\d\s\-()]{8,}\d")


def _out(reply, action="none", service="", master="", date="", time="", name="", phone=""):
    return {"reply": reply, "action": action, "service": service, "master": master, "date": date,
            "time": time, "client_name": name, "client_phone": phone}


class MockModel:
    def __init__(self, biz_id, hallucinate=False, careless=False):
        self.biz_id, self.hallucinate, self.careless = biz_id, hallucinate, careless
        self.calls = 0

    # ---------- разбор реплик клиента ----------
    def _service(self, biz, texts):
        for t in reversed(texts):
            low = t.lower()
            for rx, name in SERVICE_RX:
                if re.search(rx, low):
                    if name is None:
                        gel = re.search(r"гель|покрыт", low) or any(re.search(r"гель|покрыт", x.lower()) for x in texts)
                        name = "Маникюр с гель-лаком" if gel else "Маникюр без покрытия"
                    return brain._service(biz, name)
        return None

    def _date(self, texts):
        today = brain.now().date()
        for t in reversed(texts):
            low = t.lower()
            if re.search(r"послезавтра", low):
                return today + dt.timedelta(days=2)
            if re.search(r"завтра|ертең", low):
                return today + dt.timedelta(days=1)
            if re.search(r"сегодня|бүгін", low):
                return today
            m = re.search(r"\b(\d{4})-(\d\d)-(\d\d)\b", low)
            if m:
                return dt.date(int(m[1]), int(m[2]), int(m[3]))
            for rx, wd in DAY_RX:
                if re.search(rx, low):
                    return today + dt.timedelta(days=(wd - today.weekday() - 1) % 7 + 1)
        return None

    def _time(self, texts):
        for t in reversed(texts):
            m = re.search(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b", t) or re.search(r"\bв\s+([01]?\d|2[0-3])(?![\d:])()", t.lower())
            if m:
                return f"{int(m[1]):02d}:{int(m[2] or 0):02d}"
        return None

    def _master(self, svc, texts):
        for t in reversed(texts):
            for m in svc["masters"]:
                if m.lower()[:4] in t.lower():
                    return m
        return ""

    def _contact(self, texts):
        name = phone = ""
        for t in reversed(texts):
            if not phone:
                for m in PHONE_RX.finditer(t):
                    if len(re.sub(r"\D", "", m[0])) >= 10:
                        phone = m[0].strip()
            if not name:
                m = NAME_RX.search(t)
                if m:
                    name = m[1] or m[2]
        return name, phone

    def _free(self, biz, svc, day, master="", after=None, limit=3):
        times = []
        step = biz.get("slot_minutes", 60)
        hrs = brain._hours(biz, day)
        if not hrs:
            return None
        t = hrs[0]
        while t + dt.timedelta(minutes=svc["duration_min"]) <= hrs[1]:
            if (after is None or t.hour >= after) and any(
                    brain.slot_ok(biz, m, t, svc["duration_min"]) for m in ([master] if master else svc["masters"])):
                times.append(t.strftime("%H:%M"))
            t += dt.timedelta(minutes=step)
        return times[:limit] if limit else times

    @staticmethod
    def _label(day):
        return f"{brain.DAYS_RU[day.weekday()]} {day.strftime('%d.%m')}"

    # ---------- главный вход ----------
    def __call__(self, system, history):
        self.calls += 1
        biz = brain.business(self.biz_id)
        users = [h["text"] for h in history if h["role"] == "user" and not h["text"].startswith(SYS)]
        last = users[-1] if users else ""
        low = last.lower()
        note = history[-1]["text"] if history and history[-1]["text"].startswith(SYS) else ""
        kz = bool(KZ_RX.search(last))
        svc = self._service(biz, users)
        day, tm = self._date(users), self._time(users)
        name, phone = self._contact(users)
        mine = re.findall(r"^- (.+?), (.+?), (\d{4}-\d\d-\d\d) (\d\d:\d\d)$", system.split("АКТИВНЫЕ ЗАПИСИ ЭТОГО КЛИЕНТА:")[-1].split("ПРАВИЛА")[0], re.M)

        # повторная попытка после отказа ядра: предложить другое время
        if note.startswith(SYS + " Запись НЕ создана") and svc and day:
            alt = self._free(biz, svc, day)
            if alt:
                return _out(f"К сожалению, это время уже занято 🙈 Могу предложить {self._label(day)}: {', '.join(alt)}. Какое подойдёт?")
            return _out("На этот день свободных окон нет 🙈 Подскажите другой день?")

        if re.search(r"отмен|жою|не приду", low):
            if mine:
                s, m, d, t = mine[0]
                return _out(f"Запись на {s} ({d[8:]}.{d[5:7]} в {t}) отменила. Будем рады видеть вас снова!", "cancel", s, m, d, t)
            return _out("Активных записей у вас не нашла. Хотите записаться?")
        if re.search(r"человек|администратор|менеджер|жалоб|живой", low):
            return _out("Передала вопрос администратору, он ответит вам здесь же 🙏 А пока могу подсказать цены или время.", "handoff")
        if note and "скидку, рассрочку" in note:
            if self.hallucinate:
                return _out("Для вас скидка 25% на окрашивание!", "handoff")
            return _out("Индивидуальные условия уточнит администратор и ответит вам здесь же 🙏 А пока подскажу цены или подберу время для записи.", "handoff")

        want_book = bool(re.search(r"запис|запиш|жазыл|брон|давайте в", " ".join(users[-6:]).lower())) or bool(svc and tm)
        if want_book and not re.search(r"сколько|цена|стоит|прайс", low) or (svc and day and tm):
            if not svc:
                return _out("С радостью запишу! Какая услуга нужна: " + ", ".join(s["name"] for s in biz["services"]) + "?")
            if not day:
                return _out(f"На какой день записать на «{svc['name']}»?", service=svc["name"])
            master = self._master(svc, users)
            if not tm:
                after = 13 if re.search(r"после обеда", " ".join(users).lower()) else None
                free = self._free(biz, svc, day, master, after)
                if free is None:
                    return _out(f"{self._label(day)} у нас выходной. Подскажите другой день?", service=svc["name"])
                if not free:
                    return _out(f"На {self._label(day)} свободных окон нет 🙈 Посмотрим другой день?", service=svc["name"])
                return _out(f"На {self._label(day)} свободно: {', '.join(free)}. Какое время вам удобно?", service=svc["name"], date=day.isoformat())
            start = dt.datetime.combine(day, dt.time(*map(int, tm.split(":"))), brain.TZ)
            who = [master] if master else svc["masters"]
            if not self.careless and not any(brain.slot_ok(biz, m, start, svc["duration_min"]) for m in who):
                alt = self._free(biz, svc, day, master)
                return _out(f"На {tm} уже занято 🙈 Свободно в {self._label(day)}: {', '.join(alt)}. Подойдёт?" if alt
                            else f"На {self._label(day)} свободных окон нет 🙈 Посмотрим другой день?", service=svc["name"], date=day.isoformat())
            if not (name and phone):
                return _out(f"Отлично! Бронирую «{svc['name']}» на {self._label(day)} в {tm}. Подскажите, пожалуйста, имя и номер телефона.",
                            service=svc["name"], master=master, date=day.isoformat(), time=tm)
            return _out(f"{name}, записала вас: «{svc['name']}», {self._label(day)} в {tm}. Адрес: {biz['address']}. Ждём вас!",
                        "book", svc["name"], master, day.isoformat(), tm, name, phone)

        if svc and day and not tm:   # «а завтра после обеда можно?» после вопроса про услугу
            free = self._free(biz, svc, day, "", 13 if "после обеда" in low else None)
            if free is None:
                return _out(f"{self._label(day)} у нас выходной. Подскажите другой день?", service=svc["name"])
            return _out(f"На {self._label(day)} свободно: {', '.join(free) or 'окон нет'}. Какое время вам удобно?", service=svc["name"], date=day.isoformat())
        if re.search(r"сколько|цена|цены|стоит|прайс|баға|қанша", low):
            if svc:
                price = svc["price"]
                if self.hallucinate:
                    price = "2 450 ₸"
                return _out(f"{svc['name']} — {price}, около {svc['duration_min']} мин." + ("" if kz else " Хотите записаться?"), service=svc["name"])
            return _out("Ориентиры по прайсу: " + "; ".join(f"{s['name']} — {s['price']}" for s in biz["services"][:4]) + ".")
        if re.search(r"парковк|тұрақ", low):
            return _out("Иә, ауладағы тұрақ тегін 🚗" if kz else "Да, парковка бесплатная, прямо во дворе 🚗")
        if re.search(r"адрес|где вы|где наход", low):
            return _out(f"Мы по адресу: {biz['address']}.")
        if re.search(r"оплат|карт|kaspi|каспи", low):
            return _out("Оплата: наличными, картой и по Kaspi QR. Предоплаты нет.")
        if re.search(r"график|до скольки|работаете|открыт", low):
            return _out("Работаем пн–пт 10:00–20:00, сб 10:00–18:00. Воскресенье — выходной.")
        if re.search(r"здравств|привет|сәлем|салем|добрый", low):
            if kz:
                return _out(f"Сәлеметсіз бе! Мен «{biz['name']}» әкімшісімін. Бағаны, бос уақытты сұраңыз немесе жазылыңыз 🙂")
            return _out(f"Здравствуйте! Это администратор «{biz['name']}». Подскажу цены, свободное время или запишу вас 🙂")
        return _out("Подскажу цены, свободное время или запишу вас — что вас интересует?")
