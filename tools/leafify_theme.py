"""One-time conversion of the dark "Nebula" palette in index.html and login.html to the Light Leafy
Green palette. Kept in the repository so the mapping is reviewable and can be re-run on a fresh copy.

Every color is mapped by what it styles (text, surface, border, shadow or accent), because the same
dark value means "page background" in one rule and "text" in another after the switch to a light UI:

  text      light-on-dark text      -> dark forest text
  surface   dark panels             -> warm white / white / soft leaf
  border    dark lines              -> leafy border
  accent    blue / indigo / violet  -> leafy greens
  status    red / amber / green     -> same hue, darkened where it was a light-on-dark variant

Usage: python3 tools/leafify_theme.py index.html login.html
"""

import colorsys
import re
import sys

# Light Leafy Green palette. Two values are slightly darker than the suggested palette so text meets
# WCAG AA (4.5:1) on every surface: secondary text and filled buttons with white labels.
PRIMARY = "#5F8F62"          # accents, icons, borders, focus rings, chart fills
PRIMARY_FILL = "#4B774F"     # filled buttons with white text (5.2:1); also the "primary hover" color
PRIMARY_FILL_HOVER = "#3F6B45"
DEEP_FOREST = "#234B32"      # headings, important text
SAGE = "#A8C3A0"             # secondary elements
SOFT_LEAF = "#E8F0E5"        # tints, selected rows, chips
SOFT_LEAF_2 = "#F1F6EF"      # hover surface
BACKGROUND = "#F7F9F5"
SURFACE = "#FFFFFF"
BORDER = "#DCE5D8"
BORDER_STRONG = "#C5D3C0"
TEXT = "#26352A"
TEXT_SECONDARY = "#5F6F62"   # palette #718071 is 3.9:1 on the background; this is 5.0:1
TEXT_MUTED = "#718071"       # placeholders and decorative captions only

TOKEN_MAP = {
    # accent tokens
    # The accent tokens also fill buttons that carry white labels, so they use the AA-safe fill green.
    "--ac": PRIMARY_FILL, "--ind": PRIMARY_FILL, "--blue": PRIMARY_FILL, "--p2": PRIMARY_FILL, "--c": None,
    "--act": PRIMARY_FILL_HOVER, "--indd": PRIMARY_FILL_HOVER, "--bink": PRIMARY_FILL_HOVER, "--p": PRIMARY_FILL_HOVER,
    # text tokens
    "--ink": TEXT, "--tx": TEXT, "--dk": DEEP_FOREST, "--navy": DEEP_FOREST, "--deep": DEEP_FOREST,
    "--g": DEEP_FOREST, "--mu": TEXT_SECONDARY, "--slate": TEXT_SECONDARY, "--muted": TEXT_SECONDARY,
    "--dim": TEXT_SECONDARY, "--mute": TEXT_SECONDARY,
    # surface tokens
    "--bg": BACKGROUND, "--bg-page": BACKGROUND, "--bg-card": SURFACE, "--card": SURFACE,
    "--bg-card-hover": SOFT_LEAF_2, "--bg-aside": SURFACE, "--bg-header": SURFACE, "--bg2": SOFT_LEAF_2,
    "--ms": SOFT_LEAF_2, "--paper": BACKGROUND, "--bg0": BACKGROUND, "--card-hover": SOFT_LEAF_2,
    # border tokens
    "--bd": BORDER, "--line": BORDER, "--bd-hover": BORDER_STRONG, "--bsoft": BORDER,
}

TEXT_PROPS = {"color", "fill", "stroke", "caret-color", "-webkit-text-fill-color", "text-decoration-color",
              "--ct", "--co", "--ok", "--bad"}
BORDER_PREFIXES = ("border", "outline", "--bd", "--line", "column-rule")
SHADOW_PROPS = {"box-shadow", "text-shadow", "--sh", "--sh2", "filter", "drop-shadow"}

HEX = re.compile(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-fA-F])")
RGBA = re.compile(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*([0-9.]+)\s*)?\)")
DECL = re.compile(r"(?P<prop>--[a-zA-Z0-9-]+|[a-zA-Z-]+)(?P<sep>\s*:\s*)(?P<value>[^;{}\"'`\n]*?(?:#[0-9a-fA-F]{3,6}|rgba?\([^)]*\))[^;{}\"'`\n]*?)(?=;|}|\"|'|`|\n|!important)")


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _hex(r: float, g: float, b: float) -> str:
    return "#{:02X}{:02X}{:02X}".format(*(max(0, min(255, round(v))) for v in (r, g, b)))


def _hls(rgb):
    return colorsys.rgb_to_hls(*(v / 255 for v in rgb))


def _family(rgb) -> str:
    h, light, s = _hls(rgb)
    deg = h * 360
    if s < 0.2 or (20 <= deg <= 65 and s < 0.4 and light > 0.78):
        return "neutral"
    if 185 <= deg <= 300:
        return "brand"  # the Nebula blues, indigos and violets
    return "status"


def _darken_status(rgb, target=0.27) -> str:
    h, light, s = _hls(rgb)
    if light <= target:
        return _hex(*rgb)
    r, g, b = colorsys.hls_to_rgb(h, target, min(s, 0.65))
    return _hex(r * 255, g * 255, b * 255)


def _role(prop: str) -> str:
    p = prop.lower()
    if p in TEXT_PROPS:
        return "text"
    if p.startswith(BORDER_PREFIXES):
        return "border"
    if p in SHADOW_PROPS or p.endswith("shadow"):
        return "shadow"
    return "surface"


# Third-party brand marks keep their own colors (the Google "G" in the sign-in buttons).
PRESERVE = {"#4285f4"}


