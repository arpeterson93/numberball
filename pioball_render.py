"""Renders PioBall's tables (graded pitch, current guesses, leaderboard) as PNGs (Pillow only)."""
from __future__ import annotations

import io
import os

from PIL import Image, ImageDraw, ImageFont

import swing_game
import utils

_BG = (32, 34, 37)
_ROW_A = (43, 45, 49)
_ROW_B = (49, 51, 56)
_ROW_HL = (28, 54, 80)          # the Actual row / a just-added guess
_TEXT = (240, 240, 240)
_MUTED = (160, 164, 170)
_POS = (87, 184, 87)
_NEG = (224, 108, 117)
# Same palette as the Gameday scorebug (docs/css/style.css, dark theme).
_BASE_ON = (110, 168, 240)
_OFF_FILL = (26, 32, 41)
_OFF_STROKE = (74, 83, 97)
_OUT_ON = (200, 16, 46)
_S = 2  # render at 2x so the image stays sharp when Discord scales it

_FONT_FILES = {
    False: ("segoeui.ttf", "arial.ttf", "calibri.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"),
    True: ("segoeuib.ttf", "arialbd.ttf", "calibrib.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"),
}


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in _FONT_FILES[bold]:
        try:
            return ImageFont.truetype(name, size * _S)
        except OSError:
            continue
    return ImageFont.load_default(size * _S)


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _ink_on(bg: tuple[int, int, int]) -> tuple[int, int, int]:
    lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
    return (20, 20, 20) if lum > 150 else (255, 255, 255)


def _fmt(v: float, nd: int, suffix: str = "") -> str:
    """Signed number with no "-0.00": anything that rounds to zero prints unsigned."""
    if round(v, nd) == 0:
        return f"{0:.{nd}f}{suffix}"
    return f"{v:+.{nd}f}{suffix}"


def _px(v: float) -> int:
    return int(v * _S)


# ------------------------------------------------------------- header pieces

def _draw_situation(d: ImageDraw.ImageDraw, right: float, top: float, p: dict) -> None:
    """Inning triangle + number, then the base diamond with out dots under it,
    mirroring the Gameday scorebug (utils.bases_diamond geometry, key_moments_build._diamond_svg)."""
    if p.get("inning") is None or not p.get("obc"):
        return
    obc = str(p["obc"]).zfill(3)
    outs = min(int(p.get("outs") or 0), 2)
    dia_w = 34
    ox = right - dia_w
    # diamond: viewBox -2 -2 34 34, three 10x10 squares rotated 45deg (2B top, 1B right, 3B left)
    for (cx, cy), on in (((15, 6.4), obc[1] == "1"), ((23.9, 15.3), obc[2] == "1"), ((6.1, 15.3), obc[0] == "1")):
        x, y, r = ox + cx + 2, top + cy + 2, 5 * 2 ** 0.5
        d.polygon([(_px(x), _px(y - r)), (_px(x + r), _px(y)), (_px(x), _px(y + r)), (_px(x - r), _px(y))],
                  fill=_BASE_ON if on else _OFF_FILL, outline=_BASE_ON if on else _OFF_STROKE, width=_S)
    dots_x = ox + (dia_w - 21) / 2
    for i in range(2):
        cx, cy = dots_x + 4 + i * 13, top + dia_w + 8
        d.ellipse((_px(cx - 4), _px(cy - 4), _px(cx + 4), _px(cy + 4)),
                  fill=_OUT_ON if i < outs else _OFF_FILL, outline=_OUT_ON if i < outs else _OFF_STROKE, width=_S)
    f = _font(22, True)
    num = str(p["inning"])
    tx = ox - 14 - d.textlength(num, font=f) / _S
    d.text((_px(tx), _px(top + 17)), num, font=f, fill=_TEXT, anchor="lm")
    _triangle(d, tx - 12, top + 17, str(p.get("half") or "").lower() == "bottom")


def _triangle(d: ImageDraw.ImageDraw, ax: float, ay: float, bottom: bool, s: float = 1.0) -> None:
    """Inning marker: up triangle = top half, down triangle = bottom half."""
    if bottom:
        pts = [(ax - 7 * s, ay - 5 * s), (ax + 7 * s, ay - 5 * s), (ax, ay + 6 * s)]
    else:
        pts = [(ax - 7 * s, ay + 5 * s), (ax + 7 * s, ay + 5 * s), (ax, ay - 6 * s)]
    d.polygon([(_px(x), _px(y)) for x, y in pts], fill=_TEXT)


# ------------------------------------------------------------- generic table

_EMOJI_FONT: list = []   # [font or None], loaded once


def _emoji_font():
    if not _EMOJI_FONT:
        font = None
        for name in ("seguiemj.ttf", "Segoe UI Emoji", "NotoColorEmoji.ttf"):
            try:
                font = ImageFont.truetype(name, 20 * _S)
                break
            except OSError:
                continue
        _EMOJI_FONT.append(font)
    return _EMOJI_FONT[0]


def _flame(d: ImageDraw.ImageDraw, cx: float, cy: float, h: float = 22) -> None:
    """The 🔥 emoji centred on cx, cy from the system's colour emoji font; a drawn
    flame (outer orange, inner yellow) when no emoji font is installed."""
    font = _emoji_font()
    if font is not None:
        try:
            d.text((_px(cx), _px(cy)), "\U0001F525", font=font, embedded_color=True, anchor="mm")
            return
        except Exception:
            pass

    def shape(pts, col):
        d.polygon([(_px(cx + x * h / 22), _px(cy + y * h / 22)) for x, y in pts], fill=col)
    shape([(0, -11), (2, -7), (5, -3), (7, 2), (6, 6), (3, 9), (0, 11), (-3, 9), (-6, 6), (-7, 2),
           (-5, -2), (-3, -4), (-3, -8)], (244, 110, 22))
    shape([(0, -2), (2, 1), (4, 4), (3, 7), (0, 9), (-3, 7), (-4, 4), (-2, 1)], (255, 200, 60))


def _bullseye(d: ImageDraw.ImageDraw, cx: float, cy: float, count: int, r: float = 19) -> None:
    """The 0-diff badge: a gold-rimmed dartboard bullseye, with "x2" etc. to its right
    when there is more than one (nothing extra for a single one)."""
    for rad, col in ((r, (245, 190, 40)), (r - 3, (214, 40, 57)), (r * 0.66, (255, 255, 255)),
                     (r * 0.44, (214, 40, 57)), (r * 0.22, (255, 255, 255))):
        d.ellipse((_px(cx - rad), _px(cy - rad), _px(cx + rad), _px(cy + rad)), fill=col)
    if count > 1:
        d.text((_px(cx + r + 8), _px(cy)), f"x{count}", font=_font(26, True), fill=(255, 255, 255), anchor="lm")


def _table(title: str, subtitle: str | None, p: dict | None, cols: list[dict], rows: list[dict],
           footer_h: int = 0, footer=None, as_image: bool = False):
    """cols: {label, w, align: l|r|c, kind: text|rank|chip|signed}. rows: {cells, bg?, bold?}.
    p (a swing_pitches row) adds the inning/bases/outs graphic to the header."""
    pad, row_h, head_h, title_h = 20, 40, 30, (78 if title else 0)
    width = pad * 2 + sum(c["w"] for c in cols)
    height = title_h + head_h + len(rows) * row_h + pad + footer_h
    img = Image.new("RGB", (width * _S, height * _S), _BG)
    d = ImageDraw.Draw(img)

    if title:
        d.text((_px(pad), _px(16)), title, font=_font(24, True), fill=_TEXT)
    if subtitle:
        d.text((_px(pad), _px(48)), subtitle, font=_font(15), fill=_MUTED)
    if p:
        _draw_situation(d, width - pad, 10, p)

    xs, x = [], pad
    for c in cols:
        xs.append(x)
        x += c["w"]

    def anchor_xy(i, align):
        c = cols[i]
        if align == "r":
            return xs[i] + c["w"] - 8, "rm"
        if align == "c":
            return xs[i] + c["w"] / 2, "mm"
        return xs[i], "lm"

    hf, bf, nf = _font(12, True), _font(16, True), _font(16)
    y = title_h
    for i, c in enumerate(cols):
        ax, an = anchor_xy(i, c.get("align", "l"))
        d.text((_px(ax), _px(y + head_h / 2 + 2)), c["label"], font=hf, fill=_MUTED, anchor=an)
    y += head_h

    for ri, row in enumerate(rows):
        bg = row.get("bg") or (_ROW_A if ri % 2 == 0 else _ROW_B)
        d.rectangle((0, _px(y), _px(width), _px(y + row_h)), fill=bg)
        mid = _px(y + row_h / 2)
        for i, c in enumerate(cols):
            val = row["cells"][i]
            if val is None:
                continue
            ax, an = anchor_xy(i, c.get("align", "l"))
            kind = c.get("kind", "text")
            if kind == "inning":
                inn, half = val
                _triangle(d, xs[i] + 8, y + row_h / 2, half == "bottom", 0.8)
                d.text((_px(xs[i] + 20), mid), str(inn), font=nf, fill=_TEXT, anchor="lm")
                continue
            if kind == "chip":
                try:
                    chip = _hex(utils._result_color(val))
                except Exception:
                    chip = (200, 200, 200)
                x0, x1 = xs[i] + (c["w"] - 72) / 2, xs[i] + (c["w"] + 72) / 2
                d.rounded_rectangle((_px(x0), _px(y + 8), _px(x1), _px(y + row_h - 8)), radius=_px(6), fill=chip)
                d.text((_px((x0 + x1) / 2), mid), val, font=bf, fill=_ink_on(chip), anchor="mm")
                continue
            color, font = _TEXT, (bf if (c.get("bold") or (row.get("bold") and i == 1)) else nf)
            if kind == "rank":
                color = _MUTED
            elif kind == "signed":
                try:
                    v = float(str(val).rstrip("%"))
                except ValueError:
                    v = 0.0
                color = _POS if v > 0 else (_NEG if v < 0 else _TEXT)
            text = str(val)
            if c.get("clip"):
                while len(text) > 1 and d.textlength(text, font=font) / _S > c["w"] - 12:
                    text = text[:-1]
                if text != str(val):
                    text = text[:-1] + ".."
            d.text((_px(ax), mid), text, font=font, fill=color, anchor=an)
            if i == 1 and row.get("flame"):  # on fire: a flame just right of the player's name
                _flame(d, ax + d.textlength(text, font=font) / _S + 16, y + row_h / 2)
        y += row_h
    if footer:
        footer(d, y + 10, width)

    if as_image:
        return img
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _last(name: str | None) -> str:
    return (name or "?").split()[-1]


