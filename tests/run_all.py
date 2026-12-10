"""Прогон всех тестов: py -X utf8 tests/run_all.py   (ключи и интернет не нужны)"""
import glob, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
rows, bad = [], 0
for f in sorted(glob.glob(os.path.join(HERE, "test_*.py"))):
    t0 = time.time()
    r = subprocess.run([sys.executable, "-X", "utf8", f], capture_output=True, text=True, encoding="utf-8")
    last = [l for l in (r.stdout + r.stderr).strip().splitlines() if l.strip()][-1:] or [""]
    rows.append((os.path.basename(f), r.returncode, time.time() - t0, last[0]))
    bad += r.returncode != 0
    if r.returncode:
        print(r.stdout[-1500:], r.stderr[-1500:])
for name, rc, sec, last in rows:
    print(f"{'PASS' if rc == 0 else 'FAIL'}  {name:<26} {sec:5.1f} с  {last}")
print(f"\nИТОГО: {len(rows) - bad} из {len(rows)} файлов тестов зелёные")
sys.exit(1 if bad else 0)
