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
CODE_FILE = Path.home() / ".spiderlab-synthetic" / "private" / "director-session"  # the synthetic director's login code
CODE = CODE_FILE.read_text().strip() if CODE_FILE.exists() else ""
LOGIN = """async ([code, token]) => { const post = (b) => fetch('/api/login', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)});
  let r = code ? await post({token: code, code}) : null; if (!r || r.status !== 200) await post({token}); }"""


def open_page(b, width, height, mobile=False):
    ctx = b.new_context(viewport={"width": width, "height": height}, device_scale_factor=2, is_mobile=mobile, has_touch=mobile,
                        color_scheme="dark")
    page = ctx.new_page()
    page.goto(URL)
    page.evaluate(LOGIN, [CODE, TOKEN])
    page.evaluate("() => { localStorage.setItem('mc-recap', ''); localStorage.setItem('mc-lastlook', String(Date.now() / 1000)); }")
    return ctx, page


def view(page, name, lab=None, wait=6000, box=None):
    """Opens a place; for a lab, `box` is which of its four boxes is open (dirs, ops, blocked, needs, or none)."""
    page.evaluate(f"() => {{ localStorage.setItem('sl-view', '{name}'); localStorage.setItem('mc-panes', '[]'); localStorage.removeItem('sl-adv'); "
                  f"{f'localStorage.setItem(`mc-lab`, `{lab}`);' if lab else ''} {f'localStorage.setItem(`sl-labbox-{lab}`, `{box}`);' if lab and box else ''} }}")
    page.goto(URL + "?shot=" + name)
    page.wait_for_timeout(wait)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx, page = open_page(b, 1360, 900)
        view(page, "labs", "comb", 9000, box="needs")
        page.screenshot(path=str(OUT / "lab.png"))
        page.evaluate("() => SL.openQuestion('Q-001')")
        page.wait_for_timeout(800)
        page.evaluate("() => { const s = [...document.querySelectorAll('#qpage h2')].find(h => /Where it stands/.test(h.textContent)); if (s) s.scrollIntoView({block: 'start'}); }")
        page.wait_for_timeout(500)
        page.screenshot(path=str(OUT / "question.png"))
        view(page, "compute", None, 9000)
        page.evaluate("() => document.querySelector('#c-score')?.scrollIntoView({block: 'start'})")
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / "scorecard.png"))
        page.evaluate("() => document.querySelector('#c-plans')?.scrollIntoView({block: 'start'})")
        page.wait_for_timeout(1800)
        page.screenshot(path=str(OUT / "compute.png"))
        view(page, "sessions", None, 5000)
        sid = page.evaluate("() => [...S.sessions.values()].find(s => /n ≤ 44 with symmetry/.test(s.title))?.id")
        if sid:
            page.evaluate(f"() => SL.openSession('{sid}')")
            page.wait_for_timeout(2500)
        page.screenshot(path=str(OUT / "session.png"))
        ctx.close()
        ctx, page = open_page(b, 390, 844, mobile=True)
        view(page, "labs", "comb", 9000, box="needs")
        page.screenshot(path=str(OUT / "phone-lab.png"))
        # Findings open, the first direction's findings unfolded
        page.click("#box-dirs")
        page.wait_for_timeout(400)
        page.evaluate("() => { const d = document.querySelector('#lab-panel details.dir-find'); if (d) d.open = true; "
                      "document.querySelector('#v-labs').scrollTop = document.querySelector('#lab-over').offsetTop - 12; }")
        page.wait_for_timeout(500)
        page.screenshot(path=str(OUT / "phone-findings.png"))
        page.evaluate("() => { const d = document.querySelector('#lab-panel details.dir-find'); if (d) d.open = false; }")
        view(page, "advisor", None, 5000)  # the ask box on top, the Right-now digest under it
        page.screenshot(path=str(OUT / "phone-advisor.png"))
        ctx.close()
        b.close()
    print("screenshots in", OUT)


if __name__ == "__main__":
    main()