def _matchup_short(p: dict) -> str:
    """Last names only, for table rows: "Gilwater vs Rousseau"."""
    return f"{_last(p.get('batter'))} vs {_last(p.get('pitcher'))}" if p.get("batter") else "Pioneers PA"


def _matchup(p: dict) -> str:
    return f"{p.get('batter')} vs {p.get('pitcher') or '?'}" if p.get("batter") else "Pioneers plate appearance"


# ------------------------------------------------------------- public renderers

def render_graded_table(g: dict) -> io.BytesIO:
    """g is a swing_game.grade payload: pitch, pitch_row, actual, guesses
    (already sorted by lowest diff). The manager's Actual row sits first."""
    p, a = g["pitch_row"], g["actual"]
    pitch = str(g["pitch"])
    cols = [{"label": "#", "w": 36, "kind": "rank"},
            {"label": "PLAYER", "w": 230},
            {"label": "PITCH", "w": 80, "align": "r"},
            {"label": "SWING", "w": 80, "align": "r"},
            {"label": "DIFF", "w": 80, "align": "r", "bold": True},
            {"label": "RESULT", "w": 104, "align": "c", "kind": "chip"}]
    rows = []
    if a.get("swing") is not None and a.get("diff") is not None:
        rows.append({"cells": [None, swing_game.ACTUAL_NAME, pitch, str(a["swing"]), str(a["diff"]),
                               a.get("result") or "?"], "bg": _ROW_HL, "bold": True})
    m = g.get("model")
    if m:
        rows.append({"cells": [None, swing_game.MODEL_NAME, None, str(m["swing"]), str(m["diff"]), m["result"]],
                     "bg": _ROW_HL, "bold": True})
    for i, r in enumerate(g["guesses"], 1):
        rows.append({"cells": [str(i), r["user_name"], None, str(r["guess"]), str(r["diff"]), r["result"]]})
    return _table(_matchup_short(p) if p.get("batter") else _matchup(p), None, p, cols, rows)


def render_guesses_table(c: dict, highlight_user_id: str | None = None) -> io.BytesIO:
    """c is swing_game.current_pa(): the open pitch's guesses, lowest swing first.
    highlight_user_id marks the row that was just added."""
    p = c["pitch_row"]
    cols = [{"label": "#", "w": 36, "kind": "rank"},
            {"label": "PLAYER", "w": 260},
            {"label": "SWING", "w": 100, "align": "r", "bold": True}]
    rows = []
    for i, g in enumerate(c["guesses"], 1):
        hl = highlight_user_id is not None and str(g["user_id"]) == str(highlight_user_id)
        rows.append({"cells": [str(i), g["user_name"], str(g["guess"])], "bg": _ROW_HL if hl else None, "bold": hl,
                     "flame": g.get("hot")})
    sub = "Pitch is in - guessing closed" if c.get("closed") else "Active guesses"
    return _table(_matchup_short(p) if p.get("batter") else "Our next plate appearance", sub, p if p.get("batter") else None,
                  cols, rows)


def render_leaderboard(rows_in: list[dict], title: str, sort_label: str) -> io.BytesIO:
    def signed(v, fmt):
        return format(v, fmt)

    cols = [{"label": "#", "w": 36, "kind": "rank"},
            {"label": "PLAYER", "w": 190},
            {"label": "PA", "w": 52, "align": "r"},
            {"label": "DPA", "w": 60, "align": "r"},
            {"label": "RV", "w": 72, "align": "r", "kind": "signed"},
            {"label": "RE24", "w": 72, "align": "r", "kind": "signed"},
            {"label": "WPA", "w": 72, "align": "r", "kind": "signed"},
            {"label": "AVG", "w": 64, "align": "r"},
            {"label": "OBP", "w": 64, "align": "r"},
            {"label": "SLG", "w": 64, "align": "r"},
            {"label": "OPS", "w": 64, "align": "r", "bold": True}]
    rows = []
    for i, r in enumerate(rows_in[:15], 1):
        dpa = "-" if r.get("DPA") is None else f"{r['DPA']:.1f}"
        rows.append({"cells": [str(i), r["name"], str(r["PA"]), dpa, _fmt(r["RV"], 2), _fmt(r["RE24"], 2),
                               _fmt(r["WPA"], 1, "%"),
                               swing_game._f(r["AVG"]), swing_game._f(r["OBP"]),
                               swing_game._f(r["SLG"]), swing_game._f(r["OPS"])]})
    return _table(title, None, None, cols, rows)


def _panel_title(d: ImageDraw.ImageDraw, x: float, y: float, text: str) -> None:
    d.text((_px(x), _px(y)), text, font=_font(12, True), fill=_MUTED, anchor="lm")


def _wheel(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, rows: list[dict]) -> None:
    """The 1-1000 swing wheel (pitch 1 at 12 o'clock, clockwise - the scouting radials'
    layout) with time as radius: the newest plate appearance rides the outer ring and
    older ones step toward the center. On each ring a hollow dot is the real pitch, a
    filled dot (result color) is the guess, and an arc along the ring joins them.
    rows are newest first."""
    import math
    n = len(rows)

    def ring_r(k):
        return r - (r * 0.7) * k / max(n - 1, 1)

    def pt(v, rad):
        a = (v / 1000) * 2 * math.pi
        return _px(cx + rad * math.sin(a)), _px(cy - rad * math.cos(a))

    for k in range(n):  # faint track per plate appearance, the outer one a bit stronger
        rr = ring_r(k)
        d.ellipse((_px(cx - rr), _px(cy - rr), _px(cx + rr), _px(cy + rr)),
                  outline=_OFF_STROKE if k == 0 else (52, 58, 68), width=_S)
    lf = _font(11, True)
    for v, lab in ((1000, "1"), (250, "250"), (500, "500"), (750, "750")):
        d.text(pt(v, r + 14), lab, font=lf, fill=_MUTED, anchor="mm")
    dot = max(2.5, min(5.0, r * 0.7 / max(n - 1, 1) * 0.45))
    for k in range(n - 1, -1, -1):  # draw old first so the newest sits on top
        row = rows[k]
        if row.get("pitch") is None or row.get("guess") is None:
            continue
        rr, col = ring_r(k), _result_rgb(row["result"])
        signed = ((row["guess"] - row["pitch"] + 500) % 1000) - 500
        start, end = (row["pitch"], row["guess"]) if signed >= 0 else (row["guess"], row["pitch"])
        if signed != 0:  # PIL arcs run clockwise from 3 o'clock; ours start at 12
            d.arc((_px(cx - rr), _px(cy - rr), _px(cx + rr), _px(cy + rr)),
                  start=start * 0.36 - 90, end=end * 0.36 - 90, fill=col, width=2 * _S)
        (px_, py_), (gx, gy) = pt(row["pitch"], rr), pt(row["guess"], rr)
        d.ellipse((px_ - dot * _S, py_ - dot * _S, px_ + dot * _S, py_ + dot * _S), fill=_BG, outline=_TEXT, width=_S)
        d.ellipse((gx - dot * _S, gy - dot * _S, gx + dot * _S, gy + dot * _S), fill=col)


def _result_rgb(result: str) -> tuple[int, int, int]:
    try:
        return _hex(utils._result_color(result))
    except Exception:
        return (200, 200, 200)


