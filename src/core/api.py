"""Локальный HTTP-вход в ядро для каналов (WhatsApp клиента и др.).

py -X utf8 core/api.py  -> http://127.0.0.1:8765
POST /handle {"biz_id","chat_key","text"} -> {"reply","events":[...]}
GET  /reminders?biz_id=..[&prefix=tgc|ig] -> [{chat, text, tag, biz_name, service, master, at}] (пора отправить)
"""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # src/
from core import brain

def _secret_file():
    return os.path.join(brain.ROOT, "data", "api_secret.txt")


def api_secret():
    """Общий секрет ядра (data/api_secret.txt, создаётся при первом запуске). Его шлют все внутренние клиенты."""
    try:
        s = open(_secret_file(), encoding="utf-8").read().strip()
        if s:
            return s
    except OSError:
        pass
    import secrets
    s = secrets.token_hex(24)
    os.makedirs(os.path.dirname(_secret_file()), exist_ok=True)
    with open(_secret_file(), "w", encoding="utf-8") as f:
        f.write(s)
    return s


def _biz_ok(biz_id):
    return isinstance(biz_id, str) and biz_id.replace("_", "").isalnum() and bool(brain.business(biz_id))


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def _authed(self):
        import hmac
        return hmac.compare_digest(self.headers.get("X-Api-Key", ""), api_secret())

    def do_POST(self):
        if urlparse(self.path).path != "/handle":
            return self._send(404, {"error": "not found"})
        if not self._authed():
            return self._send(401, {"error": "unauthorized"})
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return self._send(415, {"error": "json only"})
        try:
            d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            biz_id = d["biz_id"]
            if not _biz_ok(biz_id):
                return self._send(400, {"error": "bad biz_id"})
            r = brain.handle(biz_id, str(d["chat_key"]), str(d["text"])[:2000])
            ev = [{"type": e["type"], "text": brain.fmt_booking(e["booking"]) if "booking" in e else e.get("text", "")} for e in r["events"]]
            self._send(200, {"reply": r["reply"], "events": ev})
        except Exception as e:
            self._send(500, {"error": str(e)[:300]})

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            return self._send(200, {"ok": True})
        if u.path == "/reminders":
            if not self._authed():
                return self._send(401, {"error": "unauthorized"})
            q = parse_qs(u.query)
            biz_id, prefix = q.get("biz_id", [""])[0], q.get("prefix", [""])[0] or None
            try:
                if not _biz_ok(biz_id):
                    return self._send(400, {"error": "bad biz_id"})
                bname = brain.business(biz_id).get("name", "")
                out = []
                for tag, b in brain.due_reminders(biz_id, prefix):
                    when = "завтра" if tag == "24h" else "через 2 часа"
                    at = brain.fmt_booking(b).split(' · ')[2]
                    out.append({"chat": b["chat"], "text": f"⏰ Напоминание из {bname}: {when} у вас {b['service']} "
                                f"({at}). Ждём вас! Если планы поменялись — просто напишите.",
                                "tag": tag, "biz_name": bname, "service": b["service"], "master": b["master"], "at": at})
                return self._send(200, out)
            except Exception as e:
                return self._send(500, {"error": str(e)[:300]})
        self._send(404, {"error": "not found"})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    api_secret()
    print("api on 127.0.0.1:8765", flush=True)
    ThreadingHTTPServer(("127.0.0.1", 8765), H).serve_forever()
