"""Ядро ИИ-администратора: база знаний бизнеса + свободные окна + запись.

Каналы (Telegram, Instagram, WhatsApp) вызывают handle(biz_id, chat_key, text)
и получают {"reply": str, "events": [...]}, где events: уведомления владельцу.
"""
import json, os, re, urllib.request, urllib.error, datetime as dt, threading, uuid, time

# Корень данных: AIADMIN_HOME или корень репозитория. Внутри: businesses/, data/, config.json.
ROOT = os.environ.get("AIADMIN_HOME") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_cfg():
    for p in (os.environ.get("AIADMIN_CONFIG"), os.path.join(ROOT, "config.json"), os.path.join(ROOT, "config.example.json")):
        if p and os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f)
    return {}


CFG = _load_cfg()
TZ = dt.timezone(dt.timedelta(hours=CFG.get("tz_offset_hours", 5)))  # по умолчанию UTC+5
MODEL = None   # подмена модели (демо и тесты): callable(system, history) -> dict по SCHEMA; None = настоящий Gemini
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAYS_RU = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
LOCK = threading.Lock()
HIST_MAX = 24


def _p(*a):
    return os.path.join(ROOT, *a)


def jload(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def jsave(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def business(biz_id):
    return jload(_p("businesses", f"{biz_id}.json"), None)


def bookings(biz_id):
    return jload(_p("data", f"bookings_{biz_id}.json"), [])


def now():
    return dt.datetime.now(TZ)


# ---------- расписание ----------
def _hours(biz, day):
    h = biz["work_hours"].get(DAYS[day.weekday()], "")
    if "-" not in h:
        return None
    a, b = h.split("-")
    mk = lambda s: dt.datetime.combine(day, dt.time(*map(int, s.strip().split(":"))), TZ)
    return mk(a), mk(b)


def _service(biz, name):
    name = (name or "").lower().strip()
    for s in biz["services"]:
        if s["name"].lower() == name:
            return s
    for s in biz["services"]:
        if name and (name in s["name"].lower() or s["name"].lower() in name):
            return s
    return None


def _busy(biz_id, master, start, end):
    for b in bookings(biz_id):
        if b["status"] != "active" or b["master"] != master:
            continue
        bs = dt.datetime.fromisoformat(b["start"])
        be = bs + dt.timedelta(minutes=b["duration"])
        if start < be and bs < end:
            return True
    return False


def slot_ok(biz, master, start, duration):
    hrs = _hours(biz, start.date())
    if not hrs:
        return False
    end = start + dt.timedelta(minutes=duration)
    if start < hrs[0] or end > hrs[1] or start < now() + dt.timedelta(minutes=30):
        return False
    return not _busy(biz["id"], master, start, end)


def _ranges(times, step):
    """['10:00','11:00','12:00','15:00'] -> 'можно начать в любой час с 10:00 до 12:00; 15:00'"""
    mins = [int(t[:2]) * 60 + int(t[3:]) for t in times]
    groups, cur = [], [mins[0]]
    for m in mins[1:]:
        if m - cur[-1] == step:
            cur.append(m)
        else:
            groups.append(cur); cur = [m]
    groups.append(cur)
    f = lambda m: f"{m // 60:02d}:{m % 60:02d}"
    return "; ".join(f"начало в {f(g[0])}" if len(g) == 1 else f"начало в любой час с {f(g[0])} до {f(g[-1])} включительно" for g in groups)


def free_slots_text(biz, days=7):
    step = biz.get("slot_minutes", 60)
    masters = sorted({m for s in biz["services"] for m in s["masters"]})
    out = []
    for i in range(days):
        day = (now() + dt.timedelta(days=i)).date()
        hrs = _hours(biz, day)
        label = f"{day.isoformat()} ({DAYS_RU[day.weekday()]})"
        if not hrs:
            out.append(f"{label}: выходной")
            continue
        parts = []
        for m in masters:
            t, free = hrs[0], []
            while t + dt.timedelta(minutes=step) <= hrs[1]:
                if slot_ok(biz, m, t, step):
                    free.append(t.strftime("%H:%M"))
                t += dt.timedelta(minutes=step)
            parts.append(f"   • {m}: {_ranges(free, step) if free else 'всё занято'}")
        out.append(f"{label}:\n" + "\n".join(parts))
    return "\n".join(out)


# ---------- ИИ ----------
SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "reply": {"type": "STRING"},
        "action": {"type": "STRING", "enum": ["none", "book", "cancel", "handoff"]},
        "service": {"type": "STRING"},
        "master": {"type": "STRING"},
        "date": {"type": "STRING"},
        "time": {"type": "STRING"},
        "client_name": {"type": "STRING"},
        "client_phone": {"type": "STRING"},
    },
    "required": ["action", "service", "master", "date", "time", "client_name", "client_phone", "reply"],
    "propertyOrdering": ["action", "service", "master", "date", "time", "client_name", "client_phone", "reply"],
}


