"""Screenshots for the README, from the synthetic demo only (tools/synthetic_lab.py), never from real labs.

    python tools/demo.py --synthetic --rebuild      (in one shell)
    python tools/screenshots.py [out_dir]           (needs `pip install playwright` and `playwright install chromium`)
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
URL = "http://127.0.0.1:8772/"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "screenshots"
TOKEN = (Path.home() / ".spiderlab-synthetic" / "token").read_text().strip()


def open_page(b, width, height, mobile=False):
    ctx = b.new_context(viewport={"width": width, "height": height}, device_scale_factor=2, is_mobile=mobile, has_touch=mobile,
                        color_scheme="dark")
    page = ctx.new_page()
    page.goto(URL)
    page.evaluate("t => fetch('/api/login', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({token: t})})", TOKEN)
    page.evaluate("() => { localStorage.setItem('mc-recap', ''); localStorage.setItem('mc-lastlook', String(Date.now() / 1000)); }")
    return ctx, page


def view(page, name, lab=None, wait=6000):
    page.evaluate(f"() => {{ localStorage.setItem('mc-view', '{name}'); {f'localStorage.setItem(`mc-lab`, `{lab}`);' if lab else ''} }}")
    page.goto(URL + "?shot=" + name)
    page.wait_for_timeout(wait)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx, page = open_page(b, 1360, 900)
        view(page, "lab", "comb", 9000)
        page.screenshot(path=str(OUT / "lab.png"))
        page.evaluate("() => { LAB.q = 'Q-001'; renderLab(); }")
        page.wait_for_timeout(800)
        page.evaluate("() => { const s = [...document.querySelectorAll('#lab h3')].find(h => /Where it stands/.test(h.textContent)); if (s) s.scrollIntoView({block: 'start'}); }")
        page.wait_for_timeout(500)
        page.screenshot(path=str(OUT / "question.png"))
        view(page, "usage", None, 9000)
        page.evaluate("() => document.querySelector('section.tokens')?.scrollIntoView({block: 'start'})")
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / "scorecard.png"))
        page.evaluate("() => document.querySelector('section.plans')?.scrollIntoView({block: 'start'})")
        page.wait_for_timeout(1800)
        page.screenshot(path=str(OUT / "compute.png"))
        view(page, "chats", None, 5000)
        sid = page.evaluate("() => [...S.sessions.values()].find(s => /n ≤ 44 with symmetry/.test(s.title))?.id")
        if sid:
            page.evaluate(f"() => openSession('{sid}')")
            page.wait_for_timeout(2500)
        page.screenshot(path=str(OUT / "session.png"))
        ctx.close()
        ctx, page = open_page(b, 390, 844, mobile=True)
        view(page, "lab", "comb", 9000)
        page.screenshot(path=str(OUT / "phone-lab.png"))
        ctx.close()
        b.close()
    print("screenshots in", OUT)


if __name__ == "__main__":
    main()
