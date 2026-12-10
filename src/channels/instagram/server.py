"""Instagram Direct -> ядро ИИ-администратора (Instagram API with Instagram Login, вебхуки Meta).

Запуск:  py -X utf8 -u channels/instagram/server.py          (слушает 127.0.0.1:8770)
Наружу:  любой HTTPS-туннель до 127.0.0.1:8770 (например cloudflared tunnel --url http://127.0.0.1:8770)

Файлы (в git не идут, значения в логи не пишем):
  channels/instagram/app.json            {"app_secret" и/или "instagram_app_secret", "verify_token", "graph_version"}
  channels/instagram/clients/<biz_id>.json  {"ig_user_id", "ig_app_user_id", "username", "access_token" (60 дн.), "test_mode",
                                             "login": "instagram"|"facebook"; для старого пути ещё "page_id"}
  Путь выбирает is_fb_login(): токен «IG…» -> Instagram Login (graph.instagram.com), page_id + «EAA…» -> старый путь через Страницу.
  (оба создаёт ig_setup.py из файлов, которые владелец кладёт руками; см. docs/CHANNELS.md)
  test_mode=true: бот отвечает только тем, кто написал «#тест» (безопасно включать на живом аккаунте).

Что делает
- GET  /ig/webhook  — проверка вебхука Meta (hub.mode/hub.verify_token/hub.challenge).
- POST /ig/webhook  — проверка подписи X-Hub-Signature-256 (HMAC-SHA256 тела секретом приложения),
  ответ 200 сразу, обработка в фоне: текст клиента -> /handle (chat_key "ig<IGSID>") -> ответ через Graph API.
- Эхо (is_echo) сообщения, которое отправил НЕ бот = владелец ответил сам из Instagram -> бот молчит в чате 3 ч.
- Запись / отмена / «нужен человек» -> уведомление владельцу в Telegram (его бот из telegram_client, иначе резервному получателю).
- Напоминания 24 ч / 2 ч — только если клиент писал за последние 24 ч (правило окна Meta),
  иначе владельцу уходит «напомните сами».
- Long-lived токен (60 дней) продлевается автоматически раз в ~20 дней.
"""
import hashlib, hmac, json, os, sys, threading, time, traceback, urllib.request, urllib.error, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("AIADMIN_HOME") or os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.dirname(HERE))
import chan_common as cc  # noqa: E402

PREFIX = "ig"
WINDOW = 24 * 3600
APP_PATH = os.environ.get("IG_APP_JSON", os.path.join(HERE, "app.json"))
CLIENTS = os.environ.get("IG_CLIENTS_DIR", os.path.join(HERE, "clients"))
GRAPH = os.environ.get("IG_GRAPH_BASE", "https://graph.instagram.com").rstrip("/")
TG_BASE = os.environ.get("TG_API_BASE", "https://api.telegram.org").rstrip("/")
TG_CLIENTS = os.environ.get("TG_CLIENTS_DIR", os.path.join(os.path.dirname(HERE), "telegram_client", "clients"))
MAX_BYTES = 1000  # лимит текста Instagram: 1000 байт UTF-8 (кириллица = 2 байта, ~490 букв); длинное режем
REFRESH_EVERY = 20 * 86400


def jload(p, d):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return d


def jsave(p, data):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