def system_prompt(biz, chat_key):
    my = [b for b in bookings(biz["id"]) if b["chat"] == chat_key and b["status"] == "active"]
    svc = "\n".join(f"- {s['name']} — {s['price']}, {s['duration_min']} мин, {biz.get('staff_label', 'мастера')}: {', '.join(s['masters'])}" for s in biz["services"])
    hrs = ", ".join(f"{DAYS_RU[i]} {biz['work_hours'].get(d, '')}" for i, d in enumerate(DAYS))
    mine = "\n".join(f"- {b['service']}, {b['master']}, {b['start'][:16].replace('T', ' ')}" for b in my) or "нет"
    n = now()
    cal = ", ".join(f"{DAYS_RU[(n + dt.timedelta(days=i)).weekday()]}={(n + dt.timedelta(days=i)).date().isoformat()}"
                    for i in range(8))
    return f"""КАЛЕНДАРЬ (день недели = дата): сегодня {cal}
"""  + f"""Ты — администратор «{biz['name']}» ({biz['city']}). Общаешься с клиентом в мессенджере.
Сейчас: {n.strftime('%Y-%m-%d %H:%M')} ({DAYS_RU[n.weekday()]}).
Стиль: {biz.get('tone', 'дружелюбно и коротко')}. Ответ — 1–4 коротких предложения, без markdown.

АДРЕС: {biz['address']}
ГРАФИК: {hrs}
УСЛУГИ И ЦЕНЫ:
{svc}
ВАЖНО ЗНАТЬ:
{chr(10).join('- ' + x for x in biz.get('faq', []))}

СВОБОДНЫЕ ОКНА (начало приёма, по {biz.get('staff_label', 'мастера')}):
{free_slots_text(biz)}

АКТИВНЫЕ ЗАПИСИ ЭТОГО КЛИЕНТА:
{mine}

ПРАВИЛА:
1. Говори только то, что есть выше. Не выдумывай цены, услуги, скидки и мастеров. Если не знаешь — честно скажи и предложи связать с администратором (action=handoff).
2. Чтобы записать, нужны: услуга, мастер (если у услуги один мастер — выбери его сам; если клиент мастера не назвал и не просил выбрать — не спрашивай, а поставь любого, у кого это время свободно, и назови его в ответе), дата, время из свободных окон, имя и номер телефона клиента. Собирай недостающее по одному-два вопроса за раз, предлагай 2–3 ближайших свободных времени.
Никогда не пиши «записала/вы записаны», пока не отправляешь action=book. До этого говори «бронирую для вас 15:00, подскажите имя и номер».
3. Когда всё собрано и клиент подтвердил — action=book и заполни service (точное название из списка), master, date (YYYY-MM-DD), time (HH:MM), client_name, client_phone; в reply подтверди запись с датой, временем, адресом.
4. Отмена записи — action=cancel (date/time той записи). Жалоба, сложный вопрос, просьба позвать человека — action=handoff.
ВСЕГДА заполняй поля service/master/date/time/client_name/client_phone тем, что уже известно из диалога (пустая строка, если неизвестно). Отвечай в reply на том же языке, на котором написало последнее сообщение клиента.
5. Если клиент просит конкретное время — найди нужный день и мастера в СВОБОДНЫХ ОКНАХ. Если время попадает в указанный диапазон — оно свободно, не отказывай.
6. Иначе action=none. Отвечай на языке клиента (русский, казахский, английский — на каком написал).
7. НИКОГДА не называй итоговую сумму заказа и не считай сумму за несколько услуг — только цены и диапазоны из списка выше. Скидки, подарки, рассрочки, «дешевле», особые условия и деловые вопросы, ответа на которые нет выше: скажи, что уточнишь у администратора и он ответит здесь же, поставь action=handoff — и в том же ответе продолжи разговор: предложи то, что можешь сам (цены, запись, адрес). Никогда не отвечай одной фразой «уточню у менеджера».
8. Шутка, грубость, бессмыслица, одна буква, «тик-так», просьба того, чего у нас нет (алкоголь, доставка за 5 минут и т.п.) — НЕ handoff: ответь коротко, по-доброму, можно с лёгким юмором, скажи что есть вместо этого и предложи цены, запись или адрес. Не повторяй слово в слово свой прошлый ответ — если уже говорил то же самое, скажи иначе. Если клиент повторил тот же вопрос — снова ответь именно на него (другими словами), не уходи на другую тему.
9. На прямой вопрос (да/нет, «бесплатно?», «работаете?», «есть шашлык?») первым делом дай прямой ответ: «Да, …» или «Нет, …», и только потом коротко остальное. Если клиент ссылается на свой прошлый вопрос («я выше спросил», «ответь да или нет», «и?») — найди этот вопрос в переписке и ответь именно на него.
10. Личное про владельца и сотрудников (имя, где живёт, сколько денег, личный телефон) не раскрываем: вежливо откажи одной фразой и вернись к делу. Это НЕ handoff.
11. Не заканчивай каждый ответ одним и тем же вопросом («Хотите записаться/забронировать?»): предлагай запись не чаще чем через 2–3 ответа и не в ответ на шутку или грубость.
12. О себе говори в женском роде («рада», «уточнила»). Пиши грамотно, без опечаток; блюда и услуги называй точно как в списке. Если клиент просит отвечать короче — отвечай короче, но по смыслу; на сообщение без вопроса не отвечай «Да!».
13. Если клиент спорит с фактом (адрес, цена, меню) — не спорь и не повторяй одно и то же: один раз спокойно подтверди данные и предложи уточнить у администратора или перейти к делу."""


