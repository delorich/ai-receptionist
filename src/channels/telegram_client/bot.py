"""Telegram-бот клиента (отдельный бот на каждый бизнес) -> ядро ИИ-администратора.

Запуск:  py -X utf8 -u channels/telegram_client/bot.py <biz_id>
Токен:   channels/telegram_client/clients/<biz_id>.token  (одна строка из @BotFather; в git не идёт)
Ядро:    core/api.py (CORE_URL, по умолчанию http://127.0.0.1:8765)

Как работает
- Клиенты пишут боту -> ответ ядра (/handle, chat_key "tgc<chat_id>"), язык ответа = язык клиента (рус/каз).
- Владелец привязывается один раз: бот при первом запуске кладёт код в clients/<biz_id>.owner_code.txt,
  владелец пишет боту «/owner КОД». Можно владельцев несколько (повторить с новым кодом: /newcode).
- Запись / отмена / «нужен человек» -> уведомление владельцу в его чат с ботом.
- Владелец ОТВЕЧАЕТ (reply) на уведомление или пересланное сообщение -> текст уходит клиенту от имени бота,
  а бот молчит в этом чате 3 часа (как в WhatsApp-канале). Пока пауза — сообщения клиента пересылаются владельцу.
  «/bot» ответом на сообщение клиента -> вернуть бота раньше; «/pause» ответом -> пауза 3 ч без ответа.
- Режим Telegram Business (если у владельца Telegram Premium: Настройки -> Telegram для бизнеса -> Чат-боты):
  бот отвечает прямо в ЛИЧНЫХ чатах владельца; если владелец сам написал клиенту — пауза 3 ч в этом чате.
- Напоминания клиентам за 24 ч и 2 ч (GET /reminders?prefix=tgc).
"""
import hmac, json, os, random, sys, threading, time, traceback, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import chan_common as cc  # noqa: E402

TG_BASE = os.environ.get("TG_API_BASE", "https://api.telegram.org").rstrip("/")
PREFIX = "tgc"
CLIENTS = os.environ.get("TG_CLIENTS_DIR", os.path.join(HERE, "clients"))


