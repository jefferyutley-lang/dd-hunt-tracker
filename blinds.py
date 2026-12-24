"""Blind locations for the Duck Digglers farm.

Jeff marked four blinds on the framed "Duck Digglers Farm" map (Dec 23, 2026) and
gave each one's facing on a compass plus water depth for two of them. Spots below
are approximate, read off those photos and mapped onto the app's master schematic
(farm_maps/overview-labeled-key.png, 2493x1721 px). Facings are true compass
bearings (north up, east right), not the mirrored rose printed on the framed map.
"""
from __future__ import annotations

import html
import io
import math
from pathlib import Path

MAP_SIZE = (2493, 1721)
# left, top, right, bottom of the farm drawing on the master schematic
MAP_CROP = (380, 20, 2160, 1700)

# map_xy: approximate pixel on overview-labeled-key.png (None = unit only, no spot)
BLINDS = [
    {
        "name": "Train Wreck",
        "unit": "Money",
        "unit_label": "Money Hole",
        "facing": "S",
        "degrees": 180,
        "water": "",
        "where": "North / northwest part of Money Hole, near the north edge",
        "map_xy": (890, 315),
        "note": "Train wreck faces straight south",
    },
    {
        "name": "Old Money",
        "unit": "Money",
        "unit_label": "Money Hole",
        "facing": "WNW",
        "degrees": 300,
        "water": "",
        "where": "East side of Money Hole, by the small island",
        "map_xy": (1190, 515),
        "note": "Old money- wNW 300 on compass",
    },
    {
        "name": "Refuge Wheat",
        "unit": "Refuge",
        "unit_label": "Refuge Hole",
        "facing": "SSE",
        "degrees": 150,
        "water": 'About 2" water',
        "where": "Northwest part of Refuge Hole, near Money Hole and Willow Hole",
        "map_xy": (1330, 975),
        "note": 'Refuge wheat blind- SSE 150 on compass 2" water',
    },
    {
        "name": "Willow",
        "unit": "Willow",
        "unit_label": "Willow Hole",
        "facing": "WSW",
        "degrees": 240,
        "water": "Shin-deep water",
        "where": "North part of Willow Hole",
        "map_xy": (1345, 560),
        "note": "Willow- shin deep water 240 on compass wsw",
    },
]

BLIND_COLORS = ["#B23A2E", "#1F5FA8", "#C27C0E", "#2E7D4F"]

COMPASS_16 = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
              "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]