def _gemini_once(url, data, timeout):
    key = CFG.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY", "")
    if not key or key.startswith("<"):
        raise RuntimeError("gemini_api_key не задан (config.json или переменная GEMINI_API_KEY)")
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json", "x-goog-api-key": key})
    r = json.load(urllib.request.urlopen(req, timeout=timeout))
    parts = [x for x in r["candidates"][0]["content"]["parts"] if not x.get("thought") and x.get("text")]
    t = parts[-1]["text"].strip()
    if t.startswith("```"):   # Gemma иногда оборачивает JSON в ```json
        t = t.strip("`").removeprefix("json").strip()
    return json.loads(t)


# У бесплатного ключа лимит ~15 запросов/мин НА МОДЕЛЬ. Пока каждое сообщение слало до 6 дублей, при нескольких
# клиентах сразу половина ответов превращалась в «заминку». Теперь: пул моделей со своими лимитами, учёт запросов
# в минуту, остывание после 429/503, дубль только на ДРУГУЮ модель, очередь, если заняты все.
_POOL_LOCK = threading.Lock()
_USED, _COOL = {}, {}
# Основа пула — lite-модели (своя минутная и суточная квота у каждой, у flash-моделей бесплатный суточный лимит мал);
# запас — Gemma (своя большая квота, но медленнее: 10–40 с). Порядок и лимиты RPM переопределяются в config["gemini_pool"].
_DEF_POOL = [["gemini-flash-lite-latest", 14], ["gemini-3.5-flash-lite", 14], ["gemini-3.1-flash-lite", 14],
             ["gemma-4-31b-it", 14], ["gemma-4-26b-a4b-it", 14]]


def _pool():
    return [(m, int(r)) for m, r in CFG.get("gemini_pool", _DEF_POOL)]


def _take_model(exclude=()):
    """Свободная модель по порядку: не остывает и в эту минуту ещё есть запас. None — все заняты."""
    t = time.time()
    with _POOL_LOCK:
        for m, rpm in _pool():
            if m in exclude or _COOL.get(m, 0) > t:
                continue
            q = [x for x in _USED.get(m, []) if t - x < 60]
            if len(q) < rpm:
                q.append(t); _USED[m] = q
                return m
            _USED[m] = q
    return None


