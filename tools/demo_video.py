"""A walkthrough video of Spider Lab for the README, recorded from the synthetic demo only (tools/synthetic_lab.py).

    python tools/demo.py --synthetic --rebuild      (in one shell)
    python tools/demo_video.py [--desktop] [--no-convert] [out_dir]

Needs `pip install playwright` and `playwright install chromium`, and ffmpeg on PATH (or the imageio-ffmpeg package) for
the conversion. Writes spiderlab-demo.mp4 (H.264, yuv420p, faststart) and a small looping spiderlab-demo.gif to out_dir
(default docs/demo/); with --no-convert, or without ffmpeg, it keeps Playwright's spiderlab-demo.webm instead.
Phone-sized (430x932) unless --desktop (1280x800, written as spiderlab-demo-desktop.mp4, no GIF). Rebuild the synthetic
demo first for a clean run: each run leaves an Advisor conversation behind.

The tour: a lab with its four boxes closed, each box opened in turn (a direction's findings unfolded), a question page,
Sessions and a session, the Advisor (a question typed into the chat; the demo's stand-in agent answers), Compute.
Taps show as a fading dot so a viewer can follow them.
"""
import shutil
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
URL = "http://127.0.0.1:8772/"
HOME = Path.home() / ".spiderlab-synthetic"
TOKEN = (HOME / "token").read_text().strip()
CODE_FILE = HOME / "private" / "director-session"  # the synthetic director's login code
CODE = CODE_FILE.read_text().strip() if CODE_FILE.exists() else ""
LOGIN = """async ([code, token]) => { const post = (b) => fetch('/api/login', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)});
  let r = code ? await post({token: code, code}) : null; if (!r || r.status !== 200) await post({token}); }"""
TAPS = """addEventListener('pointerdown', (e) => {
  const d = document.createElement('div');
  Object.assign(d.style, { position: 'fixed', left: (e.clientX - 18) + 'px', top: (e.clientY - 18) + 'px', width: '36px', height: '36px', borderRadius: '50%',
    background: 'rgba(189, 180, 248, .45)', border: '2px solid rgba(189, 180, 248, .9)', pointerEvents: 'none', zIndex: 99999, transition: 'opacity .6s, transform .6s' });
  document.documentElement.appendChild(d);
  requestAnimationFrame(() => requestAnimationFrame(() => { d.style.opacity = '0'; d.style.transform = 'scale(1.6)'; }));
  setTimeout(() => d.remove(), 700);
}, true);"""

DESKTOP = "--desktop" in sys.argv
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
OUT = Path(ARGS[0]) if ARGS else ROOT / "docs" / "demo"
VIEW = {"width": 1280, "height": 800} if DESKTOP else {"width": 430, "height": 932}
SCALE = 1 if DESKTOP else 2


def pause(page, s):
    page.wait_for_timeout(int(s * 1000))


def scroll(page, view, dy, s=1.2):
    page.evaluate(f"() => document.querySelector('#v-{view}').scrollBy({{top: {dy}, behavior: 'smooth'}})")
    pause(page, s)


def top(page, view, s=0.9):
    page.evaluate(f"() => document.querySelector('#v-{view}').scrollTo({{top: 0, behavior: 'smooth'}})")
    pause(page, s)


def nav(page, place):
    page.click(f"nav.tabbar [data-nav={place}]" if not DESKTOP else f"nav.nav [data-nav={place}]")