def compass_point(degrees: float) -> str:
    return COMPASS_16[int(((degrees % 360) + 11.25) // 22.5) % 16]


def facing_text(blind: dict) -> str:
    return f"{blind['facing']} \u00b7 {blind['degrees']}\u00b0"


def _arrow_points(cx: float, cy: float, degrees: float, length: float):
    """Tail and tip of an arrow starting at (cx, cy) pointing toward bearing degrees."""
    a = math.radians(degrees)
    return (cx, cy), (cx + length * math.sin(a), cy - length * math.cos(a))


def compass_svg(degrees: float, color: str = "#1B3A2A", size: int = 92) -> str:
    """Small compass dial with an arrow pointing the way the blind faces."""
    c = size / 2
    r = c - 4
    (tx, ty), (hx, hy) = _arrow_points(c, c + r * 0.18, degrees, r * 0.95)
    # pull tail back a little so the arrow crosses the center
    a = math.radians(degrees)
    tx -= math.sin(a) * r * 0.35
    ty += math.cos(a) * r * 0.35
    head = r * 0.26
    left = (hx - head * math.sin(a - 0.45), hy + head * math.cos(a - 0.45))
    right = (hx - head * math.sin(a + 0.45), hy + head * math.cos(a + 0.45))
    ticks = []
    for deg, lab in ((0, "N"), (90, "E"), (180, "S"), (270, "W")):
        rr = r - 9
        x = c + rr * math.sin(math.radians(deg))
        y = c - rr * math.cos(math.radians(deg))
        ticks.append(f'<text x="{x:.1f}" y="{y + 3.5:.1f}" text-anchor="middle" font-size="10" '
                     f'font-weight="{700 if lab == "N" else 500}" fill="{"#B23A2E" if lab == "N" else "#4a5c52"}">{lab}</text>')
    return (
        f'<svg viewBox="0 0 {size} {size}" width="{size}" height="{size}" role="img" '
        f'aria-label="Faces {int(degrees)} degrees" xmlns="http://www.w3.org/2000/svg">'
        f'<circle cx="{c}" cy="{c}" r="{r}" fill="#fff" stroke="#c5c0b0" stroke-width="2"/>'
        + "".join(ticks) +
        f'<line x1="{tx:.1f}" y1="{ty:.1f}" x2="{hx:.1f}" y2="{hy:.1f}" stroke="{color}" stroke-width="4" stroke-linecap="round"/>'
        f'<polygon points="{hx:.1f},{hy:.1f} {left[0]:.1f},{left[1]:.1f} {right[0]:.1f},{right[1]:.1f}" fill="{color}"/>'
        f'<circle cx="{c}" cy="{c + r * 0.18:.1f}" r="3" fill="{color}"/>'
        f'</svg>'
    )


def _font(size: int, bold: bool = True):
    from PIL import ImageFont
    names = (["DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"] if bold
             else ["DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"])
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def annotate_map(map_path: str | Path, blinds=None) -> bytes | None:
    """PNG bytes of the master schematic with each blind's numbered spot and facing arrow.

    Numbers on the map match the cards below it. The source image is only read, never changed.
    """
    from PIL import Image, ImageDraw

    blinds = BLINDS if blinds is None else blinds
    p = Path(map_path)
    if not p.exists():
        return None
    img = Image.open(p).convert("RGB")
    sx, sy = img.width / MAP_SIZE[0], img.height / MAP_SIZE[1]

    draw = ImageDraw.Draw(img)
    for i, b in enumerate(blinds):
        if not b.get("map_xy"):
            continue
        color = BLIND_COLORS[i % len(BLIND_COLORS)]
        x, y = b["map_xy"][0] * sx, b["map_xy"][1] * sy
        a = math.radians(b["degrees"])
        R = 38
        # facing arrow starts at the edge of the marker so the number stays clear
        sxp, syp = x + (R + 6) * math.sin(a), y - (R + 6) * math.cos(a)
        L = 150
        ex, ey = x + (R + 6 + L) * math.sin(a), y - (R + 6 + L) * math.cos(a)
        draw.line([(sxp, syp), (ex, ey)], fill="white", width=26)
        draw.line([(sxp, syp), (ex, ey)], fill=color, width=16)
        head = 52
        tip = (ex + 14 * math.sin(a), ey - 14 * math.cos(a))
        pts = [tip,
               (ex - head * math.sin(a - 0.48), ey + head * math.cos(a - 0.48)),
               (ex - head * math.sin(a + 0.48), ey + head * math.cos(a + 0.48))]
        draw.polygon(pts, fill=color, outline="white")
        draw.ellipse([x - R - 7, y - R - 7, x + R + 7, y + R + 7], fill="white")
        draw.ellipse([x - R, y - R, x + R, y + R], fill=color)
        num = str(i + 1)
        f = _font(52)
        bb = draw.textbbox((0, 0), num, font=f)
        draw.text((x - (bb[2] - bb[0]) / 2 - bb[0], y - (bb[3] - bb[1]) / 2 - bb[1]), num, fill="white", font=f)

    # Crop to the farm itself (drop empty margins) so the blinds read bigger on a phone.
    img = img.crop(tuple(int(v * (sx if i % 2 == 0 else sy)) for i, v in enumerate(MAP_CROP)))

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def blinds_section_html(blinds=None) -> str:
    blinds = BLINDS if blinds is None else blinds
    cards = []
    for i, b in enumerate(blinds):
        color = BLIND_COLORS[i % len(BLIND_COLORS)]
        water = (f'<div style="font-size:.85rem;color:#1B3A2A;margin-top:4px">\U0001F4A7 {html.escape(b["water"])}</div>'
                 if b.get("water") else "")
        cards.append(
            f'<div style="background:#fff;border:1px solid #c5c0b0;border-left:5px solid {color};border-radius:10px;'
            f'padding:8px 10px;display:flex;gap:10px;align-items:center">'
            f'<div style="flex:0 0 auto">{compass_svg(b["degrees"], color, 84)}</div>'
            f'<div style="min-width:0">'
            f'<div style="font-size:1.05rem;font-weight:700;color:#1B3A2A">'
            f'<span style="display:inline-block;background:{color};color:#fff;border-radius:50%;width:1.4rem;height:1.4rem;'
            f'text-align:center;line-height:1.4rem;font-size:.85rem;margin-right:6px">{i + 1}</span>{html.escape(b["name"])}</div>'
            f'<div style="font-size:.95rem;color:#1B3A2A;margin-top:2px">Faces <b>{html.escape(b["facing"])}</b> \u00b7 {b["degrees"]}\u00b0</div>'
            f'{water}'
            f'<div style="font-size:.78rem;color:#4a5c52;margin-top:3px">{html.escape(b["unit_label"])} \u00b7 {html.escape(b["where"])}</div>'
            f'</div></div>'
        )
    return (
        '<div id="dd-blinds" style="display:grid;grid-template-columns:1fr;gap:8px;margin:4px 0 6px 0">'
        + "".join(cards) + "</div>"
    )


def render_blinds_section(st, farm_maps_dir: str | Path) -> None:
    st.subheader("\U0001F9ED Blind Locations")
    st.caption("Where each blind sits and which way it faces. Arrows point the direction the blind faces "
               "(compass bearing, north up). Spots on the map are approximate, from the marked farm map.")
    png = annotate_map(Path(farm_maps_dir) / "overview-labeled-key.png")
    if png:
        st.image(png, caption="Blind locations and facing directions", use_container_width=True)
    st.markdown(blinds_section_html(), unsafe_allow_html=True)