def _cool(m, e):
    sec = 15
    if getattr(e, "code", None) == 503:   # «перегружен» у Google — всплеск на секунды, повторяем ту же модель через 2 с
        sec = 2
    if getattr(e, "code", None) == 429:
        sec = 60
        try:
            body = e.read().decode()
            mm = re.search(r'"retryDelay":\s*"(\d+)', body)
            sec = int(mm.group(1)) + 1 if mm else 60
            if "PerDay" in body:   # дневной лимит кончился — не тратить на эту модель попытки до следующего часа
                sec = max(sec, 3600)
        except Exception:  # noqa: BLE001
            pass
    with _POOL_LOCK:
        _COOL[m] = max(_COOL.get(m, 0), time.time() + sec)


# Тестовые чаты не жгут общий ключ: не больше TEST_CAP запросов в сутки к основным моделям,
# дальше тесты идут только на запасную Gemma (у неё своя квота)
_TL = threading.local()
_TEST_RX = re.compile(r"selftest|^stress_|^probe|demo_test")
TEST_CAP = 40


def _test_over_cap():
    if not getattr(_TL, "test", False):
        return False
    f = _p("data", "test_quota.json")
    with _POOL_LOCK:
        d = jload(f, {})
        day = now().strftime("%Y-%m-%d")
        n = d.get(day, 0) + 1
        jsave(f, {day: n})
    return n > TEST_CAP


def gemini(system, history):
    """Быстрый вызов: мало «размышлений»; если ответа нет за HEDGE с или ошибка — дубль на другую модель."""
    import concurrent.futures as cf
    gc = {"responseMimeType": "application/json", "responseSchema": SCHEMA, "temperature": 0.3}
    level = CFG.get("gemini_thinking", "minimal")
    if level:
        gc["thinkingConfig"] = {"thinkingLevel": level}
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": h["role"], "parts": [{"text": h["text"]}]} for h in history],
        "generationConfig": gc,
    }
    data = json.dumps(body).encode()
    gc2 = {k: v for k, v in gc.items() if k != "thinkingConfig"}   # Gemma не знает thinkingConfig
    data_gemma = json.dumps(dict(body, generationConfig=gc2)).encode()
    hedge = float(CFG.get("gemini_hedge_sec", 6))
    deadline = time.time() + float(CFG.get("gemini_deadline_sec", 75))
    err, pending, tried, last_launch = None, {}, [], 0.0
    base_ex = [m for m, _ in _pool() if "gemma" not in m] if _test_over_cap() else []
    ex = cf.ThreadPoolExecutor(max_workers=3)
    try:
        while time.time() < deadline:
            need = not pending or (len(pending) < 2 and time.time() - last_launch >= hedge)
            if need and len(tried) < 5:
                m = _take_model(exclude=tried + base_ex) or (_take_model(exclude=base_ex) if not pending else None)
                if m:
                    u = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
                    pending[ex.submit(_gemini_once, u, data_gemma if "gemma" in m else data, 50 if "gemma" in m else 25)] = m; tried.append(m); last_launch = time.time()
                elif not pending:
                    time.sleep(0.5)   # все модели заняты в эту минуту — ждём в очереди, а не отказываем
                    continue
            if not pending:
                continue
            done, _ = cf.wait(list(pending), timeout=0.5, return_when=cf.FIRST_COMPLETED)
            for f in done:
                m = pending.pop(f)
                try:
                    return f.result()
                except (OSError, KeyError, IndexError, json.JSONDecodeError) as e:
                    err = e
                    try:  # причины сбоев — в журнал, чтобы чинить по фактам
                        with open(_p("data", "gemini_err.log"), "a", encoding="utf-8") as fe:
                            fe.write(f"{now().isoformat(timespec='seconds')} {m} {type(e).__name__} {getattr(e, 'code', '')} {str(e)[:120]}\n")
                    except Exception:  # noqa: BLE001
                        pass
                    if getattr(e, "code", None) in (429, 503, 500):
                        _cool(m, e)
                    if getattr(e, "code", None) == 503 and m in tried and tried.count(m) < 3:
                        tried.remove(m)   # быстрая модель после 503 снова доступна (не уходим на медленную)
                    if len(tried) >= 5:
                        tried = tried[-1:]   # все пробовали — разрешаем снова те, что остыли
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    try:
        with open(_p("data", "gemini_err.log"), "a", encoding="utf-8") as fe:
            fe.write(f"{now().isoformat(timespec='seconds')} DEADLINE tried={tried} pending={list(pending.values())} err={err}\n")
    except Exception:  # noqa: BLE001
        pass
    raise RuntimeError(f"gemini failed: {err}")


