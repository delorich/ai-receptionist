"""Тест правок по security-review (без реального Telegram и Gemini).
py -X utf8 tests/test_security.py"""
import io, os, sys, tempfile, threading, contextlib, urllib.request, urllib.error, json
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "src"))
import mocks  # noqa: E402
sys.path.insert(0, ROOT)
from demo.sandbox import make_home  # noqa: E402
HOME = make_home("sec_")

core_mock, tg = mocks.Core(), mocks.Telegram()
TMP = tempfile.mkdtemp(prefix="sec_test_")
os.environ.update(CORE_URL=core_mock.url, TG_API_BASE=tg.url, TG_CLIENTS_DIR=TMP)
sys.path.insert(0, os.path.join(ROOT, "src", "channels", "telegram_client"))
sys.path.insert(0, os.path.join(ROOT, "src", "channels"))
import bot as tgbot  # noqa: E402
from core import api, brain  # noqa: E402

OK, FAIL = [], []


def check(name, cond):
    (OK if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name)


# ---- API: ключ и Content-Type
calls = []
brain.gemini = lambda system, hist: calls.append(1) or {"reply": "ok", "action": "none"}
srv = ThreadingHTTPServer(("127.0.0.1", 0), api.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}/handle"
BODY = json.dumps({"biz_id": "lavanda", "chat_key": "sec_api", "text": "привет"}).encode()


def post(headers):
    try:
        return urllib.request.urlopen(urllib.request.Request(URL, BODY, headers), timeout=20).status
    except urllib.error.HTTPError as e:
        return e.code


key = api.api_secret()
check("/handle без ключа -> 401/403", post({"Content-Type": "application/json"}) in (401, 403))
check("/handle с неверным ключом -> 401/403", post({"Content-Type": "application/json", "X-Api-Key": "x"}) in (401, 403))
check("/handle text/plain -> 415/403", post({"Content-Type": "text/plain", "X-Api-Key": key}) in (415, 403))
check("/handle с ключом и JSON -> 200", post({"Content-Type": "application/json", "X-Api-Key": key}) == 200)
try:
    urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/reminders?biz_id=lavanda", timeout=10)
    code = 200
except urllib.error.HTTPError as e:
    code = e.code
check("/reminders без ключа -> 401", code == 401)
try:
    urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/reminders?biz_id=../x",
                                                  headers={"X-Api-Key": key}), timeout=10)
    code = 200
except urllib.error.HTTPError as e:
    code = e.code
check("/reminders с мусорным biz_id -> 400", code == 400)

# ---- лимит сообщений: 21-е за минуту без Gemini
calls.clear()
reps = [brain.handle("lavanda", "sec_rate", f"м{i}")["reply"] for i in range(21)]
check("20 сообщений дошли до Gemini", len(calls) == 20)
check("21-е -> ответ-лимит без Gemini", len(calls) == 20 and "очень часто" in reps[20])

# ---- Telegram: business_connection от чужого id, /owner
out = io.StringIO()
with contextlib.redirect_stdout(out):
    b = tgbot.Bot("lavanda", token=tg.token)
    code1 = b.st.d["owner_code"]
    b.on_update({"business_connection": {"id": "c1", "user": {"id": 999}, "is_enabled": True, "can_reply": True}})
check("код владельца >= 8 символов", len(code1) >= 8)
check("business_connection от чужого id -> не владелец", 999 not in b.st.d["owners"] and "c1" not in b.st.d["biz_conn"])
with contextlib.redirect_stdout(out):
    for i in range(6):
        b.on_update({"message": {"message_id": i + 1, "chat": {"id": 888, "type": "private"}, "from": {"id": 888, "first_name": "x"}, "text": "/owner wrong000"}})
    b.on_update({"message": {"message_id": 50, "chat": {"id": 888, "type": "private"}, "from": {"id": 888, "first_name": "x"}, "text": "/owner " + code1}})
check("после 5 неверных попыток верный код тоже блокируется (6-я попытка)", 888 not in b.st.d["owners"])
with contextlib.redirect_stdout(out):
    b.on_update({"message": {"message_id": 60, "chat": {"id": 777, "type": "private"}, "from": {"id": 777, "first_name": "y"}, "text": "/owner " + code1}})
check("верный код у не заблокированного -> владелец", 777 in b.st.d["owners"])
with contextlib.redirect_stdout(out):
    b.on_update({"business_connection": {"id": "c2", "user": {"id": 777}, "is_enabled": True, "can_reply": True}})
check("business_connection от владельца принят", "c2" in b.st.d["biz_conn"])

print(f"\nPASS {len(OK)}, FAIL {len(FAIL)}")
sys.exit(1 if FAIL else 0)