def _cumulative(d: ImageDraw.ImageDraw, x0: float, y0: float, w: float, h: float,
                mine: list[float | None], actual: list[float | None]) -> None:
    """Running run value (RV) over the shown PAs, oldest to newest: the player's guesses (blue)
    against what the manager's real swings produced on the same pitches (grey).
    Blue above grey = their reads beat the actual swings."""
    grey = (150, 156, 166)

    def cum(vals):
        run, out = 0.0, []
        for v in vals:
            run += v or 0.0
            out.append(run)
        return out

    a, b = cum(mine), cum(actual)
    lo, hi = min(0.0, *a, *b), max(0.0, *a, *b)
    span = (hi - lo) or 1.0
    n = len(a)

    def xy(i, v):
        return _px(x0 + (w * i / (n - 1) if n > 1 else w / 2)), _px(y0 + h - h * (v - lo) / span)

    zy = _px(y0 + h - h * (0 - lo) / span)
    d.line((_px(x0), zy, _px(x0 + w), zy), fill=_OFF_STROKE, width=_S)
    for series, col in ((b, grey), (a, _BASE_ON)):
        pts = [xy(i, v) for i, v in enumerate(series)]
        if len(pts) > 1:
            d.line(pts, fill=col, width=2 * _S)
        for x, y in pts:
            d.ellipse((x - 3 * _S, y - 3 * _S, x + 3 * _S, y + 3 * _S), fill=col)
    for series, col, dy in ((a, _BASE_ON, -10), (b, grey, 10)):
        x, y = xy(n - 1, series[-1])
        d.text((x + 8 * _S, y + dy * _S // 2), f"{series[-1]:+.2f}", font=_font(12, True), fill=col, anchor="lm")
    d.ellipse((_px(x0), _px(y0 - 22), _px(x0 + 8), _px(y0 - 14)), fill=_BASE_ON)
    d.text((_px(x0 + 13), _px(y0 - 18)), "guesses", font=_font(10), fill=_MUTED, anchor="lm")
    d.ellipse((_px(x0 + 70), _px(y0 - 22), _px(x0 + 78), _px(y0 - 14)), fill=grey)
    d.text((_px(x0 + 83), _px(y0 - 18)), "actual swings", font=_font(10), fill=_MUTED, anchor="lm")


def _miss_bars(d: ImageDraw.ImageDraw, x0: float, y0: float, w: float, h: float, rows: list[dict]) -> None:
    """Signed miss (guess minus pitch, around the wheel) per PA, oldest to newest:
    bars above the line = guessed high, below = guessed low. Shows bias."""
    mid = y0 + h / 2
    d.line((_px(x0), _px(mid), _px(x0 + w), _px(mid)), fill=_OFF_STROKE, width=_S)
    n = len(rows)
    bw = min(22.0, w / max(n, 1) - 4)
    for i, r in enumerate(rows):
        if r.get("pitch") is None or r.get("guess") is None:
            continue
        signed = ((r["guess"] - r["pitch"] + 500) % 1000) - 500
        cx = x0 + w * (i + 0.5) / n
        bh = (h / 2) * signed / 500
        d.rectangle((_px(cx - bw / 2), _px(min(mid, mid - bh)), _px(cx + bw / 2), _px(max(mid, mid - bh))),
                    fill=_result_rgb(r["result"]))
    d.text((_px(x0 + w), _px(y0 + 4)), "high", font=_font(10), fill=_MUTED, anchor="rt")
    d.text((_px(x0 + w), _px(y0 + h - 4)), "low", font=_font(10), fill=_MUTED, anchor="rb")


_LOGO_CACHE: dict = {}


def _logo(url: str | None):
    """The team logo (RGBA) from its URL, cached; None if it can't be fetched."""
    if not url:
        return None
    if url not in _LOGO_CACHE:
        try:
            if url.startswith("http"):
                import urllib.request
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=6) as resp:
                    _LOGO_CACHE[url] = Image.open(io.BytesIO(resp.read())).convert("RGBA")
            else:  # the teams table stores the newest logos as docs-relative paths (img/logos/...)
                here = os.path.dirname(os.path.abspath(__file__))
                _LOGO_CACHE[url] = Image.open(os.path.join(here, "docs", url)).convert("RGBA")
        except Exception:
            _LOGO_CACHE[url] = None
    return _LOGO_CACHE[url]


def render_player(name: str, card: dict) -> io.BytesIO:
    """Baseball-card layout: name banner, stat blocks for this game / season /
    all time, three visualizations of the recent guesses, then the recent-guess
    table. card is swing_game.player_card()."""
    hist = card["history"]
    rows = hist["rows"]                      # newest first
    chron = list(reversed(rows))             # oldest first, for the trend plots
    pad = 20
    cols = [{"label": "#", "w": 34, "kind": "rank"},
            {"label": "INN", "w": 56, "kind": "inning"},
            {"label": "MATCHUP", "w": 230, "clip": True},
            {"label": "PITCH", "w": 66, "align": "r"},
            {"label": "SWING", "w": 66, "align": "r"},
            {"label": "DIFF", "w": 66, "align": "r", "bold": True},
            {"label": "RESULT", "w": 100, "align": "c", "kind": "chip"},
            {"label": "ACTUAL", "w": 100, "align": "c", "kind": "chip"},
            {"label": "RE24", "w": 76, "align": "r", "kind": "signed"},
            {"label": "WPA", "w": 76, "align": "r", "kind": "signed"}]
    trows = []
    for i, r in enumerate(rows, 1):
        p = r["pitch_row"]
        trows.append({"cells": [
            str(i), (p.get("inning"), str(p.get("half") or "").lower()) if p.get("inning") is not None else None,
            _matchup_short(p), str(r["pitch"]) if r["pitch"] is not None else "-", str(r["guess"]),
            "-" if r["diff"] is None else str(r["diff"]), r["result"], r.get("actual_result"),
            "-" if r["re24"] is None else _fmt(r["re24"], 2),
            "-" if r["wpa"] is None else _fmt(r["wpa"], 1, "%")]})
    table = _table("", None, None, cols, trows, as_image=True)
    W = table.width // _S
    banner_h, stats_h, viz_h, label_h = 84, 176, 240, 34
    H = banner_h + stats_h + viz_h + label_h + table.height // _S + pad
    img = Image.new("RGB", (W * _S, H * _S), _BG)
    d = ImageDraw.Draw(img)

    # banner: the name across the top
    brand = swing_game.team_brand()
    try:
        banner = _hex(brand.get("primary_hex") or "004e92")
    except Exception:
        banner = (0, 78, 146)
    d.rectangle((0, 0, _px(W), _px(banner_h)), fill=banner)
    d.text((_px(pad), _px(banner_h / 2)), name, font=_font(40, True), fill=(255, 255, 255), anchor="lm")
    zero = ((card["scopes"].get("all") or {}).get("ZERO") or 0)
    if zero:
        _bullseye(d, pad + d.textlength(name, font=_font(40, True)) / _S + 30, banner_h / 2, zero)
    logo = _logo(brand.get("logo_url"))
    if logo:
        lh = banner_h - 16
        lw = max(1, int(logo.width * lh / logo.height))
        mark = logo.resize((lw * _S, lh * _S), Image.LANCZOS)
        img.paste(mark, (_px(W - pad - lw), _px(8)), mark)

    # stat blocks
    sc = card["scopes"]
    blocks = [("THIS GAME", sc.get("game")), (f"SEASON {card['season']}" if card.get("season") is not None
                                              else "SEASON", sc.get("season")), ("ALL TIME", sc.get("all"))]
    bw = (W - pad * 4) / 3
    for bi, (label, t) in enumerate(blocks):
        bx, by = pad + bi * (bw + pad), banner_h + 14
        d.rounded_rectangle((_px(bx), _px(by), _px(bx + bw), _px(by + stats_h - 24)), radius=_px(10), fill=_ROW_A)
        _panel_title(d, bx + 14, by + 16, label)
        if not t:
            d.text((_px(bx + bw / 2), _px(by + 62)), "no graded guesses", font=_font(14), fill=_MUTED, anchor="mm")
            continue
        dpa = "-" if t.get("DPA") is None else f"{t['DPA']:.1f}"
        cells = [("PA", str(t["PA"]), _TEXT), ("DPA", dpa, _TEXT), None,
                 ("RV", _fmt(t["RV"], 2), _POS if t["RV"] > 0 else _NEG if t["RV"] < 0 else _TEXT),
                 ("RE24", _fmt(t["RE24"], 2), _POS if t["RE24"] > 0 else _NEG if t["RE24"] < 0 else _TEXT),
                 ("WPA", _fmt(t["WPA"], 1, "%"), _POS if t["WPA"] > 0 else _NEG if t["WPA"] < 0 else _TEXT)]
        cw = (bw - 28) / 3
        for ci, cell in enumerate(cells):
            if cell is None:
                continue
            lab, val, colr = cell
            cx, cy = bx + 14 + (ci % 3) * cw, by + 34 + (ci // 3) * 38
            d.text((_px(cx), _px(cy)), lab, font=_font(10, True), fill=_MUTED, anchor="lm")
            d.text((_px(cx), _px(cy + 16)), val, font=_font(18, True), fill=colr, anchor="lm")
        d.text((_px(bx + 14), _px(by + 112)), "AVG / OBP / SLG / OPS", font=_font(10, True), fill=_MUTED, anchor="lm")
        d.text((_px(bx + 14), _px(by + 128)),
               " / ".join(swing_game._f(t[k]) for k in ("AVG", "OBP", "SLG", "OPS")),
               font=_font(18, True), fill=_TEXT, anchor="lm")

    # visualizations
    vy = banner_h + stats_h
    pw = (W - pad * 4) / 3
    titles = (f"SWING WHEEL - LAST {len(rows)} (NEWEST OUTSIDE)", "RUNNING RV VS ACTUAL", "MISS DIRECTION (GUESS - PITCH)")
    for pi, t in enumerate(titles):
        px0 = pad + pi * (pw + pad)
        d.rounded_rectangle((_px(px0), _px(vy), _px(px0 + pw), _px(vy + viz_h - 14)), radius=_px(10), fill=_ROW_A)
        _panel_title(d, px0 + 14, vy + 16, t)
    _wheel(d, pad + pw / 2, vy + 128, 80, rows)
    d.ellipse((_px(pad + 16), _px(vy + viz_h - 33), _px(pad + 24), _px(vy + viz_h - 25)), fill=_BG, outline=_TEXT, width=_S)
    d.text((_px(pad + 30), _px(vy + viz_h - 29)), "pitch", font=_font(10), fill=_MUTED, anchor="lm")
    d.ellipse((_px(pad + 66), _px(vy + viz_h - 33), _px(pad + 74), _px(vy + viz_h - 25)), fill=_NEG)
    d.text((_px(pad + 80), _px(vy + viz_h - 29)), "guess", font=_font(10), fill=_MUTED, anchor="lm")
    _cumulative(d, pad * 2 + pw + 20, vy + 62, pw - 88, viz_h - 100, [r["rv"] for r in chron],
                [r.get("actual_rv") for r in chron])
    _miss_bars(d, pad * 3 + pw * 2 + 24, vy + 40, pw - 48, viz_h - 70, chron)

    # recent guesses
    ly = vy + viz_h
    d.text((_px(pad), _px(ly + 14)), "RECENT GUESSES", font=_font(12, True), fill=_MUTED, anchor="lm")
    img.paste(table, (0, _px(ly + label_h - 6)))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


# ------------------------------------------------------------- pace of play

_UMP_GRAY = (112, 116, 122)


def _mix(c: tuple[int, int, int], other: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(c[i] + (other[i] - c[i]) * t) for i in range(3))


def _apart(a: tuple[int, int, int], b: tuple[int, int, int]) -> tuple[int, int, int]:
    """b, lightened when it is too close to a to tell the two halves of a bar apart."""
    if sum(abs(a[i] - b[i]) for i in range(3)) < 90:
        return _mix(b, (255, 255, 255), 0.45)
    return b


def _rounded_fill(img: Image.Image, x0: float, y0: float, x1: float, y1: float, radius: float,
                  segs: list[tuple[float, float, tuple[int, int, int]]],
                  hatch: list[tuple[float, float, tuple[int, int, int]]] | None = None,
                  cross: list[tuple[float, float]] | None = None) -> None:
    """One rounded rectangle filled left to right by (from_x, to_x, colour) stretches, 1px background seams between.
    hatch: (from_x, to_x, colour) stretches that also get diagonal stripes, clipped to the same rounded shape.
    cross: (from_x, to_x) stretches that get fine light stripes leaning the other way (autos)."""
    box = (_px(x0), _px(y0), _px(x1), _px(y1))
    w, h = box[2] - box[0], box[3] - box[1]
    if w <= 0:
        return
    layer = Image.new("RGB", (w, h), _BG)
    ld = ImageDraw.Draw(layer)
    for i, (sx0, sx1, col) in enumerate(segs):
        ld.rectangle((_px(sx0) - box[0], 0, _px(sx1) - box[0], h), fill=col)
        if i and _px(sx1) - _px(sx0) > 2 * _S:   # a stretch no wider than its own seam would be painted over entirely
            ld.rectangle((_px(sx0) - box[0], 0, _px(sx0) - box[0] + _S - 1, h), fill=_BG)
    for hx0, hx1, col in hatch or []:
        lo, hi = max(_px(hx0) - box[0], 0), min(_px(hx1) - box[0], w)
        stripes = Image.new("L", (w, h), 0)
        sd = ImageDraw.Draw(stripes)
        for k in range(lo - h, hi, 6 * _S):             # 45 degree stripes, 6px apart
            sd.line((k, h, k + h, 0), fill=255, width=_S)
        if lo > 0:                                      # keep them inside this stretch
            sd.rectangle((0, 0, lo - 1, h), fill=0)
        if hi < w:
            sd.rectangle((hi, 0, w, h), fill=0)
        layer.paste(Image.new("RGB", (w, h), col), (0, 0), stripes)
    for cx0, cx1 in cross or []:
        lo, hi = max(_px(cx0) - box[0], 0), min(_px(cx1) - box[0], w)
        stripes = Image.new("L", (w, h), 0)
        sd = ImageDraw.Draw(stripes)
        for k in range(lo, hi + h, 4 * _S):             # fine stripes leaning left, translucent white
            sd.line((k, h, k - h, 0), fill=120, width=_S)
        if lo > 0:
            sd.rectangle((0, 0, lo - 1, h), fill=0)
        if hi < w:
            sd.rectangle((hi, 0, w, h), fill=0)
        layer.paste(Image.new("RGB", (w, h), (255, 255, 255)), (0, 0), stripes)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=_px(radius), fill=255)
    img.paste(layer, (box[0], box[1]), mask)


def _pace_bar(img: Image.Image, d: ImageDraw.ImageDraw, x: float, y: float, w: float, h: float,
              segs: list[tuple[float, tuple[int, int, int], str]]) -> None:
    """One rounded bar filled by (share, colour, "NAME 12%") segments, left to right. The label sits inside its
    segment when it fits, then just the %, otherwise the % hangs under the bar."""
    total = sum(max(f, 0.0) for f, _, _ in segs) or 1.0
    cx, spans = x, []
    for f, col, label in segs:
        sw = w * max(f, 0.0) / total
        if sw > 0:
            spans.append((cx, cx + sw, col, label))
        cx += sw
    _rounded_fill(img, x, y, x + w, y + h, h / 2.5, [(x0, x1, col) for x0, x1, col, _ in spans])
    font = _font(13, True)
    for x0, x1, col, label in spans:
        for text in (label, label.rsplit(" ", 1)[-1]):
            if d.textlength(text, font=font) / _S + 10 <= x1 - x0:
                d.text((_px((x0 + x1) / 2), _px(y + h / 2)), text, font=font, fill=_ink_on(col), anchor="mm")
                break
        else:
            d.text((_px((x0 + x1) / 2), _px(y + h + 2)), label.rsplit(" ", 1)[-1], font=_font(11, True),
                   fill=_MUTED, anchor="mt")


def render_pace(s: dict, title: str, subtitle: str, away: dict, home: dict, timeline: list[dict] | None = None,
                trend: list[tuple[str, str, float, float, float, str | None]] | None = None,
                trend_title: str = "TOTAL GAME TIME, PA/BF ADJ, BY GAME",
                scenarios: list[dict] | None = None) -> io.BytesIO:
    """Pace-of-play card. s is pace.summarize(); away / home are {"abbrev", "color"} (abbrev as the feed writes it).
    timeline is pace.half_innings(): when given, one row per inning (away bats left, home bats right) leads the card.
    trend (a season card) is one (left label, home-side name, away active, ump active, home active, home hex) per game or
    season, oldest first: each becomes a PA/BF-adjusted total-game-time bar at the very top, the home side in its own
    colour when given."""
    import pace
    W, pad, gutter, bar_h = 760, 20, 78, 26
    bar_x, bar_w = pad + gutter, W - 2 * pad - gutter
    a, h = away["abbrev"], home["abbrev"]
    a_col, h_col = away["color"], _apart(away["color"], home["color"])
    T = s["teams"]
    zero = {"raw": 0.0, "act": 0.0, "n": 0}
    ta = T.get(a) or {"bat": zero, "pitch": zero}
    th = T.get(h) or {"bat": zero, "pitch": zero}
    ump = {k: sum(u["review"][k] + u["relay"][k] for u in s["umps"].values()) for k in ("raw", "act")}

    def pct(v: float, whole: float) -> int:
        return round(100 * v / whole) if whole else 0

    # active time only; each panel's second row re-weights both teams to the same number of PAs / BFs (their average),
    # keeping each team's own per-PA / per-BF rate
    adj = pace.adjust_for_volume(s, a, h)
    ref_bat = (ta["bat"]["n"] + th["bat"]["n"]) / 2
    ref_pitch = (ta["pitch"]["n"] + th["pitch"]["n"]) / 2
    panels = [("TOTAL GAME TIME",
               [("Active", [(ta["bat"]["act"] + ta["pitch"]["act"], a_col, a), (ump["act"], _UMP_GRAY, "Ump"),
                            (th["bat"]["act"] + th["pitch"]["act"], h_col, h)]),
                ("PA/BF adj", [(adj[a]["act"], a_col, a), (ump["act"], _UMP_GRAY, "Ump"), (adj[h]["act"], h_col, h)])]),
              ("HITTING",
               [("Active", [(ta["bat"]["act"], a_col, a), (th["bat"]["act"], h_col, h)]),
                ("PA adj", [(ta["bat"]["avg_act"] * ref_bat, a_col, a), (th["bat"]["avg_act"] * ref_bat, h_col, h)])]),
              ("PITCHING",
               [("Active", [(ta["pitch"]["act"], a_col, a), (th["pitch"]["act"], h_col, h)]),
                ("BF adj", [(ta["pitch"]["avg_act"] * ref_pitch, a_col, a),
                            (th["pitch"]["avg_act"] * ref_pitch, h_col, h)])])]
    umps = sorted(s["umps"].items(), key=lambda kv: -kv[1]["review"]["raw"])

    row_h, row_gap = 15, 5
    trend_h, trend_gap = 20, 6
    tr_h = 22 + len(trend) * (trend_h + trend_gap) + 14 if trend else 0
    timeline = [b for b in timeline or [] if b["inning"] is not None] or None   # feeds without a scorebug carry no inning
    innings = sorted({b["inning"] for b in timeline}) if timeline else []
    tl_h = 22 + 18 + 18 + len(innings) * (row_h + row_gap) + 12 if timeline else 0
    H = 74 + tr_h + tl_h + len(panels) * (22 + 2 * (bar_h + 8) + 14) + 22 + 20 + 2 * 26 + 12 + 22 + len(umps) * 44 + 6 + 15 * 7 + 16 + (15 * (len(scenarios) + 1) + 6 if scenarios else 0)
    img = Image.new("RGB", (W * _S, H * _S), _BG)
    d = ImageDraw.Draw(img)
    d.text((_px(pad), _px(26)), title, font=_font(20, True), fill=_TEXT, anchor="lm")
    d.text((_px(pad), _px(50)), subtitle, font=_font(12), fill=_MUTED, anchor="lm")

    y = 74
    if trend:
        _panel_title(d, pad, y + 8, trend_title)
        y += 22
        for label, name, va, vu, vh, hx in trend:
            whole = va + vu + vh
            row_col = _apart(a_col, _hex(hx)) if hx else h_col
            d.text((_px(pad), _px(y + trend_h / 2)), label, font=_font(12), fill=_MUTED, anchor="lm")
            _pace_bar(img, d, bar_x, y, bar_w, trend_h,
                      [(va, a_col, f"{a} {pct(va, whole)}%"), (vu, _UMP_GRAY, f"{pct(vu, whole)}%"),
                       (vh, row_col, f"{name} {pct(vh, whole)}%")])
            y += trend_h + trend_gap
        y += 14
    if timeline:
        _panel_title(d, pad, y + 8, "INNING TIMELINE   width = active time")
        y += 22
        # legend: whose time each colour is
        lx = pad
        for col, text in ((a_col, a), (h_col, h), (_UMP_GRAY, "Ump")):
            d.rounded_rectangle((_px(lx), _px(y + 3), _px(lx + 12), _px(y + 13)), radius=_px(3), fill=col)
            d.text((_px(lx + 17), _px(y + 8)), text, font=_font(11), fill=_MUTED, anchor="lm")
            lx += 17 + int(d.textlength(text, font=_font(11)) / _S) + 18
        if s.get("open"):
            d.rounded_rectangle((_px(lx), _px(y + 3), _px(lx + 12), _px(y + 13)), radius=_px(3), outline=_MUTED, width=_S)
            d.text((_px(lx + 17), _px(y + 8)), "open (running now)", font=_font(11), fill=_MUTED, anchor="lm")
        if any(b.get("autos") for b in timeline):
            lx += 140 if s.get("open") else 0
            _rounded_fill(img, lx, y + 3, lx + 12, y + 13, 3, [(lx, lx + 12, _UMP_GRAY)], None, [(lx, lx + 12)])
            d.text((_px(lx + 17), _px(y + 8)), "auto", font=_font(11), fill=_MUTED, anchor="lm")
        gx, side_w = pad + 26, (W - 2 * pad - 26 - 10) / 2
        owner_col = {a: a_col, h: h_col, "": _UMP_GRAY}
        longest = max(b["act"] for b in timeline) or 1.0
        # scale key, right-aligned on the legend row: the smallest round duration that is at least ~30px wide
        unit = next((u for u in (60, 120, 300, 600, 900, 1800, 3600, 7200, 14400, 21600, 43200, 86400)
                    if side_w * u / longest >= 30), 86400)
        unit_w = side_w * unit / longest
        unit_txt = f"{unit // 3600}h" if unit >= 3600 else f"{unit // 60}m"
        tx = W - pad - d.textlength(unit_txt, font=_font(11)) / _S
        bx1, mid = tx - 6, y + 8
        d.text((_px(tx), _px(mid)), unit_txt, font=_font(11), fill=_MUTED, anchor="lm")
        d.line((_px(bx1 - unit_w), _px(mid), _px(bx1), _px(mid)), fill=_MUTED, width=_S)
        for ex in (bx1 - unit_w, bx1):
            d.line((_px(ex), _px(mid - 4), _px(ex), _px(mid + 4)), fill=_MUTED, width=_S)
        y += 18
        for cx, who in ((gx, a), (gx + side_w + 10, h)):
            d.text((_px(cx + 4), _px(y + 8)), f"{who} batting", font=_font(11), fill=_MUTED, anchor="lm")
        y += 18
        by = {(b["inning"], b["half"]): b for b in timeline}
        for inn in innings:
            d.text((_px(pad + 8), _px(y + row_h / 2)), str(inn), font=_font(11), fill=_MUTED, anchor="mm")
            for cx, half in ((gx, "top"), (gx + side_w + 10, "bottom")):
                b = by.get((inn, half))
                if not b:   # a half that hasn't been played stays blank
                    continue
                spans, hatch, sx = [], [], cx
                for kind, owner, sec in b["segs"]:
                    sw = side_w * sec / longest
                    if sw > 0:
                        col = owner_col.get(owner, _UMP_GRAY)
                        spans.append((sx, sx + sw, col))
                    if kind.startswith("open_") and sw > 0:
                        hatch.append((sx, sx + sw, _mix(col, (0, 0, 0), 0.35)))
                    sx += sw
                cross = [(cx + side_w * o0 / longest, cx + side_w * o1 / longest) for o0, o1, _w in b.get("autos", [])]
                _rounded_fill(img, cx, y, sx, y + row_h, row_h / 2.5, spans, hatch, cross)
            y += row_h + row_gap
        y += 12
    for name, rows in panels:
        _panel_title(d, pad, y + 8, name)
        y += 22
        for label, segs in rows:
            whole = sum(f for f, _, _ in segs)
            d.text((_px(pad), _px(y + bar_h / 2)), label, font=_font(12), fill=_MUTED, anchor="lm")
            _pace_bar(img, d, bar_x, y, bar_w, bar_h, [(f, c, f"{pct(f, whole)}%" if n == "Ump" else f"{n} {pct(f, whole)}%") for f, c, n in segs])
            y += bar_h + 8
        y += 14

    # per PA (hitting) and per BF (pitching): each cell "avg | median", active time
    _panel_title(d, pad, y + 8, "PER PA (HITTING) AND PER BF (PITCHING)   active, avg | median, autos")
    y += 22
    x_pa, x_bf, x0, cw = pad + 60, pad + 106, pad + 200, 230
    heads = (("Hitting", "bat"), ("Pitching", "pitch"))
    d.text((_px(x_pa), _px(y + 8)), "PA", font=_font(11), fill=_MUTED, anchor="lm")
    d.text((_px(x_bf), _px(y + 8)), "BF", font=_font(11), fill=_MUTED, anchor="lm")
    for ci, (label, _) in enumerate(heads):
        d.text((_px(x0 + ci * cw), _px(y + 8)), label, font=_font(11), fill=_MUTED, anchor="lm")
    y += 20
    for t, col in ((a, a_col), (h, h_col)):
        d.rectangle((_px(pad), _px(y), _px(W - pad), _px(y + 24)), fill=_ROW_A)
        d.rectangle((_px(pad), _px(y), _px(pad + 4), _px(y + 24)), fill=col)
        d.text((_px(pad + 12), _px(y + 12)), t, font=_font(13, True), fill=_TEXT, anchor="lm")
        for x_n, key in ((x_pa, "bat"), (x_bf, "pitch")):
            d.text((_px(x_n), _px(y + 12)), str(((T.get(t) or {}).get(key) or {}).get("n", 0)), font=_font(12),
                   fill=_TEXT, anchor="lm")
        for ci, (_, key) in enumerate(heads):
            st = (T.get(t) or {}).get(key)
            if st and st["n"]:
                txt = f"{pace.fmt_dur(st['avg_act'])} | {pace.fmt_dur(st['med_act'])}"
                d.text((_px(x0 + ci * cw), _px(y + 12)), txt, font=_font(12), fill=_TEXT, anchor="lm")
            n_auto = ((s.get("autos") or {}).get(t) or {}).get(key, 0)
            d.text((_px(x0 + ci * cw + 120), _px(y + 12)), f"{n_auto} auto", font=_font(12),
                   fill=_TEXT if n_auto else _MUTED, anchor="lm")
        y += 26
    y += 12

    _panel_title(d, pad, y + 8, "UMPIRE")
    y += 22
    for name, u in umps:
        r, rl = u["review"], u["relay"]
        d.text((_px(pad), _px(y + 9)), name, font=_font(13, True), fill=_TEXT, anchor="lm")
        d.text((_px(W - pad), _px(y + 9)),
               f"{pct(r['act'] + rl['act'], s['total_act'])}% of active game time", font=_font(12), fill=_MUTED, anchor="rm")
        d.text((_px(pad + 10), _px(y + 28)),
               f"swing → result: avg {pace.fmt_dur(r['avg_act'])} | median {pace.fmt_dur(r['med_act'])}     "
               f"relay (est.): {pace.fmt_dur(rl['act'])} total", font=_font(12), fill=_MUTED, anchor="lm")
        y += 44

    foot = ["Active = time weighted by when results usually get logged (Central time, smoothed S11-S13 history): busy hours count",
            "in full, the overnight lull ~10%. Adj rows: hitting takes ~2x longer than pitching, so each team's own per-PA and",
            "per-BF times are re-weighted to the same number of PAs and BFs (the two teams' average); ump time is unchanged.",
            "Ump bar = swing → result plus an estimated relay (their median turnaround, carved out of result → next ping);",
            "pitching is the rest of that gap."]
    y += 6
    for line in foot:
        d.text((_px(pad), _px(y + 6)), line, font=_font(10), fill=_MUTED, anchor="lm")
        y += 15
    if scenarios:
        # the judgement-call PAs, one per line: half + inning, who, the reason, and the active time given to each side
        y += 6
        f10 = _font(10)
        d.text((_px(pad), _px(y + 6)), "Judgement calls (conditional swings, corrections, no-ping results):", font=f10,
               fill=_MUTED, anchor="lm")
        y += 15
        for sc in scenarios:
            if sc["inning"] not in ("", None):
                tx, ty = pad + 4, y + 6
                tri = [(tx, ty + 3), (tx + 8, ty + 3), (tx + 4, ty - 3)] if sc["half"] == "top" else                       [(tx, ty - 3), (tx + 8, ty - 3), (tx + 4, ty + 3)]
                d.polygon([(_px(px), _px(py)) for px, py in tri], fill=_MUTED)
                d.text((_px(pad + 16), _px(y + 6)), str(sc["inning"]), font=f10, fill=_TEXT, anchor="lm")
            right = (f"{sc['tags']}   bat {pace.fmt_dur(sc['bat'])} | pit {pace.fmt_dur(sc['pitch'])} | "
                     f"ump {pace.fmt_dur(sc['ump'])}")
            d.text((_px(W - pad), _px(y + 6)), right, font=f10, fill=_MUTED, anchor="rm")
            room = W - 2 * pad - 30 - d.textlength(right, font=f10) / _S - 12
            who = f"{sc['batter']} vs {sc['pitcher']}" if sc["batter"] else f"{sc['pitcher']} pitching"
            while d.textlength(who, font=f10) / _S > room and len(who) > 4:
                who = who[:-2].rstrip() + "…"
            d.text((_px(pad + 30), _px(y + 6)), who, font=f10, fill=_TEXT, anchor="lm")
            y += 15

    img = img.crop((0, 0, W * _S, _px(y + 12)))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


# --------------------------------------------------------- draft tiebreak write-up

_STEP_NAME = {"head-to-head": "Head-to-head vs the tied teams", "division record": "Division record",
              "league record": "League record", "win % vs .500+": "Win % vs .500+ teams",
              "league run differential": "League run differential", "run differential": "Run differential (season)",
              "record vs other league": "Record vs other league", "unresolved (home run derby)": "Unresolved - home run derby"}


def _tie_panel(tie: dict, W: int = 760, pad: int = 16) -> Image.Image:
    """One tie, teams listed best first. Three or more teams get the head-to-head grid and the games behind it; two teams
    skip that (a 2x2 grid says nothing) and get just the games on one line when head-to-head was in play. Then each
    tiebreaker applied with every team's number and how it split them, and the resulting order."""
    order = list(tie["teams"])
    n = len(order)
    compact = n == 2
    cw, lw, rh = 46, 46, 20
    games = sorted(tie["games"], key=lambda g: (g["session"] or 0))
    h2h_used = any(e["label"] == "head-to-head" for e in tie["events"])

    def result_text(g: dict) -> str:
        away_won = g["away_score"] > g["home_score"]
        w, l = (g["away"], g["home"]) if away_won else (g["home"], g["away"])
        ws, ls = (g["away_score"], g["home_score"]) if away_won else (g["home_score"], g["away_score"])
        return f"S{g['session']}  {w} {ws} - {l} {ls}"

    gcols = 2 if len(games) > 7 else 1
    gl_rows = -(-len(games) // gcols) if games else 0
    top_h = 0 if compact else max((n + 1) * rh, 18 + gl_rows * 15 if games else 0)
    ev = tie["events"]
    gline = 18 if compact and h2h_used and games else 0
    H = 10 + 22 + 8 + (0 if compact else top_h + 14) + (len(ev) + 1) * rh + 8 + gline + 24 + 8
    img = Image.new("RGB", (W * _S, H * _S), _BG)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((_px(0), _px(0), _px(W - 1), _px(H - 1)), radius=_px(8), fill=_ROW_A)
    f12, f11, f10 = _font(12), _font(11), _font(10)
    d.text((_px(pad), _px(20)), tie["title"], font=_font(14, True), fill=_TEXT, anchor="lm")
    y = 40
    if not compact:
        # head-to-head grid, rows = this team's record against the column team
        for j, b in enumerate(order):
            d.text((_px(pad + lw + j * cw + cw / 2), _px(y + rh / 2)), b, font=f11, fill=_MUTED, anchor="mm")
        won = {}
        for g in games:
            w, l = (g["away"], g["home"]) if g["away_score"] > g["home_score"] else (g["home"], g["away"])
            won[(w, l)] = won.get((w, l), 0) + 1
        for i, a in enumerate(order):
            ry = y + (i + 1) * rh
            d.text((_px(pad), _px(ry + rh / 2)), a, font=_font(11, True), fill=_TEXT, anchor="lm")
            for j, b in enumerate(order):
                cx = pad + lw + j * cw
                if i == j:
                    d.rectangle((_px(cx + 2), _px(ry + 1), _px(cx + cw - 2), _px(ry + rh - 1)), fill=_ROW_B)
                    continue
                w_, l_ = won.get((a, b), 0), won.get((b, a), 0)
                txt = f"{w_}-{l_}" if w_ + l_ else "-"
                col = _POS if w_ > l_ else _NEG if w_ < l_ else _MUTED
                d.text((_px(cx + cw / 2), _px(ry + rh / 2)), txt, font=f11, fill=col, anchor="mm")
        # the games behind it, winner first
        gx0 = pad + lw + n * cw + 24
        colw = (W - pad - gx0) / gcols
        d.text((_px(gx0), _px(y + 6)), "Games between them", font=f10, fill=_MUTED, anchor="lm")
        for k, g in enumerate(games):
            col, row = divmod(k, gl_rows)
            d.text((_px(gx0 + col * colw), _px(y + 20 + row * 15 + 6)), result_text(g), font=f10, fill=_TEXT, anchor="lm")
        if not games:
            d.text((_px(gx0), _px(y + 26)), "no games played between them", font=f10, fill=_MUTED, anchor="lm")
        y += top_h + 14
    # the tiebreakers, in the order they were applied
    sw = 220
    d.text((_px(pad), _px(y + rh / 2)), "Tiebreaker", font=f10, fill=_MUTED, anchor="lm")
    for j, b in enumerate(order):
        d.text((_px(pad + sw + j * 50 + 25), _px(y + rh / 2)), b, font=f10, fill=_MUTED, anchor="mm")
    d.text((_px(pad + sw + n * 50 + 16), _px(y + rh / 2)), "Result", font=f10, fill=_MUTED, anchor="lm")
    for e in ev:
        y += rh
        sub = " (restarted for " + ", ".join(e["group"]) + ")" if len(e["group"]) < n else ""
        d.text((_px(pad), _px(y + rh / 2)), _STEP_NAME.get(e["label"], e["label"]) + sub, font=f10, fill=_TEXT, anchor="lm")
        # green = the best value at this step, red = the worst (neutral in between, or when nothing separated them)
        best = set(e["parts"][0]) if len(e["parts"]) > 1 else set()
        worst = set(e["parts"][-1]) if len(e["parts"]) > 1 else set()
        for j, b in enumerate(order):
            if b in e["vals"]:
                d.text((_px(pad + sw + j * 50 + 25), _px(y + rh / 2)), e["vals"][b], font=_font(10, b in best | worst),
                       fill=_POS if b in best else _NEG if b in worst else _TEXT, anchor="mm")
            else:
                d.text((_px(pad + sw + j * 50 + 25), _px(y + rh / 2)), "-", font=f10, fill=_OFF_STROKE, anchor="mm")
        d.text((_px(pad + sw + n * 50 + 16), _px(y + rh / 2)), " | ".join("=".join(p) for p in e["parts"]), font=f10,
               fill=_MUTED, anchor="lm")
    y += rh + 8
    if gline:
        d.text((_px(pad), _px(y + 8)), "Games: " + "   ".join(result_text(g) for g in games), font=f10, fill=_MUTED,
               anchor="lm")
        y += gline
    d.text((_px(pad), _px(y + 12)), "Order, best first: " + ", ".join(order), font=_font(12, True), fill=_TEXT, anchor="lm")
    return img


def render_draft_tiebreaks(ties: list[dict], title: str, max_page_h: int = 1500) -> list[io.BytesIO]:
    """The tiebreak write-up as one or more PNG pages (one panel per tie, stacked, a new page past max_page_h)."""
    W, gap, head = 760, 10, 74
    panels = [_tie_panel(t, W) for t in ties]
    pages: list[list[Image.Image]] = [[]]
    used = head
    for p in panels:
        h = p.height // _S
        if pages[-1] and used + h > max_page_h:
            pages.append([])
            used = head
        pages[-1].append(p)
        used += h + gap
    out = []
    for k, group in enumerate(pages):
        total = head + sum(p.height // _S + gap for p in group)
        img = Image.new("RGB", (W * _S, total * _S), _BG)
        d = ImageDraw.Draw(img)
        d.text((_px(16), _px(22)), title + (f" ({k + 1}/{len(pages)})" if len(pages) > 1 else ""), font=_font(16, True),
               fill=_TEXT, anchor="lm")
        d.text((_px(16), _px(42)), "Teams are listed best first. The draft takes the reverse order within each group.",
               font=_font(11), fill=_MUTED, anchor="lm")
        d.text((_px(16), _px(58)), "Tiebreaker table: green is the best value at that step, red the worst. Grid: green means "
               "that team won the series against the column team.", font=_font(11), fill=_MUTED, anchor="lm")
        y = head
        for p in group:
            img.paste(p, (0, _px(y)))
            y += p.height // _S + gap
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        out.append(buf)
    return out


def render_bracket(bracket: dict[str, list[dict]], title: str, subtitle: str = "", results: dict | None = None) -> io.BytesIO:
    """The playoff bracket: two leagues (first league left, second right) each with a wild card round (1v4, 2v3), a league
    championship round, and the ToOS between them. bracket maps a league name to its four teams in seed order, each
    {"seed", "abbrev", "record", "logo_path" or None}; the top team of a wild card game is the home team. results
    (draft_order.bracket_results) fills in the games already played: scores replace the records, losers dim, winners
    advance into the next round and the ToOS line."""
    res = results or {}
    W, H, bw, rh = 1120, 362, 180, 30
    xs = [16, 236, 470, 704, 924]            # wild card, LCR, ToOS, LCR, wild card; the ToOS box is centred between the LCR boxes
    img = Image.new("RGB", (W * _S, H * _S), _BG)
    d = ImageDraw.Draw(img)
    d.text((_px(W / 2), _px(20)), title, font=_font(16, True), fill=_TEXT, anchor="mm")
    if subtitle:
        d.text((_px(W / 2), _px(40)), subtitle, font=_font(11), fill=_MUTED, anchor="mm")
    logos: dict[str, Image.Image | None] = {}
    t_of = {t["abbrev"]: t for seeds in bracket.values() for t in seeds}

    def team_row(x: float, y: float, t: dict | None, label: str = "", home: bool = False, edge=_OFF_STROKE,
                 game: dict | None = None) -> None:
        d.rectangle((_px(x), _px(y), _px(x + bw), _px(y + rh)), fill=_ROW_B if home else _ROW_A, outline=edge)
        if t is None:
            d.text((_px(x + 10), _px(y + rh / 2)), label, font=_font(11), fill=_MUTED, anchor="lm")
            return
        won = None if not game else game["winner"] == t["abbrev"]
        ink = _MUTED if won is False else _TEXT
        d.text((_px(x + 14), _px(y + rh / 2)), str(t["seed"]), font=_font(11, True), fill=_MUTED, anchor="mm")
        path = t.get("logo_path")
        if path and path not in logos:
            logos[path] = Image.open(path).convert("RGBA")
        if path:
            sz = _px(rh - 6)
            lg = logos[path].copy()
            lg.thumbnail((sz, sz), Image.LANCZOS)
            if won is False:
                lg.putalpha(lg.getchannel("A").point(lambda a: a * 0.45))
            img.paste(lg, (_px(x + 26) + (sz - lg.width) // 2, _px(y + 3) + (sz - lg.height) // 2), lg)
        d.text((_px(x + 26 + rh), _px(y + rh / 2)), t["abbrev"], font=_font(12, True), fill=ink, anchor="lm")
        if game:
            d.text((_px(x + bw - 8), _px(y + rh / 2)), str(game["scores"].get(t["abbrev"], "")), font=_font(13, True),
                   fill=ink, anchor="rm")
        else:
            d.text((_px(x + bw - 8), _px(y + rh / 2)), t["record"], font=_font(10), fill=_MUTED, anchor="rm")

    ys = [112, 212]
    mid = (ys[0] + ys[1] + 2 * rh) / 2 - rh        # the LCR box sits between the two wild card games
    for k, label in enumerate(("Wild Card", "League Championship", "Trophy of Objective Superiority", "League Championship", "Wild Card")):
        d.text((_px(xs[k] + bw / 2), _px(94)), label, font=_font(10, True), fill=_MUTED, anchor="mm")
    leagues = list(bracket.items())
    for side, (name, seeds) in enumerate(leagues):
        wc_x, lcr_x = (xs[0], xs[1]) if side == 0 else (xs[4], xs[3])
        primary, accent = LEAGUE_COLORS.get(name, (_BG, _OFF_STROKE))
        wc_games = (res.get("wc") or {}).get(name) or [None, None]
        for (a, b), y, g in zip(((0, 3), (1, 2)), ys, wc_games):
            team_row(wc_x, y, seeds[a], home=True, edge=accent, game=g)
            team_row(wc_x, y + rh, seeds[b], edge=accent, game=g)
        # the LCR rows line up with the wild card game that feeds them: its winner, or "Winner 1 v 4" until it's played
        winners = (res.get("winners") or {}).get(name) or [None, None]
        lcr_game = (res.get("lcr") or {}).get(name)
        known = [t_of.get(w) for w in winners]
        for i, ((a, b), t) in enumerate(zip(((0, 3), (1, 2)), known)):
            home = bool(t and known[0] and known[1] and t["seed"] < known[1 - i]["seed"])
            team_row(lcr_x, mid + i * rh, t, f"Winner {seeds[a]['seed']} v {seeds[b]['seed']}", home=home, edge=accent,
                     game=lcr_game)
        # the league pill sits above the round names, centred between the wild card and LCR columns
        px, ly = (wc_x + lcr_x + bw) / 2, 68
        d.rounded_rectangle((_px(px - 44), _px(ly - 11), _px(px + 44), _px(ly + 11)), radius=_px(6), fill=primary,
                            outline=accent, width=_S)
        d.text((_px(px), _px(ly)), _LEAGUE_SHORT.get(name, name), font=_font(11, True), fill=_TEXT, anchor="mm")
        edge_from, edge_to = (wc_x + bw, lcr_x) if side == 0 else (wc_x, lcr_x + bw)
        # connectors: each wild card game's midline to the matching LCR row
        for y, ty in ((ys[0] + rh, mid + rh / 2), (ys[1] + rh, mid + rh + rh / 2)):
            jx = (edge_from + edge_to) / 2
            for seg in ((edge_from, y, jx, y), (jx, y, jx, ty), (jx, ty, edge_to, ty)):
                d.line([_px(seg[0]), _px(seg[1]), _px(seg[2]), _px(seg[3])], fill=_OFF_STROKE, width=_S * 2)
    # the ToOS: one line, since neither finalist (or their record) is known until the LCRs are played
    names = [n for n, _ in leagues]
    champs = [(res.get("champ") or {}).get(n) for n in names]
    toos = res.get("toos")
    side_txt = [c or f"{_LEAGUE_SHORT.get(n, n)} champion" for c, n in zip(champs, names)]
    if toos:
        line = f"{side_txt[0]} {toos['scores'].get(champs[0], '')} - {side_txt[1]} {toos['scores'].get(champs[1], '')}"
    else:
        line = f"{side_txt[0]}  vs  {side_txt[1]}"
    f = _font(12, bool(toos))
    tw = min(250, max(bw, d.textlength(line, font=f) / _S + 28))
    cx0 = xs[2] + bw / 2 - tw / 2
    ty = mid + rh / 2
    d.rectangle((_px(cx0), _px(ty), _px(cx0 + tw), _px(ty + rh)), fill=_ROW_A, outline=_OFF_STROKE)
    d.text((_px(xs[2] + bw / 2), _px(ty + rh / 2)), line, font=f, fill=_TEXT if (toos or any(champs)) else _MUTED, anchor="mm")
    if toos:
        d.text((_px(xs[2] + bw / 2), _px(ty + rh + 16)), f"ToOS champion: {toos['winner']}", font=_font(11, True),
               fill=_POS, anchor="mm")
    for ex, edge in ((xs[1] + bw, cx0), (xs[3], cx0 + tw)):
        y = mid + rh
        d.line([_px(ex), _px(y), _px(edge), _px(y)], fill=_OFF_STROKE, width=_S * 2)
    d.text((_px(16), _px(H - 22)), "Each round is one winner-take-all game. The top team of a game hosts: division winners in the Wild Card "
           "round, the highest remaining seed in the LCR,", font=_font(10), fill=_MUTED, anchor="lm")
    d.text((_px(16), _px(H - 8)), "the better record in the ToOS. Seeds 1-2 are division winners, 3-4 wild cards.", font=_font(10),
           fill=_MUTED, anchor="lm")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


# ------------------------------------------------------------- standings and wild card tables

_NAVY = (18, 28, 52)
_TEAL = (60, 150, 170)
_GREEN_A = (36, 66, 48)
_GREEN_B = (42, 76, 56)
_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
_LOGO_CACHE: dict[str, Image.Image] = {}
_LEAGUE_SHORT = {"GL": "Galactic", "LL": "Liberty"}
# (primary, secondary) per league: the primary fills table headers, the secondary is the rule beneath them
LEAGUE_COLORS = {"GL": (_hex("#351c75"), _hex("#d9d2e9")), "LL": (_hex("#741b47"), _hex("#ead1dc"))}


def team_info(teams: list[dict], result: dict) -> dict[str, dict]:
    """Per-team display data for the standings tables: name, W-L, run totals, a local logo path, the playoff seed label
    ("1 DW" .. "4 WC", "" if out) and whether a tiebreaker placed the team in its division or wild card race."""
    seeds = result.get("seeds", {})
    tied = {a for t in result.get("ties", []) if not t["what"].startswith("draft") for a in t["teams"]}
    out = {}
    for t in teams:
        a, logo = t["abbrev"], t.get("logo_url")
        path = os.path.join(_REPO_ROOT, "docs", logo) if logo and not logo.startswith("http") else None
        out[a] = {"name": t.get("full_team") or a, "w": t.get("wins") or 0, "l": t.get("losses") or 0,
                  "rs": t.get("runs_scored") or 0, "ra": t.get("runs_allowed") or 0,
                  "logo": path if path and os.path.isfile(path) else None,
                  "seed": f"{seeds[a]} {'DW' if seeds[a] <= 2 else 'WC'}" if a in seeds else "", "tie": a in tied}
    return out


def _gb(ref: dict, t: dict) -> str:
    """Games behind ref ("+n" when ahead, "-" when level); half games print as 1.5."""
    g = ((ref["w"] - t["w"]) + (t["l"] - ref["l"])) / 2
    return "-" if g == 0 else f"+{abs(g):g}" if g < 0 else f"{g:g}"


def _pct(t: dict) -> str:
    n = t["w"] + t["l"]
    return f"{t['w'] / n:.3f}".lstrip("0") if n else ".000"


def _standings_table(img: Image.Image, d: ImageDraw.ImageDraw, x: float, y: float, w: float, title: str,
                     heads: list[tuple[str, int]], rows: list[dict], chip: bool = False, hl: int = 0,
                     cut: int | None = None, colors: tuple = (_NAVY, _TEAL)) -> float:
    """One table: navy header (title + column labels), a teal rule, then alternating team rows. Each row is {"info",
    "chip", "cells" (one string per head)}; the first hl rows read green and a dashed red line follows row cut.
    Returns the y under the table."""
    rh = 30
    primary, accent = colors
    d.rectangle((_px(x), _px(y), _px(x + w), _px(y + rh)), fill=primary)
    d.text((_px(x + 10), _px(y + rh / 2)), title.upper(), font=_font(11, True), fill=_TEXT, anchor="lm")
    right = x + w
    xs = []
    for label, cw in reversed(heads):
        xs.append(right - 8)
        d.text((_px(right - 8), _px(y + rh / 2)), label, font=_font(10, True), fill=accent, anchor="rm")
        right -= cw
    xs.reverse()
    d.rectangle((_px(x), _px(y + rh), _px(x + w), _px(y + rh + 2)), fill=accent)
    y += rh + 2
    logo_x = x + (34 if chip else 8)
    name_x = logo_x + 30
    name_w = right - name_x - 6
    f = _font(12, True)
    for i, r in enumerate(rows):
        yy = y + i * rh
        fill = (_GREEN_A if i % 2 == 0 else _GREEN_B) if i < hl else (_ROW_A if i % 2 == 0 else _ROW_B)
        d.rectangle((_px(x), _px(yy), _px(x + w), _px(yy + rh)), fill=fill)
        if chip and r.get("chip"):
            d.text((_px(x + 18), _px(yy + rh / 2)), r["chip"], font=_font(9, True),
                   fill=_POS if r["chip"].endswith("DW") else _BASE_ON, anchor="mm")
        info = r["info"]
        if info["logo"]:
            if info["logo"] not in _LOGO_CACHE:
                _LOGO_CACHE[info["logo"]] = Image.open(info["logo"]).convert("RGBA")
            sz = _px(rh - 8)
            lg = _LOGO_CACHE[info["logo"]].copy()
            lg.thumbnail((sz, sz), Image.LANCZOS)
            img.paste(lg, (_px(logo_x) + (sz - lg.width) // 2, _px(yy + 4) + (sz - lg.height) // 2), lg)
        name, mark = info["name"], (" †" if info["tie"] else "")
        while d.textlength(name + mark, font=f) > _px(name_w) and len(name) > 4:
            name = name[:-2]
        d.text((_px(name_x), _px(yy + rh / 2)), name + mark, font=f, fill=_TEXT, anchor="lm")
        for cx, cell in zip(xs, r["cells"]):
            d.text((_px(cx), _px(yy + rh / 2)), cell, font=_font(12), fill=_TEXT, anchor="rm")
        if cut is not None and i == cut:
            ly = _px(yy + rh)
            for sx in range(_px(x), _px(x + w), _px(10)):
                d.line([sx, ly, min(sx + _px(6), _px(x + w)), ly], fill=_OUT_ON, width=_S * 2)
    return y + len(rows) * rh


def _finish(img: Image.Image) -> io.BytesIO:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def render_standings(layout: dict, info: dict[str, dict], league_names: dict[str, str], title: str) -> io.BytesIO:
    """The four division tables, first league on the left and second on the right, each team with its playoff seed."""
    cw, gap, pad = 560, 16, 16
    leagues = sorted({lg for lg, _, _ in layout["divisions"]})
    heads = [("W", 36), ("L", 36), ("PCT", 52), ("GB", 40), ("RS", 40), ("RA", 40), ("RD", 48)]
    H = 36 + 2 * (62 + 120) + 10 + 22
    img = Image.new("RGB", ((2 * cw + gap + 2 * pad) * _S, H * _S), _BG)
    d = ImageDraw.Draw(img)
    d.text((_px(pad), _px(18)), title, font=_font(16, True), fill=_TEXT, anchor="lm")
    for col, lg in enumerate(leagues):
        y = 36.0
        for lg2, div, ranked in layout["divisions"]:
            if lg2 != lg:
                continue
            lead = info[ranked[0]]
            rows = [{"info": info[a], "chip": info[a]["seed"], "cells": [
                str(info[a]["w"]), str(info[a]["l"]), _pct(info[a]), _gb(lead, info[a]), str(info[a]["rs"]),
                str(info[a]["ra"]), _fmt(info[a]["rs"] - info[a]["ra"], 0)]} for a in ranked]
            y = _standings_table(img, d, pad + col * (cw + gap), y, cw, f"{league_names.get(lg, lg)} · {div}", heads,
                                 rows, chip=True, colors=LEAGUE_COLORS.get(lg, (_NAVY, _TEAL))) + gap
    d.text((_px(pad), _px(H - 12)), "Seed: DW division winner, WC wild card.  † placed by a tiebreaker (see the tiebreak "
           "pages).", font=_font(10), fill=_MUTED, anchor="lm")
    return _finish(img)


def render_wildcard(layout: dict, info: dict[str, dict], league_names: dict[str, str], title: str) -> io.BytesIO:
    """The wild card race per league: every team that isn't leading a division, the top two highlighted with a dashed
    cut line under them. GB is measured from the last wild card spot ("+" for a team ahead of it)."""
    cw, gap, pad = 520, 16, 16
    leagues = sorted(layout["wildcard"])
    heads = [("W", 36), ("L", 36), ("PCT", 52), ("GB", 44), ("RD", 48)]
    n = max(len(v) for v in layout["wildcard"].values())
    H = 36 + 32 + 30 * n + 30
    img = Image.new("RGB", ((len(leagues) * cw + (len(leagues) - 1) * gap + 2 * pad) * _S, H * _S), _BG)
    d = ImageDraw.Draw(img)
    d.text((_px(pad), _px(18)), title, font=_font(16, True), fill=_TEXT, anchor="lm")
    for col, lg in enumerate(leagues):
        ranked = layout["wildcard"][lg]
        ref = info[ranked[1]]
        rows = [{"info": info[a], "cells": [str(info[a]["w"]), str(info[a]["l"]), _pct(info[a]), _gb(ref, info[a]),
                                            _fmt(info[a]["rs"] - info[a]["ra"], 0)]} for a in ranked]
        _standings_table(img, d, pad + col * (cw + gap), 36, cw, f"{league_names.get(lg, lg)} wild card race", heads, rows,
                         hl=2, cut=1, colors=LEAGUE_COLORS.get(lg, (_NAVY, _TEAL)))
    d.text((_px(pad), _px(H - 12)), "Top two (green) make the playoffs as seeds 3 and 4.  GB is measured from the last wild "
           "card spot; + means ahead of it.  † placed by a tiebreaker.", font=_font(10), fill=_MUTED, anchor="lm")
    return _finish(img)


def render_draft_by_team(rows: list[dict], info: dict[str, dict], title: str) -> io.BytesIO:
    """The draft order regrouped by the team holding each pick: one card per team (four across), ordered by each team's
    first pick, listing round.pick, overall number and, for an acquired pick, whose slot it is. rows:
    draft_order.compute_draft_order's; info: team_info()."""
    held: dict[str, list[dict]] = {}
    for r in sorted(rows, key=lambda r: r["overall"]):
        held.setdefault(r["team"], []).append(r)
    teams = list(held) + sorted(set(info) - set(held))      # a team that traded every pick away still gets a card
    cols, cw, gap, pad, head, lh = 4, 270, 10, 12, 34, 20
    lines = [teams[i:i + cols] for i in range(0, len(teams), cols)]
    heights = [head + 8 + lh * max(max(len(held.get(a, [])) for a in line), 1) for line in lines]
    H = 40 + sum(h + gap for h in heights) + 18
    img = Image.new("RGB", ((cols * cw + (cols - 1) * gap + 2 * pad) * _S, H * _S), _BG)
    d = ImageDraw.Draw(img)
    d.text((_px(pad), _px(20)), title, font=_font(16, True), fill=_TEXT, anchor="lm")
    conditional = (242, 201, 76)                            # amber, as in the draft order table
    y = 40
    for line, h in zip(lines, heights):
        for col, a in enumerate(line):
            x = pad + col * (cw + gap)
            picks, team = held.get(a, []), info[a]
            d.rectangle((_px(x), _px(y), _px(x + cw), _px(y + h)), fill=_ROW_A)
            d.rectangle((_px(x), _px(y), _px(x + cw), _px(y + head)), fill=_NAVY)
            d.rectangle((_px(x), _px(y + head), _px(x + cw), _px(y + head + 2)), fill=_TEAL)
            if team["logo"]:
                sz = _px(head - 8)
                lg = Image.open(team["logo"]).convert("RGBA")
                lg.thumbnail((sz, sz), Image.LANCZOS)
                img.paste(lg, (_px(x + 6) + (sz - lg.width) // 2, _px(y + 4) + (sz - lg.height) // 2), lg)
            count = f"{len(picks)} pick{'' if len(picks) == 1 else 's'}"
            d.text((_px(x + cw - 8), _px(y + head / 2)), count, font=_font(10), fill=_MUTED, anchor="rm")
            name, f = team["name"], _font(12, True)
            while d.textlength(name, font=f) > _px(cw - 36 - 56) and len(name) > 4:
                name = name[:-2]
            d.text((_px(x + 36), _px(y + head / 2)), name, font=f, fill=_TEXT, anchor="lm")
            if not picks:
                d.text((_px(x + 10), _px(y + head + 16)), "No picks", font=_font(11), fill=_MUTED, anchor="lm")
            for i, r in enumerate(picks):
                yy = y + head + 6 + i * lh + lh / 2
                own = r["original_team"] == a
                ink = conditional if r.get("conditional") else _TEXT
                d.text((_px(x + 10), _px(yy)), f"Rd {r['round']}", font=_font(11), fill=_MUTED, anchor="lm")
                d.text((_px(x + 52), _px(yy)), f"{r['round']}.{r['pick']:02d}", font=_font(12, True), fill=ink, anchor="lm")
                d.text((_px(x + 106), _px(yy)), f"#{r['overall']}", font=_font(12), fill=ink, anchor="lm")
                if not own:
                    via = f"from {r['original_team']}" + (" (conditional)" if r.get("conditional") else "")
                    d.text((_px(x + cw - 8), _px(yy)), via, font=_font(10), fill=conditional if r.get("conditional") else _BASE_ON,
                           anchor="rm")
        y += h + gap
    d.text((_px(pad), _px(H - 10)), "Teams in order of their first pick. Round.pick, then overall. Blue: acquired by trade; "
           "amber: conditional.", font=_font(10), fill=_MUTED, anchor="lm")
    return _finish(img)
