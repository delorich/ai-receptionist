"""Имитации для тестов каналов: ядро (/handle, /reminders), Telegram Bot API, Graph API Instagram.
Никаких реальных сетевых запросов и аккаунтов."""
import json, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs


class Mock:
    def __init__(self):
        self.calls = []          # (path, query, body)
        self.lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def _do(self):
                u = urlparse(self.path)
                n = int(self.headers.get("Content-Length", 0) or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    body = {"_raw": raw.decode(errors="ignore")}
                with outer.lock:
                    outer.calls.append((u.path, parse_qs(u.query), body, dict(self.headers)))
                code, obj = outer.route(u.path, parse_qs(u.query), body, dict(self.headers))
                b = json.dumps(obj, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            do_GET = do_POST = _do

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()

    def find(self, path_end):
        with self.lock:
            return [c for c in self.calls if c[0].endswith(path_end)]

    def clear(self):
        with self.lock:
            self.calls.clear()


class Core(Mock):
    """Имитация core/api.py. Ключевые слова в тексте -> события."""

    def __init__(self):
        self.reminders = []
        self.down = False
        super().__init__()

    def route(self, path, q, body, hdr):
        if self.down:
            return 500, {"error": "down"}
        if path == "/handle":
            t = body["text"].lower()
            ev = []
            if "запиши" in t or "жазыл" in t:
                ev = [{"type": "booking", "text": "Маникюр · Айгерим · 20.11 15:00 (чт) · Алия 87000000001"}]
            elif "отмен" in t:
                ev = [{"type": "cancel", "text": "Маникюр · Айгерим · 20.11 15:00 (чт) · Алия 87000000001"}]
            elif "человек" in t:
                ev = [{"type": "handoff", "text": body["text"]}]
            return 200, {"reply": f"AI[{body['chat_key']}]: {body['text']}", "events": ev}
        if path == "/reminders":
            pref = q.get("prefix", [""])[0]
            out = [r for r in self.reminders if r["chat"].startswith(pref)]
            self.reminders = [r for r in self.reminders if not r["chat"].startswith(pref)]
            return 200, out
        return 404, {}


class Telegram(Mock):
    """Имитация api.telegram.org/bot<token>/<method>."""

    def __init__(self, token="TEST:TOKEN", extra_tokens=()):
        self.token, self.updates, self.mid, self.blocked = token, [], 100, set()
        self.tokens = (token, *extra_tokens)
        super().__init__()

    def route(self, path, q, body, hdr):
        pre = next((f"/bot{t}/" for t in self.tokens if path.startswith(f"/bot{t}/")), None)
        if not pre:
            return 401, {"ok": False, "description": "Unauthorized"}
        m = path[len(pre):]
        if m == "getMe":
            return 200, {"ok": True, "result": {"id": 999, "is_bot": True, "username": "test_biz_bot"}}
        if m == "getUpdates":
            off = body.get("offset", 0)
            res = [u for u in self.updates if u["update_id"] >= off]
            return 200, {"ok": True, "result": res}
        if m == "sendMessage":
            if str(body.get("chat_id")) in self.blocked:
                return 403, {"ok": False, "description": "Forbidden: bot was blocked by the user"}
            self.mid += 1
            return 200, {"ok": True, "result": {"message_id": self.mid, "chat": {"id": body["chat_id"]}, "text": body["text"]}}
        if m == "sendChatAction":
            return 200, {"ok": True, "result": True}
        return 400, {"ok": False}

    def sent(self, chat=None):
        return [c[2] for c in self.find("/sendMessage") if chat is None or str(c[2]["chat_id"]) == str(chat)]


class Graph(Mock):
    """Имитация graph.instagram.com: /vXX/<id>/messages, /refresh_access_token."""

    def __init__(self):
        self.mid, self.fail = 0, False
        super().__init__()

    def route(self, path, q, body, hdr):
        if path.endswith("/messages"):
            if self.fail:
                return 400, {"error": {"message": "(#10) This message is sent outside of allowed window.", "code": 10, "error_subcode": 2534022}}
            self.mid += 1
            return 200, {"recipient_id": body["recipient"]["id"], "message_id": f"m_bot{self.mid}"}
        if path.endswith("/refresh_access_token"):
            return 200, {"access_token": "NEW_LONG_TOKEN", "token_type": "bearer", "expires_in": 5184000}
        if path.endswith("/me"):
            return 200, {"user_id": "17841400000000001", "username": "demo.lavanda", "account_type": "Business", "id": "app_scoped_1"}
        if path.endswith("/subscribed_apps"):
            return 200, {"success": True}
        if path.endswith("/subscriptions"):
            return 200, {"success": True}
        return 404, {"error": {"message": "unknown"}}

    def sent(self):
        return [(c[2], c[3]) for c in self.find("/messages")]
