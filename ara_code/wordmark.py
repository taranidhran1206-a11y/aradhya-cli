"""Her name as a logo made of text, for terminals that can't show her picture (Termux, the Windows console, most
SSH sessions). Letters are drawn for the character grid itself, so they stay sharp at any size; a picture squeezed
into 2×2 blocks per character can't (that is what looked blocky).

Three sizes, the biggest that fits: 57 columns (wide terminals), 41 (phones) and 27 (very narrow). Coloured like
her hair: gold on the left, through cream, to blue on the right. The shading lines of the big size are
the same colours, darker, so the letters stand off the background.
"""

# 57 × 6. Letters are filled blocks; ╗║═╝╚╔ are their shading.
BIG = {
    "A": [" █████╗ ", "██╔══██╗", "███████║", "██╔══██║", "██║  ██║", "╚═╝  ╚═╝"],
    "R": ["██████╗ ", "██╔══██╗", "██████╔╝", "██╔══██╗", "██║  ██║", "╚═╝  ╚═╝"],
    "D": ["██████╗ ", "██╔══██╗", "██║  ██║", "██║  ██║", "██████╔╝", "╚═════╝ "],
    "H": ["██╗  ██╗", "██║  ██║", "███████║", "██╔══██║", "██║  ██║", "╚═╝  ╚═╝"],
    "Y": ["██╗   ██╗", "╚██╗ ██╔╝", " ╚████╔╝ ", "  ╚██╔╝  ", "   ██║   ", "   ╚═╝   "],
}

# 41 × 3: each letter is 5 × 6 dots, two dots per character (▀ top, ▄ bottom, █ both). Only ▀ ▄ █, which every
# console font has, so this one is also used where fancier symbols aren't available.
MEDIUM = {
    "A": ["▄▀▀▀▄", "█▄▄▄█", "█   █"],
    "R": ["█▀▀▀▄", "█▄▄▄▀", "█  ▀▄"],
    "D": ["█▀▀▀▄", "█   █", "█▄▄▄▀"],
    "H": ["█   █", "█▀▀▀█", "█   █"],
    "Y": ["█   █", " ▀▄▀ ", "  █  "],
}

# 27 × 2.
SMALL = {
    "A": ["▄▀█", "█▀█"],
    "R": ["█▀█", "█▀▄"],
    "D": ["█▀▄", "█▄▀"],
    "H": ["█ █", "█▀█"],
    "Y": ["█ █", " █ "],
}

FONTS = ((BIG, 0, 57), (MEDIUM, 1, 41), (SMALL, 1, 27))  # the big letters carry their own spacing
SHADE = set("╗║═╝╚╔")

# Her colours, from the logo: gold hair, cream, ice, sky, blue.
STOPS = [(0.00, (0xf2, 0xd5, 0x76)), (0.30, (0xd8, 0xb1, 0x60)), (0.50, (0xee, 0xe2, 0xb6)),
         (0.66, (0xd8, 0xee, 0xef)), (0.82, (0x54, 0xd1, 0xf7)), (1.00, (0x17, 0x8d, 0xef))]
CODE_COLOUR = "#54d1f7"


def width_of(font, gap):
    return sum(len(font[ch][0]) for ch in "ARADHYA") + gap * 6


def pick(width, plain=False):
    """The biggest font that fits in `width` columns (None if none does). plain: only ▀ ▄ █ (old console fonts)."""
    for font, gap, w in FONTS:
        if plain and font is BIG:
            continue
        if w <= width:
            return font, gap
    return None


def rows(font, gap):
    out = []
    for r in range(len(font["A"])):
        out.append((" " * gap).join(font[ch][r] for ch in "ARADHYA"))
    return out


def colour_at(t):
    t = min(1.0, max(0.0, t))
    for (t0, c0), (t1, c1) in zip(STOPS, STOPS[1:]):
        if t <= t1:
            f = (t - t0) / (t1 - t0) if t1 > t0 else 0
            return tuple(round(a + (b - a) * f) for a, b in zip(c0, c1))
    return STOPS[-1][1]


def cells(width, plain=False):
    """Rows of (character, "#rrggbb" or None) for the biggest wordmark that fits, or [] if none fits."""
    got = pick(width, plain)
    if not got:
        return []
    lines = rows(*got)
    w = len(lines[0])
    out = []
    for y, line in enumerate(lines):
        row = []
        for x, ch in enumerate(line):
            if ch == " ":
                row.append((ch, None))
                continue
            # left to right, gold → blue like her hair; by column only, so no steps show inside a letter
            r, g, b = colour_at(x / max(1, w - 1))
            if ch in SHADE:
                r, g, b = (round(v * 0.55) for v in (r, g, b))
            row.append((ch, f"#{r:02x}{g:02x}{b:02x}"))
        out.append(row)
    return out
