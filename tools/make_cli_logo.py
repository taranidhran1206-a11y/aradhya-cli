"""Make her logo as text (ara_code/logo.py) and the dark-tile picture (ara_code/assets/logo_tile.png).

    python3 tools/make_cli_logo.py            # needs numpy and Pillow; only run when the logo changes

How the text logo is made, so it looks like the picture in terminals that can't show pictures:
- The thin rounded frame becomes box-drawing lines (╭─╮│╰╯), gold on the left to blue on the right like the logo.
  Every terminal draws those crisply.
- Inside, each character cell gets the block character and two colours (text and background) that look most like
  that part of the picture. "blocks" uses ▀▄▌▐, the quadrants ▖▗▘▝▚▞▙▛▜▟ and the eighths ▁▂▃▅▆▇ ▏▎▍▋▊▉, which
  every font has. "sextants" adds the 2×3 characters 🬀…🬻 (Unicode 13), sharper but only in newer terminals.
  "halves" uses only ▀ ▄ █, for old console fonts (Consolas, Lucida Console) that lack the rest.
- Real colours, averaged the way a downscaled picture would be; thin strokes (hair, flame) are thickened a little so
  they don't fade away. Where the picture is see-through, the terminal's own background shows, as with the picture.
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

SIZES = (12, 16, 20, 24, 28, 32)            # columns; rows are half that
CW, CH = 24, 48                              # one cell, supersampled (divisible by 2, 3 and 8)
DARK = np.array([24, 24, 27], float)         # what see-through parts look like on a dark terminal
TILE = (24, 24, 27)                          # the tile behind her on light terminals
GOLD, WHITE, BLUE = np.array([196, 160, 96]), np.array([226, 224, 214]), np.array([74, 150, 214])
FILL, SHARPEN, THICKEN = 0.95, 1.0, 0.7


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


def inner(cols, rows):
    """The figure scaled into the space inside the frame, as (rgb, alpha) at supersampled resolution."""
    fig = figure()
    W, H = (cols - 2) * CW, (rows - 2) * CH
    k = min(W / fig.width, H / fig.height) * FILL
    fig = fig.resize((max(1, int(fig.width * k)), max(1, int(fig.height * k))), Image.LANCZOS)
    rgb = fig.convert("RGB").filter(ImageFilter.UnsharpMask(radius=2 * k, percent=int(80 * SHARPEN), threshold=2))
    fig = Image.merge("RGBA", (*rgb.split(), fig.getchannel("A")))
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    canvas.paste(fig, ((W - fig.width) // 2, (H - fig.height) // 2), fig)
    a = np.asarray(canvas).astype(float)
    return a[..., :3], (a[..., 3] / 255) ** THICKEN


def fit(rgb, al, cols, rows, kind):
    """Best character + colours for every cell: [(char, fg, bg or None)]."""
    M = masks(kind)
    names = list(M)
    flat = [M[n].reshape(-1) for n in names]
    comp = rgb * al[..., None] + DARK * (1 - al[..., None])
    out = []
    for r in range(rows):
        row = []
        for c in range(cols):
            C = comp[r * CH:(r + 1) * CH, c * CW:(c + 1) * CW].reshape(-1, 3)
            A = al[r * CH:(r + 1) * CH, c * CW:(c + 1) * CW].reshape(-1)
            if A.max() < 0.08:
                row.append((" ", None, None))
                continue
            best = None
            for g, mk in zip(names, flat):
                if A[mk].mean() < 0.3:
                    continue  # never draw a character mostly over nothing
                fg = C[mk].mean(0)
                err = ((C[mk] - fg) ** 2).sum()
                bg = None
                if (~mk).any():
                    see_through = A[~mk].mean() < 0.5
                    bg = None if see_through else C[~mk].mean(0)
                    err += ((C[~mk] - (DARK if see_through else bg)) ** 2).sum()
                if best is None or err < best[0]:
                    best = (err, g, fg, bg)
            if best is None:
                row.append((" ", None, None))
                continue
            _, g, fg, bg = best
            rnd = lambda v: tuple(int(round(x)) for x in v)
            row.append((g, rnd(fg), None if bg is None else rnd(bg)))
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
