"""Spider Lab's app icon: a minimal geometric spider, muted violet on graphite (the redesign's palette).
Drawn at 2048 px and downsampled, so the strokes stay smooth at 180/192/512 px. Kept inside the central ~78% so a
maskable crop (Android's circle, iOS's rounded square) never cuts a leg."""
import sys
from pathlib import Path
from PIL import Image, ImageDraw

S = 2048
BG = (17, 19, 24)          # graphite
INK = (164, 152, 246)      # muted violet
U = S / 1000               # drawing in a 1000-unit square


K = 1.12  # scale around the centre: the spider fills more of the icon, still inside the maskable safe zone


def p(x, y):
    return ((500 + (x - 500) * K) * U, (500 + (y - 500) * K) * U)


def stroke(d, pts, w):
    pts = [p(*q) for q in pts]
    d.line(pts, fill=INK, width=int(w * U * K), joint="curve")
    r = w * U * K / 2
    for x, y in (pts[0], pts[-1]):  # round caps
        d.ellipse((x - r, y - r, x + r, y + r), fill=INK)


def draw(size: int) -> Image.Image:
    im = Image.new("RGB", (S, S), BG)
    d = ImageDraw.Draw(im)
    cx = 500
    w = 26
    # legs: attach on the front body, rise to a knee, then reach out and down (front pair forward, back pair back)
    legs = [  # (attach, knee, tip) for the right side; mirrored for the left
        ((528, 438), (640, 300), (742, 252)),
        ((534, 456), (690, 384), (790, 404)),
        ((534, 474), (686, 504), (774, 600)),
        ((526, 490), (640, 590), (700, 734)),
    ]
    for a, k, t in legs:
        stroke(d, [a, k, t], w)
        stroke(d, [(2 * cx - a[0], a[1]), (2 * cx - k[0], k[1]), (2 * cx - t[0], t[1])], w)
    # body: a small head over a larger abdomen, with a sliver of graphite between them
    d.ellipse((*p(cx - 60, 398), *p(cx + 60, 514)), fill=INK)
    d.ellipse((*p(cx - 90, 538), *p(cx + 90, 764)), fill=INK)  # a clean gap between head and abdomen
    # a quiet hourglass mark on the abdomen, in graphite, so it reads as a spider and not a beetle
    d.polygon([p(cx - 22, 604), p(cx + 22, 604), p(cx, 644)], fill=BG)
    d.polygon([p(cx - 22, 686), p(cx + 22, 686), p(cx, 646)], fill=BG)
    return im.resize((size, size), Image.LANCZOS)


out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
out.mkdir(parents=True, exist_ok=True)
for name, size in (("apple-touch-icon.png", 180), ("icon-192.png", 192), ("icon-512.png", 512)):
    draw(size).save(out / name, optimize=True)
draw(512).save(out / "preview-512.png")
print("written to", out)
