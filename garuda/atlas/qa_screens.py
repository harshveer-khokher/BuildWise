"""Visual QA: open the atlas in headless Chromium, visit every step, save a screenshot and console errors.

    python -m garuda serve --port 8765   (in another terminal)
    python atlas/qa_screens.py [base_url] [out_dir]
"""
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/atlas/"
out = Path(sys.argv[2] if len(sys.argv) > 2 else "outputs/qa/atlas")
out.mkdir(parents=True, exist_ok=True)
errors = []
with sync_playwright() as p:
    b = p.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"])
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.on("console", lambda m: errors.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") else None)
    pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    pg.goto(base, wait_until="networkidle", timeout=120_000)
    time.sleep(6)
    pg.screenshot(path=str(out / "00_hero.png"))
    n = pg.evaluate("document.querySelectorAll('.step[data-i]').length")
    waits = {0: 12, 1: 12, 3: 13, 4: 13, 7: 9, 8: 9, 10: 12, 13: 9}
    for i in range(n):
        pg.evaluate(f"document.querySelector('[data-i=\"{i}\"]').scrollIntoView({{block: 'center'}})")
        time.sleep(waits.get(i, 7))
        pg.screenshot(path=str(out / f"{i + 1:02d}.png"))
        print("step", i, "done", flush=True)
    b.close()
(out / "console.txt").write_text("\n".join(errors), encoding="utf8")
print(f"{n} steps; {len(errors)} console warnings/errors -> {out / 'console.txt'}")