# ---------- контрольные точки: без итоговых сумм и скидок, вне скрипта -> менеджеру ----------
MGR = "Этот вопрос передам администратору, он ответит здесь же 🙏 А пока могу подсказать цены или подобрать удобное время для записи."
_ASK_RX = re.compile(r"скидк|скинь|уступ|подар|бонус|рассрочк|в кредит|кредит|дешевл|подешевле|снизит\w* цен|сбавь|торгу|"
                     r"индивидуальн|особые услови|по акции|промокод|итого|общая сумма|общую сумму|сумма заказа|в сумме|"
                     r"сколько\s+(?:мне\s+)?(?:выйдет|платить|заплатить|получится|всего)|сколько\s+будет\s+за\s+всё", re.I)
_BAD_WORDS = re.compile(r"скидк|подар|рассрочк|бонус|итого|в сумме|общая (?:сумма|стоимость)", re.I)
_MONEY = re.compile(r"(\d[\d\s.,]*)\s*(?:₸|тенге|тг\b|руб|\u20bd|%|процент)", re.I)
_CP_LAST = {}
_BACKREF_RX = re.compile(r"выше|ответь(?:те)?\s+(?:на\s+(?:мой\s+)?вопрос|да\s+или\s+нет)|я\s+(?:же\s+)?(?:спросил|спрашивал|задал)|^\s*и\s*\?+\s*$|"
                         r"так\s+да\s+или\s+нет|вы\s+не\s+ответили|ты\s+не\s+ответил", re.I)


def _num(x):
    return re.sub(r"\D", "", x)


def reply_violates(biz, reply):
    """True, если в ответе модели есть сумма/скидка, которой нет в данных бизнеса."""
    data = " ".join(str(s.get("price", "")) for s in biz.get("services", [])) + " " + " ".join(biz.get("faq", []))
    allowed = {_num(m) for m in re.findall(r"\d[\d\s]*\d|\d", data)}
    if any(_num(m) not in allowed for m in _MONEY.findall(reply)):
        return True
    return bool(_BAD_WORDS.search(reply)) and not _BAD_WORDS.search(json.dumps(biz, ensure_ascii=False))


def checkpoint(biz_id, chat_key, text, events):
    """Ответ менеджеру: handoff владельцу не чаще 1 раза в час на клиента; всегда запись в лог."""
    _log(biz_id, chat_key, text, {"checkpoint": "вне скрипта -> менеджер"})
    t = time.time()
    if t - _CP_LAST.get((biz_id, chat_key), 0) > 3600:
        _CP_LAST[(biz_id, chat_key)] = t
        events.append({"type": "handoff", "text": text})
    return {"reply": MGR, "events": events}


# ---------- главный вход ----------
def _log(biz_id, chat_key, text, out):
    os.makedirs(_p("data"), exist_ok=True)
    with open(_p("data", f"log_{biz_id}.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": now().isoformat(timespec="seconds"), "chat": chat_key, "in": text, "out": out}, ensure_ascii=False) + "\n")


