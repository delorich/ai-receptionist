"""Очередь моделей Gemini/Gemma: лимиты RPM, остывание после 429/503, дубль на другую модель при задержке, срок.
Сеть не нужна: _gemini_once и urlopen подменены.   py -X utf8 tests/test_model_pool.py"""
import io, json, os, sys, time, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from demo.sandbox import make_home  # noqa: E402
make_home("pool_")
from core import brain  # noqa: E402

REAL_ONCE, REAL_GEMINI = brain._gemini_once, brain.gemini
OK, FAIL = [], []


def check(name, cond):
    (OK if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name)


def reset(pool, hedge=0.3, deadline=10):
    brain._USED.clear(); brain._COOL.clear()
    brain.CFG.update(gemini_pool=pool, gemini_hedge_sec=hedge, gemini_deadline_sec=deadline)


def http_error(code, body=b"{}"):
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(body))


print("1. Лимит запросов в минуту на модель")
reset([["a", 2], ["b", 1]])
order = [brain._take_model() for _ in range(4)]
check("порядок a, a, b, затем все заняты (None)", order == ["a", "a", "b", None])
reset([["a", 2], ["b", 1]])
check("exclude пропускает модель", brain._take_model(exclude=("a",)) == "b")
reset([["a", 1]])
brain._take_model()
brain._USED["a"] = [time.time() - 61]
check("через минуту квота освобождается", brain._take_model() == "a")

print("2. Остывание после ошибок")
reset([["a", 5], ["b", 5]])
brain._cool("a", http_error(429, b'{"error":{"details":[{"retryDelay":"7s"}]}}'))
check("429 с retryDelay=7 -> пауза ~8 с", 6 < brain._COOL["a"] - time.time() <= 8.5)
check("модель на паузе пропускается", brain._take_model() == "b")
brain._cool("b", http_error(429, b'{"error":{"message":"quota PerDay exceeded","details":[{"retryDelay":"20s"}]}}'))
check("суточный лимит (PerDay) -> пауза не меньше часа", brain._COOL["b"] - time.time() > 3500)
reset([["a", 5]])
brain._cool("a", http_error(503))
check("503 -> короткая пауза ~2 с", 0 < brain._COOL["a"] - time.time() <= 2.1)
reset([["a", 5]])
brain._cool("a", http_error(500))
check("прочая ошибка -> пауза 15 с", 13 < brain._COOL["a"] - time.time() <= 15.1)

print("3. gemini(): сбой первой модели -> ответ второй")
reset([["m1", 14], ["m2", 14], ["m3", 14]])
seen = []


def once_429(url, data, timeout):
    m = url.split("/models/")[1].split(":")[0]
    seen.append(m)
    if m == "m1":
        raise http_error(429, b'{"error":{"details":[{"retryDelay":"30s"}]}}')
    return {"reply": "ответ " + m, "action": "none"}


brain._gemini_once = once_429
r = brain.gemini("sys", [{"role": "user", "text": "привет"}])
check("ответила m2, m3 не трогали", r["reply"] == "ответ m2" and seen == ["m1", "m2"])
check("m1 ушла на паузу, следующий запрос идёт сразу на m2", (brain.gemini("sys", [{"role": "user", "text": "ещё"}])["reply"] == "ответ m2") and seen[-1] == "m2")

print("4. Дубль на другую модель, если первая отвечает слишком долго")
reset([["slow", 14], ["fast", 14]], hedge=0.3)
t0 = time.time()


def once_slow(url, data, timeout):
    m = url.split("/models/")[1].split(":")[0]
    if m == "slow":
        time.sleep(3)
    return {"reply": "ответ " + m, "action": "none"}


brain._gemini_once = once_slow
r = brain.gemini("sys", [{"role": "user", "text": "привет"}])
dt = time.time() - t0
check("победила быстрая модель", r["reply"] == "ответ fast")
check(f"не ждали медленную (вышло {dt:.1f} с < 3 с)", dt < 2.5)

print("5. Gemma не получает thinkingConfig, остальные получают")
reset([["gemini-x", 14], ["gemma-y", 14]], hedge=0.2)
bodies = {}


def once_body(url, data, timeout):
    m = url.split("/models/")[1].split(":")[0]
    bodies[m] = json.loads(data)
    if m == "gemini-x":
        time.sleep(1.2)
    return {"reply": "ok", "action": "none"}


brain._gemini_once = once_body
brain.gemini("sys", [{"role": "user", "text": "привет"}])
time.sleep(1.4)
check("gemini: thinkingConfig есть", "thinkingConfig" in bodies["gemini-x"]["generationConfig"])
check("gemma: thinkingConfig убран", "gemma-y" in bodies and "thinkingConfig" not in bodies["gemma-y"]["generationConfig"])
check("схема ответа (JSON) передаётся обеим", bodies["gemini-x"]["generationConfig"]["responseSchema"] == brain.SCHEMA)

print("6. Все модели недоступны: ошибка в срок, клиент получает вежливый ответ")
reset([["a", 14], ["b", 14]], deadline=2)


def once_500(url, data, timeout):
    raise http_error(500)


brain._gemini_once = once_500
t0 = time.time()
try:
    brain.gemini("sys", [{"role": "user", "text": "привет"}])
    raised = False
except RuntimeError:
    raised = True
check("RuntimeError после срока (≈2 с)", raised and 1.5 < time.time() - t0 < 5)


def down(system, history):
    raise RuntimeError("down")


brain.gemini = down
r = brain.handle("lavanda", "pool_chat", "привет")
check("handle(): «небольшая техническая заминка», событий нет", "заминка" in r["reply"] and r["events"] == [])
brain.gemini = REAL_GEMINI

print("7. Разбор ответа Gemini: размышления отбрасываются, обёртка ```json снимается")
brain._gemini_once = REAL_ONCE
brain.CFG["gemini_api_key"] = "test-key"
payload = {"candidates": [{"content": {"parts": [{"thought": True, "text": "думаю"},
                                                 {"text": "```json\n{\"reply\": \"Привет!\", \"action\": \"none\"}\n```"}]}}]}
captured = {}


class Resp(io.BytesIO):
    pass


def fake_urlopen(req, timeout=0):
    captured["url"], captured["key"] = req.full_url, req.get_header("X-goog-api-key")
    return Resp(json.dumps(payload).encode())


brain.urllib.request.urlopen = fake_urlopen
out = brain._gemini_once("https://generativelanguage.googleapis.com/v1beta/models/m:generateContent", b"{}", 5)
check("JSON из блока ```json получен, мысли отброшены", out == {"reply": "Привет!", "action": "none"})
check("ключ уходит в заголовке, а не в URL", captured["key"] == "test-key" and "test-key" not in captured["url"])
brain.CFG["gemini_api_key"] = "<YOUR_GEMINI_API_KEY>"
try:
    brain._gemini_once("u", b"{}", 5); no_key = False
except RuntimeError:
    no_key = True
check("плейсхолдер ключа -> понятная ошибка вместо запроса в сеть", no_key)

print(f"\nPASS {len(OK)}, FAIL {len(FAIL)}")
sys.stdout.flush()
os._exit(1 if FAIL else 0)
