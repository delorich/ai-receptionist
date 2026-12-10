"""ig_setup.py на имитации Graph API: файлы -> app.json/clients/<biz>.json, подписка на вебхуки, без утечек.
py -X utf8 tests/test_ig_setup.py"""
import io, json, os, subprocess, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import mocks
sys.path.insert(0, ROOT)
from demo.sandbox import make_home
HOME = make_home('igsetup_home_')
g = mocks.Graph(); T = tempfile.mkdtemp(prefix="igsetup_"); C = os.path.join(T, "clients"); os.makedirs(C)
open(os.path.join(T, "app_secret.txt"), "w").write("SECRET_FROM_META\n")
open(os.path.join(C, "lavanda.token.txt"), "w").write("IGAA_PASTED_TOKEN\n")
env = {**os.environ, "AIADMIN_HOME": HOME, "IG_GRAPH_BASE": g.url, "IG_APP_JSON": os.path.join(T, "app.json"), "IG_CLIENTS_DIR": C}
r = subprocess.run([sys.executable, "-X", "utf8", os.path.join(ROOT, "src", "channels", "instagram", "ig_setup.py"), "lavanda", "--test-mode"],
                   env=env, capture_output=True, text=True, encoding="utf-8")
print(r.stdout, r.stderr)
app, acc = json.load(open(os.path.join(T, "app.json"))), json.load(open(os.path.join(C, "lavanda.json")))
sub = g.find("/subscribed_apps")
res = {
 "секрет перенесён в app.json, txt удалён": app["instagram_app_secret"] == "SECRET_FROM_META" and not os.path.exists(os.path.join(T, "app_secret.txt")),
 "verify_token сгенерирован": app["verify_token"].startswith("aiadmin-") and len(app["verify_token"]) > 20,
 "id аккаунта = user_id (как в entry.id вебхука)": acc["ig_user_id"] == "17841400000000001" and acc["username"] == "demo.lavanda",
 "токен сохранён, txt удалён": acc["access_token"] == "IGAA_PASTED_TOKEN" and not os.path.exists(os.path.join(C, "lavanda.token.txt")),
 "тестовый режим включён": acc["test_mode"] is True,
 "подписка messages,messaging_postbacks (поля Instagram Login)": sub and sub[-1][1]["subscribed_fields"] == ["messages,messaging_postbacks"],
 "путь Instagram Login записан, app-scoped id сохранён": acc.get("login") == "instagram" and acc.get("ig_app_user_id") == "app_scoped_1",
 "секрет и токен не напечатаны": "SECRET_FROM_META" not in r.stdout + r.stderr and "IGAA_PASTED_TOKEN" not in r.stdout + r.stderr,
}
for k, v in res.items(): print(("  ✔ " if v else "  ✘ ") + k)
print("ИТОГ ig_setup:", "ok" if all(res.values()) else "ПРОВАЛ"); sys.exit(0 if all(res.values()) else 1)