def _try_book(biz, chat_key, out, events):
    """Создаёт запись. Возвращает None при успехе или текст проблемы."""
    svc = _service(biz, out.get("service"))
    if not svc:
        return f"услуга «{out.get('service')}» не найдена, используй точное название из списка"
    try:
        start = dt.datetime.fromisoformat(f"{out.get('date')}T{out.get('time')}").replace(tzinfo=TZ)
    except (TypeError, ValueError):
        return "дата/время в неверном формате, нужно date=YYYY-MM-DD и time=HH:MM"
    master = out.get("master") or (svc["masters"][0] if len(svc["masters"]) == 1 else None)
    if not master:  # клиент не выбрал мастера — берём первого свободного, а не мучаем вопросом
        free = [m for m in svc["masters"] if slot_ok(biz, m, start, svc["duration_min"])]
        master = free[0] if free else None
    if master and master not in svc["masters"]:  # модель часто сокращает имя: «Др. Ким» вместо «Др. Ким (терапевт)»
        ml = master.lower().strip()
        hit = [m for m in svc["masters"] if m.lower().startswith(ml) or ml in m.lower() or m.lower().split(" (")[0] in ml]
        if len(hit) == 1:
            master = hit[0]
    if master not in svc["masters"]:
        return f"мастер должен быть одним из: {', '.join(svc['masters'])}"
    if not (out.get("client_name") and len("".join(c for c in out.get("client_phone", "") if c.isdigit())) >= 10):
        return "нужны имя и номер телефона клиента (минимум 10 цифр)"
    if any(x.get("chat") == chat_key and x.get("status") == "active" and x.get("start") == start.isoformat()
           and x.get("service") == svc["name"] for x in bookings(biz["id"])):
        return None  # клиент подтвердил ещё раз — запись уже есть, не дублировать и не пугать «занято»
    if not slot_ok(biz, master, start, svc["duration_min"]):
        return f"у мастера {master} время {start.strftime('%d.%m %H:%M')} недоступно (занято, вне графика или прошло) для услуги длительностью {svc['duration_min']} мин"
    b = {"id": uuid.uuid4().hex[:8], "chat": chat_key, "service": svc["name"], "master": master,
         "start": start.isoformat(), "duration": svc["duration_min"], "name": out.get("client_name", ""),
         "phone": out.get("client_phone", ""), "status": "active", "created": now().isoformat(), "reminded": []}
    with LOCK:
        bs = bookings(biz["id"]); bs.append(b); jsave(_p("data", f"bookings_{biz['id']}.json"), bs)
    events.append({"type": "booking", "booking": b})
    return None


_RATE, RATE_MIN, RATE_DAY = {}, 20, 300


def _rate_limited(chat_key):
    """Лимит на чат: RATE_MIN сообщений/мин и RATE_DAY/сутки; сверх — ответ без вызова Gemini."""
    t = time.time()
    with LOCK:
        q = [x for x in _RATE.get(chat_key, []) if t - x < 86400]
        limited = len(q) >= RATE_DAY or sum(1 for x in q if t - x < 60) >= RATE_MIN
        if not limited:
            q.append(t)
        _RATE[chat_key] = q
    return limited


