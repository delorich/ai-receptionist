"""Общее для каналов клиента (Telegram, Instagram): вызов ядра, язык, тексты, состояние.

Ядро: core/api.py (по умолчанию http://127.0.0.1:8765, переопределяется CORE_URL).
Секреты (токены) в логи не пишем никогда.
"""
import json, os, re, threading, time, urllib.request, urllib.error

CORE = os.environ.get("CORE_URL", "http://127.0.0.1:8765").rstrip("/")
PAUSE_SEC = 3 * 3600  # владелец ответил сам -> бот молчит в этом чате 3 часа
KZ_RE = re.compile(r"[әғқңөұүһіӘҒҚҢӨҰҮҺІ]|\b(сәлем|салем|рахмет|қалай|бар ма|жоқ|иә)\b", re.I)


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def lang_of(text, prev="ru"):
    """kz, если есть казахские буквы/слова; ru, если кириллица без них; иначе прежний язык."""
    if KZ_RE.search(text or ""):
        return "kz"
    if re.search(r"[а-яё]", text or "", re.I):
        return "ru"
    return prev


T = {
    "ru": {
        "only_text": "Я пока понимаю только текст 🙂 Напишите вопрос словами.",
        "tech": "Извините, небольшая техническая заминка 🙏 Напишите, пожалуйста, ещё раз через минуту.",
        "hello": "Здравствуйте! Это администратор «{name}» 🤖 Спросите цену, свободное время или запишитесь — отвечу сразу.",
        "remind": "⏰ Напоминание из «{name}»: {when} у вас {service} ({at}). Ждём вас! Если планы поменялись — просто напишите.",
        "24h": "завтра", "2h": "через 2 часа",
    },
    "kz": {
        "only_text": "Әзірге тек мәтінді түсінемін 🙂 Сұрағыңызды сөзбен жазыңыз.",
        "tech": "Кешіріңіз, шағын техникалық ақау 🙏 Бір минуттан кейін қайта жазыңызшы.",
        "hello": "Сәлеметсіз бе! Бұл «{name}» әкімшісі 🤖 Бағаны, бос уақытты сұраңыз немесе жазылыңыз — бірден жауап беремін.",
        "remind": "⏰ «{name}» еске салады: {when} сізде {service} ({at}). Күтеміз! Жоспар өзгерсе — жай ғана жазыңыз.",
        "24h": "ертең", "2h": "2 сағаттан кейін",
    },
}


def t(lang, key, **kw):
    return T.get(lang, T["ru"])[key].format(**kw)


def home():
    """Корень данных (как brain.ROOT): AIADMIN_HOME или корень репозитория."""
    return os.environ.get("AIADMIN_HOME") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _core_key():
    try:
        return open(os.path.join(home(), "data", "api_secret.txt"), encoding="utf-8").read().strip()
    except OSError:
        return ""


def core_handle(biz_id, chat_key, text):
    """-> {"reply", "events":[{"type","text"}]} или None при ошибке ядра."""
    try:
        req = urllib.request.Request(CORE + "/handle", json.dumps(
            {"biz_id": biz_id, "chat_key": chat_key, "text": text}, ensure_ascii=False).encode(),
            {"Content-Type": "application/json", "X-Api-Key": _core_key()})
        r = json.load(urllib.request.urlopen(req, timeout=120))
        return r if r.get("reply") else None
    except (OSError, ValueError) as e:
        log("core error", type(e).__name__, str(e)[:120])
        return None


def core_reminders(biz_id, prefix):
    try:
        return json.load(urllib.request.urlopen(urllib.request.Request(
            f"{CORE}/reminders?biz_id={biz_id}&prefix={prefix}", headers={"X-Api-Key": _core_key()}), timeout=30))
    except (OSError, ValueError) as e:
        log("core reminders error", type(e).__name__)
        return []


def reminder_text(r, lang):
    if not r.get("tag"):
        return r["text"]
    return t(lang, "remind", name=r["biz_name"], when=t(lang, r["tag"]), service=r["service"], at=r["at"])


class State:
    """Маленькое JSON-состояние канала (паузы, язык чатов, владельцы...). Потокобезопасно."""

    def __init__(self, path, default):
        self.path, self.lock = path, threading.RLock()
        try:
            with open(path, encoding="utf-8") as f:
                self.d = {**default, **json.load(f)}
        except (FileNotFoundError, json.JSONDecodeError):
            self.d = default

    def save(self):
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.d, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)

    def paused(self, chat):
        return self.d["paused"].get(str(chat), 0) > time.time()

    def pause(self, chat, sec=PAUSE_SEC):
        with self.lock:
            self.d["paused"][str(chat)] = time.time() + sec
            self.save()

    def resume(self, chat):
        with self.lock:
            self.d["paused"].pop(str(chat), None)
            self.save()

    def lang(self, chat, text=None):
        with self.lock:
            cur = self.d["lang"].get(str(chat), "ru")
            if text is not None:
                new = lang_of(text, cur)
                if new != cur:
                    self.d["lang"][str(chat)] = new
                    self.save()
                return new
            return cur


def biz_name(biz_id):
    try:
        with open(os.path.join(home(), "businesses", f"{biz_id}.json"), encoding="utf-8") as f:
            return json.load(f).get("name", biz_id)
    except (OSError, ValueError):
        return None


class Typing:
    """Статус «печатает…» в Telegram, пока ждём ответ модели.
    Telegram сам гасит статус через ~5 с, поэтому повторяем каждые 4 с до выхода из with."""
    def __init__(self, send_action, every=4.0):
        self.f, self.every, self.stop = send_action, every, threading.Event()

    def _ping(self):
        try:
            self.f()
        except Exception:
            pass

    def _loop(self):
        while not self.stop.wait(self.every):
            self._ping()

    def __enter__(self):
        self._ping()
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.stop.set()
