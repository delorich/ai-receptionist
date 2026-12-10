"""Песочница для демо и тестов: временный AIADMIN_HOME с вымышленным салоном «Лаванда».

Ни ключей, ни сети, ни реальных данных: данные (businesses/, data/) живут во временной папке.
Вызывать ДО импорта src/core (корень данных читается при импорте).
"""
import os, shutil, sys, tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "src")
DEMO_BUSINESSES = os.path.join(REPO, "demo", "businesses")


def make_home(prefix="aiadmin_"):
    home = tempfile.mkdtemp(prefix=prefix)
    shutil.copytree(DEMO_BUSINESSES, os.path.join(home, "businesses"))
    os.makedirs(os.path.join(home, "data"))
    shutil.copy(os.path.join(REPO, "config.example.json"), os.path.join(home, "config.json"))
    os.environ["AIADMIN_HOME"] = home
    for p in (SRC, REPO):
        if p not in sys.path:
            sys.path.insert(0, p)
    return home
