"""Подключение Instagram-аккаунта к боту (один раз на аккаунт).

py -X utf8 channels/instagram/ig_setup.py <biz_id> [--test-mode]

Что нужно заранее (руками, в Блокноте, см. docs/CHANNELS.md):
  channels/instagram/app_secret.txt           — «Instagram app secret» из Meta (один раз на приложение)
  channels/instagram/clients/<biz_id>.token.txt — токен из кнопки «Generate token»
Скрипт: создаёт app.json (секрет + случайный verify_token), узнаёт id/ник аккаунта, подписывает аккаунт
на вебхуки (messages, messaging_postbacks), пишет clients/<biz_id>.json ("login": "instagram") и удаляет .txt.
Если раньше был токен Страницы (старый путь), он сохраняется в "page_access_token".
Значения токенов/секретов не печатает.
"""
import json, os, secrets, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import server as ig  # noqa: E402
import chan_common as cc  # noqa: E402


def read_txt(p):
    try:
        return open(p, encoding="utf-8-sig").read().strip()
    except FileNotFoundError:
        return ""


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args or not args[0].replace("_", "").isalnum():
        raise SystemExit("usage: ig_setup.py <biz_id> [--test-mode]")
    biz, test_mode = args[0], "--test-mode" in sys.argv
    if not cc.biz_name(biz):
        raise SystemExit(f"нет businesses/{biz}.json")
    os.makedirs(ig.CLIENTS, exist_ok=True)

    # 1. приложение
    app = ig.jload(ig.APP_PATH, {})
    sec_file = os.path.join(os.path.dirname(ig.APP_PATH), "app_secret.txt")
    sec = read_txt(sec_file)
    if sec:
        app["instagram_app_secret"] = sec
    if not (app.get("instagram_app_secret") or app.get("app_secret")):
        raise SystemExit("нет секрета: вставьте «Instagram app secret» в channels/instagram/app_secret.txt")
    app.setdefault("verify_token", "aiadmin-" + secrets.token_urlsafe(12))
    app.setdefault("graph_version", "v27.0")
    ig.jsave(ig.APP_PATH, app)
    if sec:
        os.remove(sec_file)
    ig.app_cfg()
    print("✔ приложение: секрет сохранён в app.json")

    # 2. аккаунт
    acc_path = os.path.join(ig.CLIENTS, f"{biz}.json")
    acc = ig.jload(acc_path, {})
    tok_file = os.path.join(ig.CLIENTS, f"{biz}.token.txt")
    tok = read_txt(tok_file) or acc.get("access_token", "")
    if not tok:
        raise SystemExit(f"нет токена: вставьте токен из «Generate token» в channels/instagram/clients/{biz}.token.txt")
    me, err = ig.graph("GET", f"{ig.ver()}/me", tok, query={"fields": "user_id,username,account_type"})
    if err:
        raise SystemExit(f"✘ токен не подошёл: {err.get('message', '')[:200]}")
    ig_id = str(me.get("user_id") or me.get("id"))
    print(f"✔ аккаунт @{me.get('username')} ({me.get('account_type', '?')}), id {ig_id}")
    # Instagram Login: поля вебхука messages (эхо приходит внутри него с is_echo) и messaging_postbacks.
    # «message_echoes» в Instagram Login нет — с ним Meta отклоняет всю подписку.
    fields = "messages,messaging_postbacks"
    r, err = ig.graph("POST", f"{ig.ver()}/me/subscribed_apps", tok, query={"subscribed_fields": fields})
    if err:
        print(f"⚠ подписка аккаунта на вебхуки не прошла: {err.get('message', '')[:200]}\n"
              "  (повторите после настройки Webhooks в Meta: Callback URL + Verify token)")
    else:
        print(f"✔ аккаунт подписан на сообщения ({fields})")
    old = str(acc.get("access_token", ""))
    if old and old != tok and not old.startswith("IG"):
        acc["page_access_token"] = old  # старый токен Страницы не теряем: вернуть = "login": "facebook" + этот токен
    acc.update(ig_user_id=ig_id, ig_app_user_id=str(me.get("id", "")), username=me.get("username", ""),
               access_token=tok, login="instagram",
               token_refreshed=acc.get("token_refreshed") if old == tok else int(time.time()),
               test_mode=test_mode or acc.get("test_mode", False))
    ig.jsave(acc_path, acc)
    if os.path.exists(tok_file):
        os.remove(tok_file)
    print(f"✔ сохранено: clients/{biz}.json (бизнес «{cc.biz_name(biz)}», тестовый режим: {'да — отвечаю только на #тест' if acc['test_mode'] else 'нет'})")
    url = read_txt(os.path.join(os.path.dirname(ig.APP_PATH), "tunnel_url.txt"))
    print("\nДля Meta → Webhooks (только на экране, никуда не пересылать):")
    print(f"  Callback URL: {url + '/ig/webhook' if url else '(поднимите HTTPS-туннель до 127.0.0.1:8770)'}")
    print(f"  Verify token: {app['verify_token']}")


if __name__ == "__main__":
    main()
