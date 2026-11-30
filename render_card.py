# -*- coding: utf-8 -*-
r"""
Render a branded Акылдуу Акча card (1080x1080 JPEG) with Pillow.

Runs on a STABLE Python that has a Pillow wheel (e.g. 3.14), NOT the ambient 3.15 beta.
The poster calls it as:  py -3.14 render_card.py <input.json> <output.jpg>
input.json: {"text": "...", "author": "...", "kind": "quote|story|lesson|news"}
"""
import json
import sys
from PIL import Image, ImageDraw, ImageFont

W = H = 1080
BG_TOP = (10, 26, 54)        # #0A1A36 deep navy
BG_BOT = (26, 78, 140)       # #1A4E8C rich blue
GOLD = (242, 193, 78)        # #F2C14E
LIGHT = (234, 236, 239)      # #EAECEF
MUTED = (139, 147, 164)      # #8B93A4

import os

WIN_FONTS = r"C:\Windows\Fonts"
# Cross-platform fallback: DejaVu Sans covers full Cyrillic incl. ү ө ң (present on
# GitHub Actions / Linux via the fonts-dejavu-core package the workflow installs).
NIX_FONT_DIRS = [
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/dejavu",
    "/usr/share/fonts/TTF",
    "/Library/Fonts",
]


def _nix_fallback(name):
    n = name.lower()
    bold = any(k in n for k in ("b.ttf", "bd.", "sb.", "bold", "semib", "georgiab"))
    return "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"


def font(name, size):
    # 1) exact Windows face first — keeps the nicer Segoe look on the owner's PC
    cands = [os.path.join(WIN_FONTS, c)
             for c in (name, "segoeuib.ttf", "arialbd.ttf", "arial.ttf")]
    # 2) cross-platform DejaVu fallback — used in the cloud (Linux) and on macOS
    fb = _nix_fallback(name)
    cands += [os.path.join(d, fb) for d in NIX_FONT_DIRS]
    for p in cands:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def gradient(w, h, top, bot):
    base = Image.new("RGB", (w, h), top)
    draw = ImageDraw.Draw(base)
    for y in range(h):
        t = y / (h - 1)
        c = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3))
        draw.line([(0, y), (w, y)], fill=c)
    return base


def wrap(draw, text, fnt, max_w):
    lines, cur = [], ""
    for word in text.split():
        trial = (cur + " " + word).strip()
        if draw.textlength(trial, font=fnt) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def fit(draw, text, max_w, max_h, bold, start=72, min_size=34):
    """Shrink font until wrapped text fits the box; return (font, lines, line_h)."""
    size = start
    while size >= min_size:
        fnt = font(bold, size)
        lines = wrap(draw, text, fnt, max_w)
        line_h = int(size * 1.28)
        if len(lines) * line_h <= max_h:
            return fnt, lines, line_h
        size -= 3
    fnt = font(bold, min_size)
    return fnt, wrap(draw, text, fnt, max_w), int(min_size * 1.28)


def center(draw, cx, y, text, fnt, fill):
    w = draw.textlength(text, font=fnt)
    draw.text((cx - w / 2, y), text, font=fnt, fill=fill)


def spaced(s):
    return " ".join(list(s))


def main():
    data = json.load(open(sys.argv[1], encoding="utf-8"))
    out = sys.argv[2]
    text = (data.get("text") or "").strip()
    author = (data.get("author") or "").strip()
    kind = data.get("kind", "quote")

    img = gradient(W, H, BG_TOP, BG_BOT)
    d = ImageDraw.Draw(img)
    cx = W // 2
    margin = 110

    # top + bottom gold bars
    d.rectangle([0, 0, W, 10], fill=GOLD)
    d.rectangle([0, H - 10, W, H], fill=GOLD)

    # brand header
    center(d, cx, 70, spaced("АКЫЛДУУ АКЧА"), font("segoeuib.ttf", 40), GOLD)
    d.line([(cx - 70, 140), (cx + 70, 140)], fill=GOLD, width=3)

    # big decorative opening quote mark for quotes
    body_top = 230
    if kind == "quote":
        d.text((margin - 20, 150), "\u201c", font=font("georgiab.ttf", 190), fill=(45, 86, 150))
        body_top = 300

    # main text — auto-fit in the central box
    box_w = W - 2 * margin
    box_h = (H - 260) - body_top
    fnt, lines, lh = fit(d, text, box_w, box_h, "seguisb.ttf", start=74, min_size=34)
    block_h = len(lines) * lh
    y = body_top + max(0, (box_h - block_h) // 2) - 20
    for ln in lines:
        center(d, cx, y, ln, fnt, LIGHT)
        y += lh

    # author
    if author:
        center(d, cx, y + 24, "— " + author, font("segoeuib.ttf", 40), GOLD)

    # footer tagline
    center(d, cx, H - 78, spaced("каржы • акыл • байлык").upper(), font("segoeui.ttf", 22), MUTED)

    img.save(out, "JPEG", quality=90)
    print("saved", out)


if __name__ == "__main__":
    main()
