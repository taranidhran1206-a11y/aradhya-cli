"""Make her logo as text (ara_code/logo.py) and the dark-tile picture (ara_code/assets/logo_tile.png).

    python3 tools/make_cli_logo.py            # needs numpy and Pillow; only run when the logo changes

How the text logo is made, so she reads clearly in terminals that can't show pictures:
- The thin rounded frame becomes box-drawing lines (╭─╮│╰╯), gold on the left to blue on the right like the logo.
  Every terminal draws those crisply.
- Inside, her outline comes from the logo's transparency, cut into a small grid per character cell: 2×2 for
  "blocks" (the quadrants ▖▗▘▝▚▞▙▛▜▟ ▌▐ ▀▄ █, in every font), 2×3 for "sextants" (🬀…🬻, Unicode 13, sharper, only
  newer terminals), 1×2 for "halves" (▀ ▄ █, for old console fonts). Each cell gets the character whose shape matches
  that bit of her outline, so the edges of her face, hair, arm and flame stay sharp instead of smearing.
- Colours come from the logo's own palette (seven colours, picked from it with k-means): each cell takes the palette
  colour closest to that part of the picture, so there's no muddy in-between shading. A cell she fully covers can
  be two colours (▀ with a background), so the gold-to-blue of her hair keeps its detail.
- Thin strands are thickened slightly so they don't vanish; where the picture is see-through, the terminal's own
  background shows, as with the picture.
- Each colour also has its closest xterm-256 colour (by how it looks, CIELAB), for terminals without 24-bit colour.
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "ara_code" / "assets" / "logo.png"
OUT = ROOT / "ara_code" / "logo.py"
TILE_OUT = ROOT / "ara_code" / "assets" / "logo_tile.png"

SIZES = (12, 16, 20, 24, 28, 32, 36, 40)    # columns; rows are half that
CW, CH = 24, 48                              # one cell, supersampled (divisible by 2, 3 and 8)
DARK = np.array([24, 24, 27], float)         # what see-through parts look like on a dark terminal
TILE = (24, 24, 27)                          # the tile behind her on light terminals
GOLD, WHITE, BLUE = np.array([196, 160, 96]), np.array([226, 224, 214]), np.array([74, 150, 214])
# The logo's own colours (k-means over its opaque pixels): deep gold, gold, light gold, cream, ice, sky, blue
PALETTE = [(194, 143, 59), (216, 177, 96), (242, 213, 118), (238, 226, 182), (216, 238, 239), (84, 209, 247),
           (23, 141, 239)]
SUB = {"blocks": (2, 2), "sextants": (2, 3), "halves": (1, 2)}   # outline grid per cell (across, down)
P = 24                                       # supersampling: pixels per cell width (a cell is P × 2P)
FILL, THRESHOLD, THICKEN = 0.98, 0.45, 1


# ─────────────────────────── characters ───────────────────────────

def masks(kind):
    """{character: which part of the cell it covers}."""
    out = {}

    def blank():
        return np.zeros((CH, CW), bool)

    quads = {"▘": (0,), "▝": (1,), "▖": (2,), "▗": (3,), "▀": (0, 1), "▄": (2, 3), "▌": (0, 2), "▐": (1, 3),
             "▚": (0, 3), "▞": (1, 2), "▛": (0, 1, 2), "▜": (0, 1, 3), "▙": (0, 2, 3), "▟": (1, 2, 3), "█": (0, 1, 2, 3)}
    if kind == "halves":
        quads = {g: v for g, v in quads.items() if g in "▀▄█"}
    for g, parts in quads.items():
        a = blank()
        for p in parts:
            x, y = p % 2, p // 2
            a[y * CH // 2:(y + 1) * CH // 2, x * CW // 2:(x + 1) * CW // 2] = True
        out[g] = a
    if kind == "halves":
        return out
    for g, n in zip("▁▂▃▅▆▇", (1, 2, 3, 5, 6, 7)):
        a = blank()
        a[CH - n * CH // 8:, :] = True
        out[g] = a
    for g, n in zip("▏▎▍▋▊▉", (1, 2, 3, 5, 6, 7)):
        a = blank()
        a[:, :n * CW // 8] = True
        out[g] = a
    a = blank(); a[:CH // 8, :] = True; out["▔"] = a
    a = blank(); a[:, CW - CW // 8:] = True; out["▕"] = a
    if kind == "sextants":
        for n in range(1, 63):
            if n in (21, 42):  # those two are ▌ and ▐, already above
                continue
            ch = chr(0x1FB00 + n - 1 - (n > 21) - (n > 42))
            a = blank()
            for i in range(6):
                if n >> i & 1:
                    x, y = i % 2, i // 2
                    a[y * CH // 3:(y + 1) * CH // 3, x * CW // 2:(x + 1) * CW // 2] = True
            out[ch] = a
    return out


# ─────────────────────────── the picture ───────────────────────────

def figure():
    """Her figure without the thin frame (the frame is redrawn with box-drawing lines)."""
    src = Image.open(SRC).convert("RGBA")
    w, h = src.size
    keep = Image.new("L", (w, h))
    ins = int(w * 0.035)
    ImageDraw.Draw(keep).rounded_rectangle((ins, ins, w - ins - 1, h - ins - 1), int(w * 0.10), fill=255)
    a = np.asarray(src).copy()
    a[np.asarray(keep) == 0] = 0
    fig = Image.fromarray(a, "RGBA")
    return fig.crop(fig.getbbox())


def patterns(kind):
    """{bits of the cell's outline grid, row by row: the character with exactly that shape}."""
    sx, sy = SUB[kind]
    out = {}
    for g, mk in masks(kind).items():
        bits = []
        for y in range(sy):
            for x in range(sx):
                part = mk[y * CH // sy:(y + 1) * CH // sy, x * CW // sx:(x + 1) * CW // sx]
                bits.append(part.mean())
        if all(b in (0.0, 1.0) for b in bits):  # only exact shapes (the eighths ▁▏… don't fit the grid)
            out.setdefault(tuple(int(b) for b in bits), g)
    return out


def inner(cols, rows):
    """The figure scaled into the space inside the frame, as (rgb, alpha), P pixels per cell width."""
    fig = figure()
    W, H = cols * P, rows * 2 * P
    k = min(W / fig.width, H / fig.height) * FILL
    fig = fig.resize((max(1, round(fig.width * k)), max(1, round(fig.height * k))), Image.LANCZOS)
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    canvas.paste(fig, ((W - fig.width) // 2, (H - fig.height) // 2), fig)
    a = np.asarray(canvas).astype(float)
    alpha = canvas.getchannel("A")
    if THICKEN:
        alpha = alpha.filter(ImageFilter.MaxFilter(THICKEN * 2 + 1))
    return a[..., :3], np.asarray(alpha).astype(float) / 255


_PAL_LAB = None


def nearest(rgb):
    """The palette colour that looks closest (CIELAB)."""
    global _PAL_LAB
    if _PAL_LAB is None:
        _PAL_LAB = np.array([_lab(c) for c in PALETTE])
    return PALETTE[int(((_PAL_LAB - _lab(rgb)) ** 2).sum(1).argmin())]


def fit(rgb, al, cols, rows, kind):
    """Character + colours for every cell: [(char, fg, bg or None)]."""
    sx, sy = SUB[kind]
    shapes = patterns(kind)
    cw, ch = P, 2 * P
    out = []
    for r in range(rows):
        row = []
        for c in range(cols):
            A = al[r * ch:(r + 1) * ch, c * cw:(c + 1) * cw]
            C = rgb[r * ch:(r + 1) * ch, c * cw:(c + 1) * cw]
            bits = tuple(int(A[y * ch // sy:(y + 1) * ch // sy, x * cw // sx:(x + 1) * cw // sx].mean() >= THRESHOLD)
                         for y in range(sy) for x in range(sx))
            if not any(bits):
                row.append((" ", None, None))
                continue

            def colour(sl):
                w = A[sl][..., None]
                return nearest((C[sl] * w).sum((0, 1)) / max(w.sum(), 1e-6))

            if all(bits):  # fully covered: two colours, top and bottom half
                top, bottom = colour(np.s_[:ch // 2]), colour(np.s_[ch // 2:])
                row.append(("█", top, None) if top == bottom else ("▀", top, bottom))
                continue
            g = shapes.get(bits)
            if g is None:  # a shape this character set can't make: the nearest one it can
                g = min(shapes.items(), key=lambda kv: sum(a != b for a, b in zip(kv[0], bits)) or 99)[1]
            row.append((g, colour(np.s_[:, :]), None))
        out.append(row)
    return out


def frame_colour(f):
    c = GOLD + (WHITE - GOLD) * (f / .5) if f < .5 else WHITE + (BLUE - WHITE) * ((f - .5) / .5)
    return tuple(int(v) for v in c)


def logo(cols, kind):
    rows = cols // 2
    rgb, al = inner(cols, rows)
    middle = fit(rgb, al, cols - 2, rows - 2, kind)
    out = []
    for r in range(rows):
        row = []
        for c in range(cols):
            col = frame_colour(c / (cols - 1))
            if r in (0, rows - 1):
                ends = "╭╮" if r == 0 else "╰╯"
                row.append((ends[0] if c == 0 else ends[1] if c == cols - 1 else "─", col, None))
            elif c in (0, cols - 1):
                row.append(("│", col, None))
            else:
                row.append(middle[r - 1][c - 1])
        out.append(row)
    return out


# ─────────────────────────── 256 colours ───────────────────────────

_LV = [0, 95, 135, 175, 215, 255]
XTERM = [(_LV[r], _LV[g], _LV[b]) for r in range(6) for g in range(6) for b in range(6)] + \
        [(8 + 10 * i,) * 3 for i in range(24)]   # colours 16-255


def _lab(rgb):
    c = np.asarray(rgb, float) / 255
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    m = np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]])
    xyz = c @ m.T / np.array([0.95047, 1, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


_XLAB = _lab(np.array(XTERM))


def xterm256(rgb):
    return 16 + int(((_XLAB - _lab(np.array(rgb))) ** 2).sum(1).argmin())


# ─────────────────────────── output ───────────────────────────

def encode(rows):
    """One string per row, 17 characters a cell: char, text colour, background, and their 256-colour numbers."""
    out = []
    for row in rows:
        s = ""
        for g, fg, bg in row:
            hx = lambda c: "------" if c is None else "%02x%02x%02x" % c
            ix = lambda c: "--" if c is None else "%02x" % xterm256(c)
            s += g + hx(fg) + hx(bg) + ix(fg) + ix(bg)
        out.append(s)
    return out


def tile_png():
    """The logo on her dark tile, for terminals with a light background."""
    src = Image.open(SRC).convert("RGBA")
    w, h = src.size
    tile = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ins = int(w * 0.02)
    ImageDraw.Draw(tile).rounded_rectangle((ins, ins, w - ins - 1, h - ins - 1), int(w * 0.11), fill=TILE + (255,))
    tile.alpha_composite(src)
    tile.save(TILE_OUT, optimize=True)


def main():
    parts = ['"""Her logo as text, for terminals that can\'t show pictures. Made by tools/make_cli_logo.py from',
             'assets/logo.png (see there for how). Each row is 17 characters a cell: the character, its colour, the',
             'background ("------" = the terminal\'s own), then the closest xterm-256 numbers of both ("--" = none)."""',
             "", "LOGO = {"]
    for kind in ("blocks", "sextants", "halves"):
        parts.append(f"    {kind!r}: {{")
        for size in SIZES:
            parts.append(f"        {size}: [")
            for line in encode(logo(size, kind)):
                parts.append(f"            {line!r},")
            parts.append("        ],")
        parts.append("    },")
    parts.append("}")
    OUT.write_text("\n".join(parts) + "\n", "utf-8")
    tile_png()
    print(f"wrote {OUT} and {TILE_OUT}")


if __name__ == "__main__":
    sys.exit(main())
