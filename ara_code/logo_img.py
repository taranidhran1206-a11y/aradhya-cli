"""Draw the real logo image in terminals that can show pictures; everything else gets her logo as text (logo.py).

Protocols:  kitty (Kitty, Ghostty, and any terminal that answers kitty's picture question) · iterm (iTerm2, WezTerm,
found by name even over SSH) · sixel (any terminal that says it supports it: Windows Terminal 1.22+, VS Code with
images on, foot, mlterm, xterm -ti vt340, Konsole, mintty…).
Text: "sextants" in terminals known to draw 🬀…🬻 (kitty, Ghostty, foot, WezTerm), "halves" for old console fonts,
"blocks" everywhere else.
Override with ARA_LOGO=kitty|iterm|sixel|blocks|sextants|halves|off; setup also asks once whether the picture showed up.
On a light background she sits on her dark tile, like the logo (ARA_BACKGROUND=light|dark overrides).
"""
import base64
import io
import os
import sys
from pathlib import Path

LOGO_PNG = Path(__file__).parent / "assets" / "logo.png"
TILE_PNG = Path(__file__).parent / "assets" / "logo_tile.png"
TEXT_KINDS = ("blocks", "sextants", "halves")
SEXTANT_TERMS = ("kitty", "ghostty", "foot", "wezterm")


def preference():
    """ARA_LOGO, else 'blocks' if setup asked "can you see me?" and the answer was no. Answers saved before 0.5.5
    (under "logo") are asked again once: until then Windows Terminal opened as administrator wasn't recognised."""
    forced = os.environ.get("ARA_LOGO", "").strip().lower()
    if forced == "auto":
        return ""
    if forced:
        return forced
    try:
        from .engines import load_config
        return "blocks" if str(load_config().get("picture") or "").lower() == "no" else ""
    except Exception:
        return ""


def detect():
    """How to draw her logo here: kitty, iterm or sixel pictures, or block art. It asks the terminal itself (one
    round trip) whether it can draw sixel pictures and how big a character is, so it behaves the same on Windows
    Terminal, Termux, VS Code, foot, mlterm, xterm, Konsole…"""
    from . import termcaps
    pref = preference()
    if pref in ("kitty", "iterm", "sixel", "blocks", "off", "probe") or pref in TEXT_KINDS:
        return "blocks" if pref in TEXT_KINDS else pref
    if pref == "text":
        return "blocks"
    if not (sys.stdout.isatty() and sys.stdin.isatty()) or termcaps.plain_symbols():
        return "blocks"
    env = os.environ
    if not termcaps.in_multiplexer():  # tmux/screen hide the outer terminal's picture support
        prog = env.get("TERM_PROGRAM", "")
        if env.get("KITTY_WINDOW_ID") or env.get("TERM", "") in ("xterm-kitty", "xterm-ghostty") or prog == "ghostty":
            return "kitty"
        if prog in ("iTerm.app", "WezTerm") or env.get("LC_TERMINAL") == "iTerm2":
            return "iterm"
    caps = termcaps.probe()
    if caps.get("kitty"):  # it answered kitty's picture question (works over SSH, where env vars don't arrive)
        return "kitty"
    name = caps.get("name", "").lower()
    if name.startswith(("iterm2", "wezterm")):
        return "iterm"
    if caps["sixel"] and cell_pixels():
        return "sixel"
    if not caps.get("answered") and (env.get("WT_SESSION") or termcaps.hosted_console()) and not termcaps.in_multiplexer():
        # Windows Terminal always answers; no answer means reading it failed here, not that it can't draw her.
        # Every Windows Terminal since 1.22 draws sixel pictures, and setup asks "can you see me?" anyway.
        return "sixel"
    return "blocks"


def text_kind():
    """Which characters to draw her with when there's no picture: sextants, blocks or halves."""
    from . import termcaps
    pref = os.environ.get("ARA_LOGO", "").strip().lower()  # setup's saved "blocks" only means "no picture"
    if pref in TEXT_KINDS:
        return pref
    if termcaps.plain_symbols():
        return "halves"  # old console fonts only have ▀ ▄ █
    env = os.environ
    term = (env.get("TERM", "") + " " + env.get("TERM_PROGRAM", "")).lower()
    if env.get("KITTY_WINDOW_ID") or any(t in term for t in SEXTANT_TERMS):
        return "sextants"
    if sys.stdout.isatty() and sys.stdin.isatty():
        name = termcaps.probe().get("name", "").lower()
        if any(name.startswith(t) for t in SEXTANT_TERMS):
            return "sextants"
    return "blocks"


def logo_file():
    """Her picture; on a light background, the one with her dark tile behind her."""
    from . import termcaps
    try:
        light = termcaps.light_background()
    except Exception:
        light = False
    return TILE_PNG if light and TILE_PNG.exists() else LOGO_PNG