def map_hex(color: str, role: str, prop: str = "") -> str:
    if color.lower() in ("#fff", "#ffffff") or color.lower() in PRESERVE:
        return color  # white surfaces and white labels on filled buttons stay white
    if prop in TOKEN_MAP and TOKEN_MAP[prop]:
        return TOKEN_MAP[prop]
    rgb = _rgb(color)
    fam = _family(rgb)
    _, light, _ = _hls(rgb)
    if color.lower() == "#000":
        return color if role != "shadow" else "#1F3326"
    if fam == "status":
        if role == "text":
            return _darken_status(rgb)
        if role == "surface" and light < 0.2:
            h, _, s = _hls(rgb)  # dark status panels become light tints of the same hue
            r, g, b = colorsys.hls_to_rgb(h, 0.93, min(s, 0.6))
            return _hex(r * 255, g * 255, b * 255)
        return _hex(*rgb)
    if fam == "brand":
        if role == "text":
            return DEEP_FOREST if light < 0.3 else PRIMARY_FILL_HOVER if light >= 0.6 else PRIMARY_FILL
        if role == "border":
            return BORDER_STRONG if light >= 0.75 else PRIMARY
        if role == "shadow":
            return PRIMARY
        # surface
        if light < 0.3:
            return SOFT_LEAF
        if light >= 0.85:
            return SOFT_LEAF_2 if light >= 0.95 else SOFT_LEAF
        if light >= 0.7:
            return SAGE
        return PRIMARY_FILL_HOVER if light < 0.6 else PRIMARY_FILL
    # neutral
    if role == "text":
        if light >= 0.85:
            return TEXT
        if light >= 0.55:
            return TEXT_SECONDARY
        if light >= 0.3:
            return TEXT_SECONDARY
        return TEXT
    if role == "border":
        return BORDER_STRONG if 0.24 <= light < 0.55 else BORDER
    if role == "shadow":
        return "#1F3326"
    if light < 0.105:
        return BACKGROUND
    if light < 0.15:
        return SURFACE
    if light < 0.3:
        return SOFT_LEAF_2
    if light < 0.75:
        return SOFT_LEAF
    return SURFACE if light >= 0.97 else BACKGROUND


def map_rgba(m: re.Match, role: str) -> str:
    r, g, b = (int(m.group(i)) for i in (1, 2, 3))
    a = float(m.group(4)) if m.group(4) is not None else 1.0
    fam = _family((r, g, b))
    _, light, _ = _hls((r, g, b))

    def out(rr, gg, bb, aa):
        aa = round(aa, 3)
        return f"rgba({rr},{gg},{bb},{aa:g})"

    if (r, g, b) == (255, 255, 255):
        if role == "text":
            return out(38, 53, 42, a)
        if role in ("surface", "border") and a < 0.5:
            return out(35, 75, 50, min(a, 0.1))  # faint white highlights on dark become faint green ones
        return out(255, 255, 255, a)
    if fam == "neutral" and light < 0.2:
        if role == "shadow":
            return out(31, 51, 38, round(min(a * 0.35, 0.18), 3))
        if role == "text":
            return out(38, 53, 42, a)
        if (r, g, b) == (0, 0, 0) and a >= 0.5:
            return out(35, 55, 40, 0.38)  # modal backdrops
        if (r, g, b) == (0, 0, 0):
            return out(35, 75, 50, min(a, 0.08))
        return out(255, 255, 255, max(a, 0.85))  # translucent dark panels become frosted white
    if fam == "neutral" and light >= 0.8:
        if role == "text":
            return out(38, 53, 42, a)
        if role in ("surface", "border") and a < 0.5:
            return out(35, 75, 50, min(a, 0.1))
        return out(255, 255, 255, a)
    if fam == "brand":
        if role == "text":
            return out(35, 75, 50, a) if light < 0.3 else out(63, 107, 69, max(a, 0.9))
        if light < 0.3:
            return out(35, 75, 50, a)
        if light >= 0.75:
            return out(168, 195, 160, a)
        return out(95, 143, 98, a)
    return out(r, g, b, a)


def convert(text: str) -> str:
    def decl(m: re.Match) -> str:
        prop = m.group("prop")
        role = _role(prop)
        value = m.group("value")
        value = HEX.sub(lambda h: map_hex(h.group(0), role, prop), value)
        value = RGBA.sub(lambda r: map_rgba(r, role), value)
        return f"{prop}{m.group('sep')}{value}"

    text = DECL.sub(decl, text)

    # SVG illustrations (avatars, icons): fill/stroke attributes keep their light/dark structure.
    def svg_attr(m: re.Match) -> str:
        color = m.group(2)
        rgb = _rgb(color)
        if _family(rgb) != "brand" or color.lower() in PRESERVE:
            return m.group(0)
        _, light, _ = _hls(rgb)
        mapped = DEEP_FOREST if light < 0.3 else SAGE if light >= 0.7 else PRIMARY
        return f'{m.group(1)}"{mapped}"'

    text = re.sub(r'((?:fill|stroke|stop-color)=)"(#[0-9a-fA-F]{3,6})"', svg_attr, text)
    # Colors outside a CSS declaration (chart palettes, SVG attributes, JS strings) are accents.
    text = HEX.sub(lambda h: map_hex(h.group(0), "surface") if _family(_rgb(h.group(0))) == "brand" else h.group(0), text)
    text = re.sub(r"color-scheme\s*:\s*dark", lambda m: m.group(0).replace("dark", "light"), text)
    return text


if __name__ == "__main__":
    for path in sys.argv[1:]:
        with open(path, encoding="utf-8") as f:
            original = f.read()
        with open(path, "w", encoding="utf-8") as f:
            f.write(convert(original))
        print(f"converted {path}")