class Accounts:
    """clients/<biz_id>.json -> аккаунты; перечитываются при изменении файлов (подключение без перезапуска)."""

    def __init__(self):
        self.lock, self.sig, self.by_ig, self.states = threading.RLock(), None, {}, {}

    def _scan(self):
        os.makedirs(CLIENTS, exist_ok=True)
        files = sorted(f for f in os.listdir(CLIENTS) if f.endswith(".json") and not f.endswith(".state.json"))
        sig = tuple((f, os.path.getmtime(os.path.join(CLIENTS, f))) for f in files)
        if sig == self.sig:
            return
        by = {}
        for f in files:
            biz = f[:-5]
            a = jload(os.path.join(CLIENTS, f), {})
            if a.get("ig_user_id") and a.get("access_token") and cc.biz_name(biz):
                for k in own_ids(a):
                    by[k] = {**a, "biz": biz}
        self.by_ig, self.sig = by, sig

    def get(self, ig_id):
        with self.lock:
            self._scan()
            return self.by_ig.get(str(ig_id))

    def all(self):
        with self.lock:
            self._scan()
            return list({a["biz"]: a for a in self.by_ig.values()}.values())  # без дублей по алиасам id

    def state(self, biz):
        with self.lock:
            if biz not in self.states:
                self.states[biz] = cc.State(os.path.join(CLIENTS, f"{biz}.state.json"),
                                            {"paused": {}, "lang": {}, "last_in": {}, "bot_mids": [], "seen": []})
            return self.states[biz]

    def update_token(self, biz, token):
        with self.lock:
            p = os.path.join(CLIENTS, f"{biz}.json")
            a = jload(p, {})
            a.update(access_token=token, token_refreshed=int(time.time()))
            jsave(p, a)
            self.sig = None


ACC = Accounts()
APP = {}
POOL = ThreadPoolExecutor(8)
CHAT_LOCKS, CL_LOCK = {}, threading.Lock()


def app_cfg():
    global APP
    APP = jload(APP_PATH, {})
    return APP


def ver():
    return APP.get("graph_version", "v27.0")


# ---------- Graph API ----------
FB_GRAPH = os.environ.get("FB_GRAPH_BASE", "https://graph.facebook.com").rstrip("/")


def is_fb_login(acc):
    """Какой путь Meta у аккаунта (основной путь — Instagram API with Instagram Login).

    - Instagram Login: токен пользователя Instagram (начинается с «IG…», 60 дней, продлевается сам),
      отправка POST graph.instagram.com/<ver>/<ig_user_id>/messages.
    - Старый путь (вход через Facebook): page_id + токен страницы/системного пользователя («EAA…»),
      отправка graph.facebook.com/<page_id>/messages. Оставлен: работает, если в файле клиента такой токен.
    Явный выбор: "login": "instagram" | "facebook" в clients/<biz>.json. Иначе — по виду токена,
    иначе по наличию page_id."""
    login = str(acc.get("login", "")).lower()
    if login in ("instagram", "facebook"):
        return login == "facebook"
    if str(acc.get("access_token", "")).startswith("IG"):
        return False
    return bool(acc.get("page_id"))


def own_ids(acc):
    """Все id нашего аккаунта: user_id (entry.id вебхука) и id из /me (app-scoped) — Meta шлёт то одно, то другое."""
    return {str(x) for x in (acc.get("ig_user_id"), acc.get("ig_app_user_id")) if x}


def graph(method, path, token, body=None, query=None, base=None):
    url = f"{(base or GRAPH)}/{path.lstrip('/')}"
    if query:
        url += "?" + urllib.parse.urlencode(query)
    hdr = {"Authorization": f"Bearer {token}"}
    data = None
    if body is not None:
        data, hdr["Content-Type"] = json.dumps(body, ensure_ascii=False).encode(), "application/json"
    req = urllib.request.Request(url, data, hdr, method=method)
    try:
        return json.load(urllib.request.urlopen(req, timeout=30)), None
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e).get("error", {})
        except ValueError:
            err = {"message": f"HTTP {e.code}"}
        return None, err
    except (OSError, ValueError) as e:
        return None, {"message": type(e).__name__}


def split_bytes(text, limit=MAX_BYTES):
    """Режет текст на части ≤ limit байт UTF-8, по возможности по границе предложения/слова."""
    parts, cur = [], ""
    for ch in text:
        if len((cur + ch).encode()) > limit:
            cut = max(cur.rfind(". "), cur.rfind("! "), cur.rfind("? "), cur.rfind(chr(10)))
            cut = cut + 1 if cut > len(cur) // 2 else (cur.rfind(" ") if cur.rfind(" ") > len(cur) // 2 else len(cur))
            parts.append(cur[:cut].rstrip()); cur = cur[cut:].lstrip()
        cur += ch
    if cur.strip() or not parts:
        parts.append(cur.strip())
    return parts