def cell_pixels():
    """Size of one character cell in pixels, so a sixel picture fills exactly the space kept for it.
    ARA_CELL_PX=WxH overrides; otherwise the terminal's own answer; Windows Terminal falls back to its default font."""
    v = os.environ.get("ARA_CELL_PX", "").lower()
    if "x" in v:
        try:
            w, h = v.split("x")
            return int(w), int(h)
        except ValueError:
            pass
    from . import termcaps
    cell = termcaps.probe()["cell"]
    if cell:
        return cell
    if os.environ.get("WT_SESSION") or termcaps.hosted_console():
        return windows_cell()
    return None


def windows_cell():
    """Windows Terminal's default character size (Cascadia Mono 12pt is about 10×21 pixels), scaled by the display
    scaling (125% → 12×26), for when it doesn't say."""
    scale = 1.0
    try:
        import ctypes
        scale = ctypes.windll.user32.GetDpiForSystem() / 96.0
    except Exception:
        pass
    scale = min(3.0, max(1.0, scale))
    return int(10 * scale), int(21 * scale)


def _png_bytes():
    return logo_file().read_bytes()


def kitty(cols, rows):
    data = base64.b64encode(_png_bytes()).decode()
    out, first = [], True
    for i in range(0, len(data), 4096):
        chunk, more = data[i:i + 4096], int(i + 4096 < len(data))
        ctrl = f"a=T,f=100,c={cols},r={rows},C=1,q=2,m={more}" if first else f"m={more}"
        out.append(f"\x1b_G{ctrl};{chunk}\x1b\\")
        first = False
    return "".join(out)


def iterm(cols, rows):
    data = base64.b64encode(_png_bytes()).decode()
    return (f"\x1b]1337;File=inline=1;width={cols};height={rows};preserveAspectRatio=1;"
            f"size={len(_png_bytes())}:{data}\a")


def sixel(cols, rows):
    from PIL import Image
    cw, ch = cell_pixels() or (10, 21)
    im = Image.open(logo_file()).convert("RGBA")
    side = int(min(cols * cw, rows * ch) * 0.94)  # a little slack if the cell-size guess is off
    side -= side % 6
    im = im.resize((side, side), Image.LANCZOS)
    return encode_sixel(im)


def encode_sixel(im):
    """RGBA PIL image → sixel string. Transparent pixels stay transparent (P2=1)."""
    from PIL import Image
    w, h = im.size
    alpha = im.getchannel("A").load()
    rgb = Image.new("RGB", im.size, (0, 0, 0))
    rgb.paste(im, mask=im.getchannel("A"))
    pal = rgb.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
    px = pal.load()
    palette = pal.getpalette()[:255 * 3]
    out = io.StringIO()
    out.write(f"\x1bP0;1;0q\"1;1;{w};{h}")
    used = sorted({px[x, y] for y in range(h) for x in range(w) if alpha[x, y] >= 128})
    for c in used:
        r, g, b = palette[c * 3:c * 3 + 3]
        out.write(f"#{c};2;{r * 100 // 255};{g * 100 // 255};{b * 100 // 255}")
    for band in range(0, h, 6):
        colors = {}
        for x in range(w):
            for dy in range(6):
                y = band + dy
                if y < h and alpha[x, y] >= 128:
                    colors.setdefault(px[x, y], [0] * w)[x] |= 1 << dy
        first = True
        for c, bits in colors.items():
            if not first:
                out.write("$")  # back to the start of this band
            first = False
            out.write(f"#{c}")
            run_ch, run_n = None, 0
            for v in bits:
                ch = chr(63 + v)
                if ch == run_ch:
                    run_n += 1
                    continue
                if run_ch is not None:
                    out.write(f"!{run_n}{run_ch}" if run_n > 3 else run_ch * run_n)
                run_ch, run_n = ch, 1
            if run_ch is not None and run_ch != "?":
                out.write(f"!{run_n}{run_ch}" if run_n > 3 else run_ch * run_n)
        out.write("-")
    out.write("\x1b\\")
    return out.getvalue()


def render(kind, cols, rows):
    """Escape sequence that draws the logo in a cols×rows cell box at the cursor, or '' if not possible."""
    try:
        if kind == "kitty":
            return kitty(cols, rows)
        if kind == "iterm":
            return iterm(cols, rows)
        if kind == "sixel":
            return sixel(cols, rows)
        if kind == "probe":  # test pattern for checking placement (ARA_LOGO=probe)
            line = "\x1b[45m" + "#" * cols + "\x1b[0m"
            return (f"\x1b[{cols}D\x1b[1B").join([line] * rows)
    except Exception:
        return ""
    return ""