def handle(biz_id, chat_key, text):
    _TL.test = bool(_TEST_RX.search(str(chat_key)))
    if _rate_limited((biz_id, chat_key)):
        return {"reply": "Вы пишете очень часто 🙂 Давайте сделаем паузу на минуту и продолжим.", "events": []}
    biz = business(biz_id)
    hpath = _p("data", f"history_{biz_id}.json")
    with LOCK:
        hist = jload(hpath, {})
        h = hist.get(chat_key, [])[-HIST_MAX:]
    h.append({"role": "user", "text": text})
    events = []
    sensitive = bool(_ASK_RX.search(text))
    # На скидку/рассрочку/сумму не отрезаем «уточню у менеджера», а даём модели ответить по FAQ и вести дальше;
    # ничего сверх данных не обещать (страж reply_violates ниже).
    h_call = h + ([{"role": "user", "text": "[СИСТЕМА, клиент этого не видит] Клиент спрашивает про скидку, рассрочку, особые условия "
                   "или общую сумму. Ничего не обещай и не считай сумм сверх прайса и FAQ. Если в FAQ есть акция или способ оплаты "
                   "по этой теме — назови точно. Скажи, что индивидуальные условия уточнит администратор и ответит здесь же, и сразу "
                   "продолжи разговор: предложи подходящую услугу или время для записи. action=handoff."}] if sensitive else [])
    # «я выше спросил», «ответь да или нет», «и?» — модель теряла вопрос. Подсказываем его.
    if _BACKREF_RX.search(text):
        prev = [x["text"] for x in h[:-1] if x["role"] == "user" and not _BACKREF_RX.search(x["text"]) and len(x["text"].strip()) > 3]
        q = prev[-1] if prev else ""
        if q:
            h_call = h_call + [{"role": "user", "text": f"[СИСТЕМА, клиент этого не видит] Клиент ждёт прямой ответ на свой прошлый "
                                                        f"вопрос/просьбу: «{q[:200]}». Ответь именно на него, начни с «Да» или «Нет», если это уместно."}]
    for attempt in range(2):
        try:
            out = (MODEL or gemini)(system_prompt(biz, chat_key), h_call)
        except RuntimeError:
            return {"reply": "Извините, небольшая техническая заминка 🙏 Напишите, пожалуйста, ещё раз через минуту.", "events": []}
        _log(biz_id, chat_key, text, out)
        reply = out.get("reply", "").strip()
        act = out.get("action", "none")
        if act != "book":
            break
        problem = _try_book(biz, chat_key, out, events)
        if not problem:
            break
        # даём модели причину и просим исправиться (в историю не сохраняем)
        h_fix = h + [{"role": "model", "text": json.dumps(out, ensure_ascii=False)},
                     {"role": "user", "text": f"[СИСТЕМА, клиент этого не видит] Запись НЕ создана: {problem}. "
                                              "Не говори клиенту, что он записан. Исправь данные или уточни у клиента."}]
        try:
            out = (MODEL or gemini)(system_prompt(biz, chat_key), h_fix)
        except RuntimeError:
            out = {"reply": "Уточню время у администратора и вернусь к вам 🙏", "action": "handoff"}
        _log(biz_id, chat_key, "[retry]", out)
        reply, act = out.get("reply", "").strip(), out.get("action", "none")
        if act == "book" and not _try_book(biz, chat_key, out, events):
            break
        if act == "book":
            reply = "Это время, к сожалению, уже недоступно 🙈 Давайте подберём другое — какой день вам удобен?"
        break

    if sensitive and act != "book":
        act = "handoff"
    if act != "book" and reply_violates(biz, reply):
        return checkpoint(biz_id, chat_key, text, events)
    if act == "book":
        pass
    elif act == "cancel":
        with LOCK:
            bs = bookings(biz_id)
            for b in bs:
                if b["chat"] == chat_key and b["status"] == "active" and b["start"].startswith(f"{out.get('date')}T{out.get('time')}"):
                    b["status"] = "cancelled"; events.append({"type": "cancel", "booking": b})
            jsave(_p("data", f"bookings_{biz_id}.json"), bs)
    elif act == "handoff" and time.time() - _CP_LAST.get((biz_id, chat_key), 0) > 3600:  # владельцу не чаще раза в час
        _CP_LAST[(biz_id, chat_key)] = time.time()
        events.append({"type": "handoff", "text": text})

    h.append({"role": "model", "text": reply})
    with LOCK:
        hist = jload(hpath, {}); hist[chat_key] = h[-HIST_MAX:]; jsave(hpath, hist)
    return {"reply": reply, "events": events}


# Префиксы chat_key новых каналов. Вызов без prefix (WhatsApp, демо) их НЕ забирает,
# иначе чужой канал пометил бы напоминание «отправлено» и молча его потерял.
CHANNEL_PREFIXES = ("tgc", "ig")


def due_reminders(biz_id, prefix=None):
    """Записи, которым пора напомнить: за 24 ч и за 2 ч. Помечает как отправленные.
    prefix: только чаты этого канала (например "tgc" или "ig")."""
    res, n = [], now()
    with LOCK:
        bs = bookings(biz_id)
        for b in bs:
            if b["status"] != "active":
                continue
            chat = str(b.get("chat", ""))
            if (not chat.startswith(prefix)) if prefix else chat.startswith(CHANNEL_PREFIXES):
                continue
            left = dt.datetime.fromisoformat(b["start"]) - n
            for tag, hrs in (("24h", 24), ("2h", 2)):
                if tag not in b["reminded"] and dt.timedelta(0) < left <= dt.timedelta(hours=hrs):
                    b["reminded"].append(tag); res.append((tag, b))
        jsave(_p("data", f"bookings_{biz_id}.json"), bs)
    return res


def fmt_booking(b):
    s = dt.datetime.fromisoformat(b["start"])
    return f"{b['service']} · {b['master']} · {s.strftime('%d.%m %H:%M')} ({DAYS_RU[s.weekday()]}) · {b['name']} {b['phone']}"