def send_text(acc, igsid, text):
    """Отправка (с разбиением). -> (ok, err). Запоминает mid, чтобы эхо своих сообщений не ставило паузу."""
    st = ACC.state(acc["biz"])
    parts = split_bytes(text)
    for p in parts:
        with RB_LOCK:
            RECENT_BOT[igsid] = [x for x in RECENT_BOT.get(igsid, []) if time.time() - x[0] < 120][-10:] + [(time.time(), p)]
        if is_fb_login(acc):
            r, err = graph("POST", f"{ver()}/{acc['page_id']}/messages", acc["access_token"],
                           {"recipient": {"id": igsid}, "messaging_type": "RESPONSE", "message": {"text": p}},
                           base=FB_GRAPH)
        else:
            r, err = graph("POST", f"{ver()}/{acc['ig_user_id']}/messages", acc["access_token"],
                           {"recipient": {"id": igsid}, "message": {"text": p}})
        if err:
            cc.log(acc["biz"], "ig send error", err.get("code"), err.get("error_subcode"), str(err.get("message"))[:150])
            return False, err
        with st.lock:
            st.d["bot_mids"] = (st.d["bot_mids"] + [r.get("message_id")])[-500:]
            st.save()
    return True, None


# ---------- уведомления владельцу (Telegram) ----------
def notify_owner(biz, text):
    """Через Telegram-бота этого бизнеса (если подключён и есть владелец), иначе — резервному получателю из config."""
    token, chats = None, []
    tpath = os.path.join(TG_CLIENTS, f"{biz}.token")
    if os.path.exists(tpath):
        token = open(tpath, encoding="utf-8").read().strip()
        chats = jload(os.path.join(TG_CLIENTS, f"{biz}.state.json"), {}).get("owners", [])
    if not chats:
        cfg = jload(os.environ.get("AIADMIN_FALLBACK_CFG", os.path.join(ROOT, "config.json")), {})
        token, chats = cfg.get("fallback_tg_token"), cfg.get("fallback_tg_chat_ids", [])
        text = f"[{cc.biz_name(biz)} · Instagram] {text}"
    for c in chats:
        try:
            req = urllib.request.Request(f"{TG_BASE}/bot{token}/sendMessage", json.dumps(
                {"chat_id": c, "text": text[:4096]}, ensure_ascii=False).encode(), {"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=20).read()
        except (OSError, ValueError) as e:
            cc.log(biz, "notify error", type(e).__name__)


# ---------- обработка событий ----------
def chat_lock(key):
    with CL_LOCK:
        return CHAT_LOCKS.setdefault(key, threading.Lock())


RECENT_BOT, RB_LOCK = {}, threading.Lock()  # igsid -> [(время, текст)] — что бот только что отправил


def is_bot_echo(st, igsid, mid, text, wait=3.0):
    """Эхо может прийти раньше, чем Graph API вернул message_id отправки: сверяем mid, потом текст, ждём до 3 с."""
    deadline = time.time() + wait
    while True:
        if mid and mid in st.d["bot_mids"]:
            return True
        with RB_LOCK:
            if any(t == text for ts, t in RECENT_BOT.get(igsid, []) if time.time() - ts < 120):
                return True
        if time.time() >= deadline:
            return False
        time.sleep(0.3)


def handle_event(acc, ev):
    biz, mine = acc["biz"], own_ids(acc)
    st = ACC.state(biz)
    sender, recip = str(ev.get("sender", {}).get("id", "")), str(ev.get("recipient", {}).get("id", ""))
    msg = ev.get("message")
    text = None
    if msg:
        mid = msg.get("mid")
        with st.lock:  # Meta может прислать одно событие повторно
            if mid and mid in st.d["seen"]:
                return
            if mid:
                st.d["seen"] = (st.d["seen"] + [mid])[-1000:]
                st.save()
        if msg.get("is_echo"):
            if recip and not is_bot_echo(st, recip, mid, msg.get("text")):
                st.pause(recip)  # владелец ответил сам из Instagram
                cc.log(biz, "пауза: владелец ответил сам")
            return
        if msg.get("is_deleted") or sender in mine:
            return
        text = (msg.get("text") or "").strip()
        if not text and msg.get("quick_reply"):
            text = msg["quick_reply"].get("payload", "")
        if not text and msg.get("reply_to", {}).get("story"):
            text = ""  # ответ на сторис без текста — пропускаем
        if not text:
            kinds = {a.get("type") for a in msg.get("attachments", [])}
            if kinds & {"story_mention", "share", "ig_reel", "reel", "like_heart"} or msg.get("is_unsupported"):
                return  # отметки в сторис, репосты, сердечки — не отвечаем
            if kinds and not (acc.get("test_mode") and sender not in st.d.get("testers", [])):
                with chat_lock(biz + sender):
                    st.d["last_in"][sender] = time.time(); st.save()
                    if not st.paused(sender):
                        send_text(acc, sender, cc.t(st.lang(sender), "only_text"))
            return
    elif ev.get("postback"):
        text = (ev["postback"].get("title") or ev["postback"].get("payload") or "").strip()
    if not text or sender in mine:
        return  # реакции, прочтения и пр.

    with chat_lock(biz + sender):
        with st.lock:
            st.d["last_in"][sender] = time.time()
            st.save()
        if acc.get("test_mode") and sender not in st.d.setdefault("testers", []):
            # тестовый режим на живом аккаунте: отвечаем только тем, кто написал кодовое слово, остальных не трогаем
            if text.strip().lower() not in ("#тест", "#test", "#демо"):
                return
            with st.lock:
                st.d["testers"].append(sender); st.save()
            send_text(acc, sender, cc.t(st.lang(sender, text), "hello", name=cc.biz_name(biz)))
            return
        lang = st.lang(sender, text)
        if st.paused(sender):
            return  # владелец ведёт диалог сам, он видит сообщения в Instagram
        r = cc.core_handle(biz, f"{PREFIX}{sender}", text)
        if not r:
            send_text(acc, sender, cc.t(lang, "tech"))
            notify_owner(biz, f"⚠️ Ядро не ответило клиенту в Instagram. Сообщение: «{text[:300]}»")
            return
        ok, err = send_text(acc, sender, r["reply"])
        if not ok:
            notify_owner(biz, f"⚠️ Не смог ответить клиенту в Instagram ({err.get('message', '')[:120]}). Его сообщение: «{text[:300]}»")
        for e in r.get("events", []):
            if e["type"] == "booking":
                notify_owner(biz, f"✅ Новая запись (Instagram):\n{e['text']}")
            elif e["type"] == "cancel":
                notify_owner(biz, f"❌ Отмена (Instagram):\n{e['text']}")
            elif e["type"] == "handoff":
                notify_owner(biz, f"🙋 Нужен человек в Instagram Direct:\n«{e['text']}»\n\n"
                                  "Ответьте клиенту в приложении Instagram — бот в этом чате замолчит на 3 часа.")


def process(payload):
    if payload.get("object") != "instagram":
        return
    for entry in payload.get("entry", []):
        acc = ACC.get(entry.get("id"))
        evs = list(entry.get("messaging", []))
        # Тот же DM может прийти в обёртке changes[{field, value}] (так Meta шлёт на части приложений) — разворачиваем
        for ch in entry.get("changes", []):
            if ch.get("field") in ("messages", "messaging_postbacks") and isinstance(ch.get("value"), dict):
                evs.append(ch["value"])
        if not acc:
            # эхо приходит с entry.id аккаунта; если аккаунт не подключён — игнорируем
            cc.log("ig: событие для неподключённого аккаунта")
            continue
        for ev in evs:
            try:
                handle_event(acc, ev)
            except Exception:
                traceback.print_exc()


SIG_SEEN = set()


def valid_signature(raw, header):
    """Meta подписывает тело секретом приложения. В доке не уточнено, какой секрет на пути Instagram Login
    (App Secret из App settings > Basic или Instagram app secret) — принимаем любой из двух, пишем в лог, какой подошёл."""
    if not header or not header.startswith("sha256="):
        return False
    for name in ("app_secret", "instagram_app_secret"):
        secret = APP.get(name, "")
        if secret and hmac.compare_digest(hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest(), header[7:]):
            if name not in SIG_SEEN:
                SIG_SEEN.add(name); cc.log(f"ig: подпись совпала с {name}")
            return True
    return False


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="text/plain"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            return self._send(200, json.dumps({"ok": True, "accounts": len(ACC.all())}), "application/json")
        if u.path == "/ig/webhook":
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            vt = APP.get("verify_token", "")
            if q.get("hub.mode") == "subscribe" and vt and hmac.compare_digest(q.get("hub.verify_token", ""), vt):
                cc.log("ig: вебхук подтверждён Meta")
                return self._send(200, q.get("hub.challenge", ""))
            return self._send(403, "forbidden")
        self._send(404, "not found")

    def do_POST(self):
        if urlparse(self.path).path != "/ig/webhook":
            return self._send(404, "not found")
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n > 1_000_000:
            return self._send(413, "too large")
        raw = self.rfile.read(n)
        if not valid_signature(raw, self.headers.get("X-Hub-Signature-256", "")):
            cc.log("ig: отклонён запрос с неверной подписью")
            return self._send(403, "bad signature")
        try:
            payload = json.loads(raw)
        except ValueError:
            return self._send(400, "bad json")
        self._send(200, "EVENT_RECEIVED")  # Meta ждёт быстрый 200, иначе повторяет
        POOL.submit(process, payload)

    def log_message(self, *a):
        pass


# ---------- фоновые задачи ----------
def reminders_once():
    for acc in ACC.all():
        st = ACC.state(acc["biz"])
        for r in cc.core_reminders(acc["biz"], PREFIX):
            igsid = str(r.get("chat", ""))[len(PREFIX):]
            last = st.d["last_in"].get(igsid, 0)
            if time.time() - last < WINDOW - 300:
                ok, _ = send_text(acc, igsid, cc.reminder_text(r, st.lang(igsid)))
                if ok:
                    continue
            notify_owner(acc["biz"], f"⏰ Напомните клиенту сами (Instagram не даёт боту писать, если клиент молчит больше 24 ч): "
                                     f"{r.get('service', '')} {r.get('at', '')}, {'завтра' if r.get('tag') == '24h' else 'через 2 часа'}.")


def refresh_tokens_once():
    for acc in ACC.all():
        if is_fb_login(acc):   # токен страницы/системного пользователя не продлевается
            continue
        if time.time() - acc.get("token_refreshed", 0) < REFRESH_EVERY:
            continue
        r, err = graph("GET", "refresh_access_token", acc["access_token"],
                       query={"grant_type": "ig_refresh_token", "access_token": acc["access_token"]})
        if r and r.get("access_token"):
            ACC.update_token(acc["biz"], r["access_token"])
            cc.log(acc["biz"], "ig: токен продлён")
        else:
            cc.log(acc["biz"], "ig: не удалось продлить токен", (err or {}).get("message", "")[:120])
            notify_owner(acc["biz"], "⚠️ Не получилось продлить доступ Instagram. Нужно заново выдать токен (см. docs/CHANNELS.md).")


def background():
    n = 0
    while True:
        try:
            reminders_once()
            if n % 360 == 0:  # раз в ~6 ч
                refresh_tokens_once()
        except Exception:
            traceback.print_exc()
        n += 1
        time.sleep(60)


def main(port=None):
    app_cfg()
    if not (APP.get("app_secret") or APP.get("instagram_app_secret")) or not APP.get("verify_token"):
        raise SystemExit("нет channels/instagram/app.json с секретом и verify_token (запустите ig_setup.bat)")
    port = port or int(APP.get("port", 8770))
    threading.Thread(target=background, daemon=True).start()
    cc.log(f"instagram webhook on 127.0.0.1:{port}/ig/webhook; аккаунтов: {len(ACC.all())}")
    for a in ACC.all():  # только режим, без токенов
        cc.log(a["biz"], "ig: путь", "Facebook Login (graph.facebook.com, страница)" if is_fb_login(a)
               else "Instagram Login (graph.instagram.com, токен IG)")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()


if __name__ == "__main__":
    main()
