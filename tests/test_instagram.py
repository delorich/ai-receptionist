"""Тест Instagram-канала на имитированных вебхуках Meta (без реальных аккаунтов, Graph API и Gemini).
py -X utf8 tests/test_instagram.py"""
import hashlib, hmac, io, json, os, sys, tempfile, threading, time, contextlib, urllib.request, urllib.error
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import mocks  # noqa: E402
sys.path.insert(0, ROOT)
from demo.sandbox import make_home  # noqa: E402
HOME = make_home("ig_")

FALLBACK_TOKEN = "AGENCY:TOKEN"
core, graph, tg = mocks.Core(), mocks.Graph(), mocks.Telegram("BIZBOT:TOKEN", extra_tokens=(FALLBACK_TOKEN,))


class _Fallback:  # сообщения резервному получателю (чат 42) идут через тот же имитатор Telegram
    token = FALLBACK_TOKEN
    sent = staticmethod(lambda: tg.sent(42))
    clear = staticmethod(tg.clear)


fallback = _Fallback()
TMP = tempfile.mkdtemp(prefix="ig_test_")
IGC, TGC = os.path.join(TMP, "ig"), os.path.join(TMP, "tg")
os.makedirs(IGC); os.makedirs(TGC)
SECRET, VTOKEN, IGID, ACCESS = "test_app_secret", "test_verify", "17841400000000001", "IGAA_TEST_TOKEN_SECRET"
json.dump({"app_id": "123", "app_secret": SECRET, "verify_token": VTOKEN, "graph_version": "v27.0"}, open(os.path.join(TMP, "app.json"), "w"))
json.dump({"ig_user_id": IGID, "access_token": ACCESS, "token_refreshed": int(time.time())}, open(os.path.join(IGC, "lavanda.json"), "w"))
json.dump({"fallback_tg_token": fallback.token, "fallback_tg_chat_ids": [42]}, open(os.path.join(TMP, "fallback.json"), "w"))
os.environ.update(CORE_URL=core.url, IG_GRAPH_BASE=graph.url, TG_API_BASE=tg.url, IG_APP_JSON=os.path.join(TMP, "app.json"),
                  IG_CLIENTS_DIR=IGC, TG_CLIENTS_DIR=TGC, AIADMIN_FALLBACK_CFG=os.path.join(TMP, "fallback.json"))
sys.path.insert(0, os.path.join(ROOT, "src", "channels", "instagram"))
sys.path.insert(0, os.path.join(ROOT, "src", "channels"))
LOG = io.StringIO()
with contextlib.redirect_stdout(LOG):
    import server as ig  # noqa: E402
    ig.app_cfg()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ig.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}/ig/webhook"
OK, FAIL = [], []
CLIENT, CLIENT_KZ = "990001", "990002"


def check(name, cond):
    (OK if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name, file=sys.__stdout__)


def http(method, url, body=None, headers=None):
    req = urllib.request.Request(url, body, headers or {}, method=method)
    try:
        r = urllib.request.urlopen(req, timeout=10)
        return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def post(payload, sign=True, secret=SECRET):
    raw = json.dumps(payload).encode()
    h = {"Content-Type": "application/json"}
    if sign:
        h["X-Hub-Signature-256"] = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return http("POST", URL, raw, h)


N = [0]


def dm(sender, text=None, echo=False, recipient=None, mid=None, attachments=None, **extra):
    N[0] += 1
    m = {"mid": mid or f"m_test{N[0]}"}
    if text is not None:
        m["text"] = text
    if echo:
        m["is_echo"] = True
    if attachments:
        m["attachments"] = attachments
    m.update(extra)
    ev = {"sender": {"id": IGID if echo else sender}, "recipient": {"id": recipient or (sender if echo else IGID)},
          "timestamp": int(time.time() * 1000), "message": m}
    return {"object": "instagram", "entry": [{"id": IGID, "time": int(time.time() * 1000), "messaging": [ev]}]}


def wait(cond, sec=6):
    end = time.time() + sec
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def last_graph():
    s = graph.sent()
    return s[-1] if s else (None, None)