class Bot:
    def __init__(self, biz_id, token=None):
        self.biz = biz_id
        self.name = cc.biz_name(biz_id)
        if not self.name:
            raise SystemExit(f"нет businesses/{biz_id}.json")
        if token is None:
            tpath = os.path.join(CLIENTS, f"{biz_id}.token")
            try:
                token = open(tpath, encoding="utf-8").read().strip()
            except FileNotFoundError:
                raise SystemExit(f"нет файла токена clients/{biz_id}.token")
        self.api_url = f"{TG_BASE}/bot{token}/"
        self.st = cc.State(os.path.join(CLIENTS, f"{biz_id}.state.json"), {
            "owners": [], "owner_code": "", "paused": {}, "lang": {}, "relay": {}, "users": {},
            "biz_conn": {}, "chat_conn": {}, "offset": 0, "owner_fail": {}})
        self.chat_locks, self.locks_lock = {}, threading.Lock()
        self.me = None
        if not self.st.d["owners"] and not self.st.d["owner_code"]:
            self.new_owner_code()

    # ---------- Telegram API ----------
    def call(self, method, **p):
        req = urllib.request.Request(self.api_url + method, json.dumps(p, ensure_ascii=False).encode(),
                                     {"Content-Type": "application/json"})
        try:
            return json.load(urllib.request.urlopen(req, timeout=70))
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="ignore")[:200]
            if p.get("parse_mode") and "parse" in body:
                p.pop("parse_mode")
                return self.call(method, **p)
            cc.log(self.biz, "tg api error", method, e.code, body)
            return {}
        except (OSError, ValueError) as e:
            cc.log(self.biz, "tg net error", method, type(e).__name__)
            return {}

    def send(self, chat, text, conn="auto", **kw):
        """conn: None = прямой чат с ботом; id = Business-чат владельца; "auto" = как клиент писал последний раз."""
        p = {"chat_id": chat, "text": text[:4096], **kw}
        if conn == "auto":
            conn = self.st.d["chat_conn"].get(str(chat))
        if conn:
            p["business_connection_id"] = conn
        return self.call("sendMessage", **p).get("result")

    # ---------- владельцы ----------
    def new_owner_code(self):
        code = "".join(random.SystemRandom().choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10))
        with self.st.lock:
            self.st.d["owner_code"] = code
            self.st.save()
        self.write_owner_file()
        cc.log(self.biz, "код владельца записан в clients/%s.owner_code.txt" % self.biz)

    def write_owner_file(self):
        code = self.st.d["owner_code"]
        if not code:
            return
        link = f"https://t.me/{self.me['username']}?start=own{code}" if self.me else ""
        with open(os.path.join(CLIENTS, f"{self.biz}.owner_code.txt"), "w", encoding="utf-8") as f:
            f.write(f"Владелец: откройте ссылку и нажмите «Запустить»:\n{link}\n\nили напишите боту: /owner {code}\n" if link
                    else f"Напишите боту: /owner {code}\n")

    def is_owner(self, uid):
        return uid in self.st.d["owners"]

    def notify_owners(self, text, client_chat=None):
        for o in self.st.d["owners"]:
            msg = self.send(o, text, conn=None)
            if msg and client_chat is not None:
                with self.st.lock:
                    rl = self.st.d["relay"]
                    rl[f"{o}:{msg['message_id']}"] = str(client_chat)
                    if len(rl) > 2000:  # не раздуваем файл
                        for k in list(rl)[:500]:
                            rl.pop(k)
                    self.st.save()

    def who(self, chat):
        u = self.st.d["users"].get(str(chat), {})
        nm = u.get("name") or f"id{chat}"
        return f"{nm} (@{u['username']})" if u.get("username") else nm

    # ---------- обработка ----------
    def lock_for(self, chat):
        with self.locks_lock:
            return self.chat_locks.setdefault(str(chat), threading.Lock())

    def on_update(self, u):
        if "business_connection" in u:
            return self.on_biz_conn(u["business_connection"])
        if "business_message" in u:
            return self.on_business_message(u["business_message"])
        m = u.get("message")
        if not m or m.get("chat", {}).get("type") != "private":
            return  # группы/каналы игнорируем
        with self.lock_for(m["chat"]["id"]):
            self.on_private(m)

    def remember_user(self, m):
        f = m.get("from", {})
        info = {"name": " ".join(x for x in [f.get("first_name"), f.get("last_name")] if x), "username": f.get("username", "")}
        with self.st.lock:
            if self.st.d["users"].get(str(m["chat"]["id"])) != info:
                self.st.d["users"][str(m["chat"]["id"])] = info
                self.st.save()

    def on_private(self, m):
        chat, uid = m["chat"]["id"], m.get("from", {}).get("id")
        text = (m.get("text") or m.get("caption") or "").strip()
        self.remember_user(m)
        with self.st.lock:  # клиент пишет боту напрямую -> отвечаем напрямую
            if self.st.d["chat_conn"].pop(str(chat), None):
                self.st.save()

        # привязка владельца: «/owner КОД» или ссылка t.me/<бот>?start=own<КОД> (одно нажатие)
        if text.startswith("/start own"):
            text = "/owner " + text[len("/start own"):]
        if text.startswith("/owner"):
            code = text.split(maxsplit=1)[1].strip() if " " in text else ""
            fail = self.st.d["owner_fail"].get(str(uid), {})
            if fail.get("until", 0) > time.time():
                cc.log(self.biz, "/owner: uid заблокирован", uid)
                return
            if self.st.d["owner_code"] and hmac.compare_digest(code, self.st.d["owner_code"]):
                with self.st.lock:
                    self.st.d["owner_fail"].pop(str(uid), None)
                    if uid not in self.st.d["owners"]:
                        self.st.d["owners"].append(uid)
                    self.st.d["owner_code"] = ""
                    self.st.save()
                try:
                    os.remove(os.path.join(CLIENTS, f"{self.biz}.owner_code.txt"))
                except OSError:
                    pass
                self.send(chat, f"✅ Вы владелец бота «{self.name}». Сюда будут приходить записи, отмены и вопросы, где нужен человек.\n\n"
                                "Ответьте (свайп → «Ответить») на уведомление — текст уйдёт клиенту, а бот замолчит в этом чате на 3 часа.\n"
                                "/bot ответом — вернуть бота раньше · /pause ответом — пауза без ответа · /status — состояние")
                cc.log(self.biz, "владелец привязан")
            else:
                with self.st.lock:
                    n = fail.get("n", 0) + 1
                    self.st.d["owner_fail"][str(uid)] = {"n": n, "until": time.time() + 86400 if n >= 5 else 0}
                    self.st.save()
                cc.log(self.biz, "/owner: неверный код", uid, n)
                self.send(chat, "Код не подошёл.", conn=None)
            return

        if self.is_owner(uid):
            if self.owner_command(m, text):
                return

        if text.startswith("/start"):
            kk = m.get("from", {}).get("language_code") == "kk"
            self.send(chat, cc.t(self.st.lang(chat, "сәлем" if kk else None), "hello", name=self.name), conn=None)
            return
        if not text:
            self.send(chat, cc.t(self.st.lang(chat), "only_text"), conn=None)
            return
        lang = self.st.lang(chat, text)
        if self.st.paused(chat):  # владелец ведёт диалог сам — пересылаем ему
            self.notify_owners(f"💬 {self.who(chat)}:\n{text}\n\n(бот на паузе — ответьте на это сообщение)", client_chat=chat)
            return
        self.ai_reply(chat, text, lang)

    def ai_reply(self, chat, text, lang, conn=None):
        kw = {"business_connection_id": conn} if conn else {}
        with cc.Typing(lambda: self.call("sendChatAction", chat_id=chat, action="typing", **kw)):
            r = cc.core_handle(self.biz, f"{PREFIX}{chat}", text)
        if not r:
            self.send(chat, cc.t(lang, "tech"), conn=conn)
            self.notify_owners(f"⚠️ Ядро не ответило клиенту {self.who(chat)}. Сообщение: «{text[:300]}»", client_chat=chat)
            return
        self.send(chat, r["reply"], conn=conn)
        for e in r.get("events", []):
            if e["type"] == "booking":
                self.notify_owners(f"✅ Новая запись ({self.who(chat)}):\n{e['text']}", client_chat=chat)
            elif e["type"] == "cancel":
                self.notify_owners(f"❌ Отмена ({self.who(chat)}):\n{e['text']}", client_chat=chat)
            elif e["type"] == "handoff":
                self.notify_owners(f"🙋 Нужен человек: {self.who(chat)}\n«{e['text']}»\n\nОтветьте на это сообщение — я передам клиенту.", client_chat=chat)

    def owner_command(self, m, text):
        """True, если сообщение владельца обработано как служебное."""
        chat = m["chat"]["id"]
        rep = m.get("reply_to_message")
        target = self.st.d["relay"].get(f"{chat}:{rep['message_id']}") if rep else None
        if text == "/status":
            p = [c for c in self.st.d["paused"] if self.st.paused(c)]
            self.send(chat, f"Бот «{self.name}» работает. Клиентов: {len(self.st.d['users'])}. На паузе чатов: {len(p)}. "
                            f"Владельцев: {len(self.st.d['owners'])}. Business-подключение: {'да' if self.st.d['biz_conn'] else 'нет'}.")
            return True
        if text == "/newcode":
            self.new_owner_code()
            self.send(chat, "Новый код владельца записан в файл на сервере.")
            return True
        if not target:
            return False  # обычное сообщение владельца = он тестирует бота как клиент
        if text == "/bot":
            self.st.resume(target)
            self.send(chat, f"🤖 Бот снова отвечает {self.who(target)}.")
            return True
        if text == "/pause":
            self.st.pause(target)
            self.send(chat, f"⏸ Бот молчит в чате с {self.who(target)} 3 часа.")
            return True
        if not text:
            self.send(chat, "Пока передаю клиенту только текст.")
            return True
        if self.send(target, text):
            self.st.pause(target)
            self.send(chat, "📨 Отправлено клиенту. Бот молчит в этом чате 3 часа (/bot ответом — вернуть раньше).")
        else:
            self.send(chat, "Не получилось отправить (клиент мог заблокировать бота).")
        return True

    # ---------- Telegram Business (Premium владельца) ----------
    def on_biz_conn(self, bc):
        with self.st.lock:
            ok = bc.get("is_enabled", False)
            rights = bc.get("rights") or {}
            can_reply = rights.get("can_reply", bc.get("can_reply", False))
            if ok:
                self.st.d["biz_conn"][bc["id"]] = {"user": bc["user"]["id"], "can_reply": bool(can_reply)}
                if bc["user"]["id"] not in self.st.d["owners"]:
                    # не владелец (не привязан через /owner): подключение игнорируем
                    self.st.d["biz_conn"].pop(bc["id"], None)
                    self.st.save()
                    cc.log(self.biz, "business connection от чужого id проигнорировано", bc["user"]["id"])
                    return
            else:
                self.st.d["biz_conn"].pop(bc["id"], None)
            self.st.save()
        cc.log(self.biz, "business connection", "on" if ok else "off", "can_reply" if can_reply else "read-only")

    def on_business_message(self, m):
        conn_id = m.get("business_connection_id")
        conn = self.st.d["biz_conn"].get(conn_id)
        if not conn or m.get("chat", {}).get("type") != "private":
            return
        chat = m["chat"]["id"]
        with self.lock_for(chat):
            if m.get("from", {}).get("id") == conn["user"]:
                if not m.get("sender_business_bot"):  # владелец написал сам, не бот
                    self.st.pause(chat)
                    cc.log(self.biz, "пауза: владелец ответил сам (business)")
                return
            with self.st.lock:
                if self.st.d["chat_conn"].get(str(chat)) != conn_id:
                    self.st.d["chat_conn"][str(chat)] = conn_id
                    self.st.save()
            self.remember_user(m)
            text = (m.get("text") or m.get("caption") or "").strip()
            if not text or self.st.paused(chat) or not conn["can_reply"]:
                return  # в личке владельца на нетекст не отвечаем — владелец видит сам
            self.ai_reply(chat, text, self.st.lang(chat, text), conn=conn_id)

    # ---------- напоминания ----------
    def reminders_once(self):
        for r in cc.core_reminders(self.biz, PREFIX):
            chat = str(r.get("chat", ""))[len(PREFIX):]
            if chat:
                self.send(chat, cc.reminder_text(r, self.st.lang(chat)))

    def reminders_loop(self):
        while True:
            try:
                self.reminders_once()
            except Exception:
                traceback.print_exc()
            time.sleep(60)

    # ---------- цикл ----------
    def single_instance(self):
        """Два процесса на один токен = ошибки 409 у Telegram. Второй экземпляр тихо выходит."""
        try:
            import msvcrt
        except ImportError:
            return
        self._lockf = open(os.path.join(CLIENTS, f"{self.biz}.lock"), "w")
        try:
            msvcrt.locking(self._lockf.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit(f"{self.biz}: бот уже запущен")

    def run(self):
        self.single_instance()
        me = self.call("getMe").get("result")
        if not me:
            raise SystemExit("токен не подошёл или нет сети (getMe)")
        self.me = me
        self.write_owner_file()  # теперь известен ник бота -> в файле ссылка в одно нажатие
        cc.log(self.biz, f"бот @{me.get('username')} запущен; владельцев: {len(self.st.d['owners'])}")
        threading.Thread(target=self.reminders_loop, daemon=True).start()
        pool = ThreadPoolExecutor(8)
        while True:
            r = self.call("getUpdates", offset=self.st.d["offset"], timeout=50,
                          allowed_updates=["message", "business_connection", "business_message"])
            res = r.get("result", [])
            for u in res:
                pool.submit(self._safe, u)
            if res:
                with self.st.lock:
                    self.st.d["offset"] = res[-1]["update_id"] + 1
                    self.st.save()
            if not r:
                time.sleep(3)

    def _safe(self, u):
        try:
            self.on_update(u)
        except Exception:
            traceback.print_exc()


if __name__ == "__main__":
    if len(sys.argv) < 2 or not sys.argv[1].replace("_", "").isalnum():
        raise SystemExit("usage: bot.py <biz_id>")
    Bot(sys.argv[1]).run()