def tour(page):
    page.wait_for_selector("#lab-over .stat", timeout=30000)
    pause(page, 2.2)
    # the four boxes, one at a time, each opening its section right under the row
    page.click("#box-dirs"); pause(page, 1.6)
    scroll(page, "labs", 330 if not DESKTOP else 200, 1.4)
    page.click("#lab-panel details.dir-find > summary"); pause(page, 2.0)
    scroll(page, "labs", 260, 1.6)
    top(page, "labs")
    page.click("#box-ops"); pause(page, 1.8)
    scroll(page, "labs", 380 if not DESKTOP else 220, 1.8)
    top(page, "labs")
    page.click("#box-blocked"); pause(page, 2.0)
    page.click("#box-needs"); pause(page, 1.6)
    scroll(page, "labs", 360 if not DESKTOP else 200, 1.8)
    top(page, "labs")
    page.click("#box-needs"); pause(page, 1.4)  # the open box closes
    # a question page
    page.click("#box-dirs"); pause(page, 1.0)
    page.click("#lab-panel .dir-t a"); pause(page, 2.0)
    page.evaluate("() => { const s = [...document.querySelectorAll('#qpage h2')].find(h => /Where it stands/.test(h.textContent)); if (s) s.scrollIntoView({block: 'start', behavior: 'smooth'}); }")
    pause(page, 2.4)
    top(page, "labs", 0.8)
    page.click("#qpage .qback"); pause(page, 1.4)
    # Sessions, and one session
    nav(page, "sessions"); pause(page, 2.0)
    row = page.locator(".srow", has_text="n ≤ 44 with symmetry").first
    if row.count():
        row.click(); pause(page, 2.6)
        if not DESKTOP:
            page.click(".pane-head .back"); pause(page, 1.2)
    # the Advisor: the chat on top; the stand-in agent answers
    nav(page, "advisor"); pause(page, 1.6)
    page.click("#adv-ask textarea")
    page.keyboard.type("What is stuck or spinning its wheels right now?", delay=35)
    pause(page, 0.6)
    page.click("#adv-ask button[type=submit]")
    page.wait_for_selector("#adv-conv .msg.assistant", timeout=20000)
    pause(page, 2.4)
    scroll(page, "advisor", 520 if not DESKTOP else 300, 1.8)
    top(page, "advisor", 0.8)
    # Compute
    nav(page, "compute"); pause(page, 2.2)
    scroll(page, "compute", 520 if not DESKTOP else 360, 1.8)
    scroll(page, "compute", 520 if not DESKTOP else 360, 1.6)
    top(page, "compute", 1.0)
    nav(page, "labs"); pause(page, 1.6)


def ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return None


def convert(webm, skip):
    exe = ffmpeg()
    if not exe:
        print("no ffmpeg on PATH and no imageio-ffmpeg: kept", webm)
        return
    mp4, gif = webm.with_suffix(".mp4"), webm.with_suffix(".gif")
    run = lambda *a: subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-y", *a], check=True)  # noqa: E731
    cut = ["-ss", f"{skip:.2f}"]
    run(*cut, "-i", str(webm), "-c:v", "libx264", "-preset", "slow", "-crf", "24", "-pix_fmt", "yuv420p",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-movflags", "+faststart", "-an", str(mp4))
    webm.unlink()
    if not DESKTOP:  # the README's loop: 6 fps, 300 px wide, 96 colours (about 4-5 MB for a minute)
        run("-i", str(mp4), "-vf", "fps=6,scale=300:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle",
            "-loop", "0", str(gif))
    for f in (mp4, gif):
        if f.exists():
            print(f"{f}  {f.stat().st_size / 1e6:.1f} MB")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "_rec"
    shutil.rmtree(tmp, ignore_errors=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        opts = dict(viewport=VIEW, device_scale_factor=SCALE, is_mobile=not DESKTOP, has_touch=not DESKTOP, color_scheme="dark")
        # log in and set the starting state off camera: the Combinatorics lab, every box closed
        ctx = b.new_context(**opts)
        page = ctx.new_page()
        page.goto(URL)
        page.evaluate(LOGIN, [CODE, TOKEN])
        page.evaluate("() => { localStorage.clear(); localStorage.setItem('mc-recap', ''); localStorage.setItem('mc-lastlook', String(Date.now() / 1000));"
                      " localStorage.setItem('sl-view', 'labs'); localStorage.setItem('mc-lab', 'comb'); localStorage.setItem('mc-panes', '[]');"
                      " localStorage.setItem('sl-labbox-comb', 'none'); }")
        state = ctx.storage_state()
        ctx.close()
        # the recording is in CSS pixels (a larger size only pads the frame), so it matches the viewport
        ctx = b.new_context(**opts, storage_state=state, bypass_csp=True, record_video_dir=str(tmp), record_video_size=VIEW)
        ctx.add_init_script(TAPS)
        page = ctx.new_page()
        t0 = time.monotonic()
        page.goto(URL)
        page.wait_for_selector("#lab-over .stat", timeout=30000)
        skip = max(0.0, time.monotonic() - t0 - 0.2)  # the blank page before the lab draws is cut
        tour(page)
        video = page.video.path()
        ctx.close()
        b.close()
    webm = OUT / ("spiderlab-demo-desktop.webm" if DESKTOP else "spiderlab-demo.webm")
    shutil.move(video, webm)
    shutil.rmtree(tmp, ignore_errors=True)
    print("recorded", webm)
    if "--no-convert" not in sys.argv:
        convert(webm, skip)


if __name__ == "__main__":
    main()