with contextlib.redirect_stdout(LOG):
    print("1. Проверка вебхука (GET)", file=sys.__stdout__)
    code, body = http("GET", URL + f"?hub.mode=subscribe&hub.verify_token={VTOKEN}&hub.challenge=1158201444")
    check("верный verify_token -> 200 + challenge", code == 200 and body == "1158201444")
    code, _ = http("GET", URL + "?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=1")
    check("неверный verify_token -> 403", code == 403)

    print("2. Подпись X-Hub-Signature-256", file=sys.__stdout__)
    check("без подписи -> 403", post(dm(CLIENT, "привет"), sign=False)[0] == 403)
    check("чужой секрет -> 403", post(dm(CLIENT, "привет"), secret="evil")[0] == 403)
    time.sleep(0.3)
    check("неподписанные события не обработаны", not core.find("/handle"))

    print("3. Сообщение клиента -> ядро -> Graph API", file=sys.__stdout__)
    code, body = post(dm(CLIENT, "Здравствуйте! Сколько стоит маникюр?"))
    check("ответ Meta сразу 200 EVENT_RECEIVED", code == 200 and body == "EVENT_RECEIVED")
    check("ядро вызвано с chat_key ig<IGSID>", wait(lambda: core.find("/handle")) and core.find("/handle")[-1][2]["chat_key"] == f"ig{CLIENT}")
    wait(lambda: graph.sent())
    b, h = last_graph()
    check("ответ отправлен на /v27.0/<IG_ID>/messages", graph.find(f"/v27.0/{IGID}/messages") != [])
    check("тело {recipient:{id}, message:{text}}", b and b["recipient"]["id"] == CLIENT and b["message"]["text"].startswith(f"AI[ig{CLIENT}]"))
    check("токен в заголовке Authorization: Bearer", h and h.get("Authorization") == f"Bearer {ACCESS}")

    print("4. Повторная доставка того же события", file=sys.__stdout__)
    core.clear()
    p = dm(CLIENT, "Можно на завтра?", mid="m_dup1")
    post(p); post(p)
    wait(lambda: core.find("/handle")); time.sleep(0.5)
    check("одно и то же mid обработано один раз", len(core.find("/handle")) == 1)

    print("5. Казахский, вложения, сторис", file=sys.__stdout__)
    graph.clear(); core.clear()
    post(dm(CLIENT_KZ, "Сәлеметсіз бе, ертеңге жазылуға бола ма?"))
    wait(lambda: graph.sent())
    check("язык чата = kz", ig.ACC.state("lavanda").lang(CLIENT_KZ) == "kz")
    graph.clear()
    post(dm(CLIENT_KZ, None, attachments=[{"type": "audio", "payload": {"url": "https://x"}}]))
    check("голосовое -> 'только текст' на казахском", wait(lambda: graph.sent()) and "тек мәтінді" in last_graph()[0]["message"]["text"])
    graph.clear(); core.clear()
    post(dm(CLIENT, None, attachments=[{"type": "story_mention", "payload": {"url": "https://x"}}]))
    time.sleep(0.6)
    check("отметка в сторис -> бот молчит", not graph.sent() and not core.find("/handle"))
    core.down = True
    post(dm(CLIENT_KZ, "Бағасы қанша?"))
    check("ядро упало -> вежливый ответ на казахском", wait(lambda: graph.sent()) and "техникалық" in last_graph()[0]["message"]["text"])
    core.down = False
    check("и резервный получатель/владелец предупреждены", wait(lambda: any("Ядро не ответило" in x["text"] for x in fallback.sent())))

    print("6. Эхо: своё сообщение vs владелец ответил сам", file=sys.__stdout__)
    graph.clear()
    post(dm(CLIENT, "Есть окно в пятницу?"))
    wait(lambda: graph.sent())
    bot_mid = f"m_bot{graph.mid}"
    post(dm(CLIENT, echo=True, text=last_graph()[0]["message"]["text"], mid=bot_mid))
    time.sleep(0.5)
    st = ig.ACC.state("lavanda")
    check("эхо ответа бота -> паузы нет", not st.paused(CLIENT))
    post(dm(CLIENT, echo=True, text="Добрый день! Это Айгерим, давайте я сама подберу время", mid="m_owner1"))
    check("эхо сообщения владельца -> пауза 3 ч", wait(lambda: st.paused(CLIENT), 6))
    core.clear(); graph.clear()
    post(dm(CLIENT, "Хорошо, спасибо"))
    time.sleep(0.6)
    check("в паузе бот молчит", not core.find("/handle") and not graph.sent())
    st.resume(CLIENT)

    print("7. Запись / человек -> владельцу в Telegram", file=sys.__stdout__)
    fallback.clear()
    post(dm(CLIENT, "Да, запишите меня, Алия 87000000001"))
    check("без TG-бота клиента -> уведомление резервному получателю", wait(lambda: any("Новая запись" in x["text"] and "Instagram" in x["text"] for x in fallback.sent())))
    open(os.path.join(TGC, "lavanda.token"), "w").write(tg.token)
    json.dump({"owners": [7001]}, open(os.path.join(TGC, "lavanda.state.json"), "w"))
    post(dm(CLIENT, "Позовите человека"))
    check("есть TG-бот клиента с владельцем -> уведомление владельцу", wait(lambda: tg.sent(7001)) and "Нужен человек" in tg.sent(7001)[-1]["text"])

    print("8. Длинный ответ и ошибка окна 24 ч", file=sys.__stdout__)
    graph.clear()
    ok, _ = ig.send_text(ig.ACC.get(IGID), CLIENT, "Запись подтверждена. " * 100)
    sizes = [len(x[0]["message"]["text"].encode()) for x in graph.sent()]
    check("длинный ответ на кириллице -> части ≤1000 байт (лимит Instagram)", ok and len(sizes) >= 4 and max(sizes) <= 1000)
    check("резка по границе предложения", all(x[0]["message"]["text"].endswith(".") for x in graph.sent()[:-1]))
    graph.fail = True; tg.clear()
    post(dm(CLIENT, "Ау?"))
    check("Graph вернул ошибку окна -> владелец знает", wait(lambda: tg.sent(7001)) and "Не смог ответить" in tg.sent(7001)[-1]["text"])
    graph.fail = False

    print("9. Напоминания с учётом окна 24 ч", file=sys.__stdout__)
    graph.clear(); tg.clear()
    st.d["last_in"]["990003"] = time.time() - 30 * 3600  # клиент молчит 30 ч
    core.reminders = [
        {"chat": f"ig{CLIENT}", "tag": "2h", "biz_name": "Лаванда", "service": "Маникюр", "master": "Айгерим", "at": "20.11 15:00", "text": "x"},
        {"chat": "ig990003", "tag": "24h", "biz_name": "Лаванда", "service": "Маникюр", "master": "Айгерим", "at": "21.11 12:00", "text": "x"},
        {"chat": "tgc5001", "tag": "2h", "biz_name": "Лаванда", "service": "Маникюр", "master": "Айгерим", "at": "20.11 15:00", "text": "x"},
    ]
    ig.reminders_once()
    check("клиент писал недавно -> напоминание ушло в Direct", any(x[0]["recipient"]["id"] == CLIENT and "через 2 часа" in x[0]["message"]["text"] for x in graph.sent()))
    check("клиент молчит >24 ч -> боту нельзя, владельцу 'напомните сами'", not any(x[0]["recipient"]["id"] == "990003" for x in graph.sent())
          and tg.sent(7001) and "Напомните клиенту сами" in tg.sent(7001)[-1]["text"])
    check("напоминание Telegram-канала не тронуто", any(r["chat"] == "tgc5001" for r in core.reminders))

    print("10. Продление токена, чужой аккаунт, токены не в логах", file=sys.__stdout__)
    a = json.load(open(os.path.join(IGC, "lavanda.json")))
    a["token_refreshed"] = 0; json.dump(a, open(os.path.join(IGC, "lavanda.json"), "w")); time.sleep(0.05)
    ig.refresh_tokens_once()
    a = json.load(open(os.path.join(IGC, "lavanda.json")))
    rq = graph.find("/refresh_access_token")
    check("старый токен -> refresh_access_token?grant_type=ig_refresh_token", rq and rq[-1][1].get("grant_type") == ["ig_refresh_token"])
    check("новый токен сохранён в файл клиента", a["access_token"] == "NEW_LONG_TOKEN" and a["token_refreshed"] > 0)
    core.clear()
    other = dm(CLIENT, "привет"); other["entry"][0]["id"] = "17841499999999999"
    post(other); time.sleep(0.4)
    check("событие для неподключённого аккаунта игнорируется", not core.find("/handle"))
    print("11. Второй секрет (Instagram app secret) и тестовый режим", file=sys.__stdout__)
    ig.APP["instagram_app_secret"] = "ig_app_secret_2"
    core.clear()
    check("подпись Instagram app secret тоже принимается", post(dm("990010", "Сколько стоит?"), secret="ig_app_secret_2")[0] == 200)
    wait(lambda: core.find("/handle"))
    a = json.load(open(os.path.join(IGC, "lavanda.json"))); a["test_mode"] = True
    json.dump(a, open(os.path.join(IGC, "lavanda.json"), "w")); time.sleep(0.05)
    core.clear(); graph.clear()
    post(dm("990020", "Здравствуйте, хочу заказать рекламу")); time.sleep(0.6)
    check("test_mode: обычный человек (лид) -> бот молчит", not core.find("/handle") and not graph.sent())
    post(dm("990020", None, attachments=[{"type": "image", "payload": {"url": "https://x"}}])); time.sleep(0.5)
    check("test_mode: и на картинки нетестеру не отвечает", not graph.sent())
    post(dm("990021", "#тест"))
    check("test_mode: '#тест' -> приветствие демо", wait(lambda: graph.sent()) and "Здравствуйте" in last_graph()[0]["message"]["text"] and not core.find("/handle"))
    post(dm("990021", "Сколько стоит маникюр?"))
    check("test_mode: тестер дальше общается с ИИ", wait(lambda: core.find("/handle")) and core.find("/handle")[-1][2]["chat_key"] == "ig990021")

    print("12. Instagram Login рядом со старым путём", file=sys.__stdout__)
    check("выбор пути: IG-токен -> Instagram Login, даже если есть page_id",
          not ig.is_fb_login({"page_id": "P1", "access_token": "IGAAxx"}))
    check("выбор пути: page_id + EAA-токен -> старый путь через Страницу",
          ig.is_fb_login({"page_id": "P1", "access_token": "EAAxx"}))
    check("выбор пути: явный login перекрывает вид токена",
          ig.is_fb_login({"page_id": "P1", "access_token": "IGAAxx", "login": "facebook"})
          and not ig.is_fb_login({"page_id": "P1", "access_token": "EAAxx", "login": "instagram"}))
    a = json.load(open(os.path.join(IGC, "lavanda.json")))
    a.update(page_id="PAGE_OLD", ig_app_user_id="app_scoped_1", login="instagram")
    json.dump(a, open(os.path.join(IGC, "lavanda.json"), "w")); time.sleep(0.05)
    core.clear(); graph.clear()
    post(dm("990021", "А на завтра есть время?"))
    check("с page_id в файле, но login=instagram -> ответ через graph.instagram.com/<IG_ID>/messages",
          wait(lambda: graph.sent()) and graph.find(f"/v27.0/{IGID}/messages") != [])
    core.clear(); graph.clear()
    ch = dm("990021", "А маникюр сколько?"); ev = ch["entry"][0].pop("messaging")[0]
    ch["entry"][0]["changes"] = [{"field": "messages", "value": ev}]
    post(ch)
    check("DM в обёртке changes[{field: messages}] тоже обрабатывается", wait(lambda: core.find("/handle")) and wait(lambda: graph.sent()))
    core.clear(); graph.clear()
    al = dm("990021", "А педикюр?"); al["entry"][0]["id"] = "app_scoped_1"
    post(al)
    check("entry.id = app-scoped id из /me тоже узнаётся", wait(lambda: core.find("/handle")))
    check("алиасы id не дублируют аккаунт в списке", len(ig.ACC.all()) == 1)
    out = LOG.getvalue()
    check("токены и секреты не встречаются в логах", all(x not in out for x in (ACCESS, "NEW_LONG_TOKEN", SECRET, "ig_app_secret_2", tg.token, fallback.token)))

print(f"\nИТОГ Instagram-канал: {len(OK)} ок, {len(FAIL)} провал")
for f in FAIL:
    print("  ПРОВАЛ:", f)
sys.__stdout__.flush(); sys.stdout.flush()
os._exit(1 if FAIL else 0)
