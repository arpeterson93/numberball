"""The batted ball of a play as the Gameday animation draws it: launch angle, exit velocity, distance, spray zone, whether a home run clears the
fence. A port of the table-driven part of flightParams (docs/js/app.js), which is deterministic from the play's own result, pitch, swing, diff and
batter hand plus meta.flight (the real-Statcast station tables). The physics integrator is not needed: the distance the animation draws is the
station's own real distance, capped for balls in play at 367 ft (the 375 ft fence less the 8 ft field margin, the field boundary everywhere in fair
territory). tools/flight_parity_test.py runs the real flightParams in quickjs against this over every play on disk.

  flight_summary(play, tables) -> {"la", "ev", "dist", "off", "zone", "over"} or None (no batted ball: strikeout, walk, steal, no pitch / swing)
"""
from __future__ import annotations

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trajectory_reference as traj  # noqa: E402  (the drag + lift integrator, in step with docs/js/trajectory.js)

FENCE_FT = 375          # app.js FENCE_DEPTH_FT
FIELD_MARGIN_FT = 8     # app.js FIELD_BOUNDARY_MARGIN_FT; the boundary is the fence at every fair bearing
# app.js SPRAY_BUCKETS: degrees off dead center (negative = 3rd base side), inclusive bounds
SPRAY_BUCKETS = (("3B_LINE", -45.0, -34.5), ("LF", -34.5, -19.5), ("LF_GAP", -19.5, -7.5), ("CF", -7.5, 7.5),
                 ("RF_GAP", 7.5, 19.5), ("RF", 19.5, 34.5), ("1B_LINE", 34.5, 45.0))


CAUGHT_IN_AIR = ("fly_ball", "pop_up", "line_drive")   # app.js: a ball caught in the air may land foul, so it is not rotated back into fair territory
# app.js BOUNDARY_TABLE (degrees off dead center -> feet), smoothed the way buildSmoothedSamples does; inside 45 degrees the boundary is the fence
BOUNDARY_TABLE = ((46, 355), (48, 315), (50, 270), (52, 235), (55, 180), (58, 130), (66, 80), (74, 60), (80, 50), (95, 40), (115, 37), (140, 35),
                  (165, 35), (180, 35))
STEP, HALF = 3, 3


def _table_lookup(off_abs: float) -> float:
    if off_abs <= 45:
        return FENCE_FT
    if off_abs <= BOUNDARY_TABLE[0][0]:
        return FENCE_FT + (BOUNDARY_TABLE[0][1] - FENCE_FT) * (off_abs - 45) / (BOUNDARY_TABLE[0][0] - 45)
    for (a0, r0), (a1, r1) in zip(BOUNDARY_TABLE, BOUNDARY_TABLE[1:]):
        if a0 <= off_abs <= a1:
            return r0 + (r1 - r0) * (off_abs - a0) / (a1 - a0)
    return BOUNDARY_TABLE[-1][1]


def _smoothed() -> list[float]:
    raw = [_table_lookup(i * STEP) for i in range(180 // STEP + 1)]
    kernels = []
    for h in range(HALF + 1):
        row = [1.0]
        for k in range(1, 2 * h + 1):
            row.append(row[k - 1] * (2 * h - k + 1) / k)
        kernels.append(row)
    pin = 45 // STEP + 1
    out = raw[:]
    for i in range(pin, len(raw)):
        half = min(HALF, i - pin)
        w = kernels[half]
        acc = sum(raw[min(i + k, len(raw) - 1)] * w[k + half] for k in range(-half, half + 1))
        out[i] = acc / sum(w)
    return out


_SMOOTH = _smoothed()


def _boundary(offset: float) -> float:
    pos = min(180.0, abs(offset)) / STEP
    i0 = int(pos)
    i1 = min(i0 + 1, len(_SMOOTH) - 1)
    return _SMOOTH[i0] + (_SMOOTH[i1] - _SMOOTH[i0]) * (pos - i0)


def _signed_circ(a: float, b: float, mod: int) -> float:
    d = b - a
    if d > mod / 2:
        d -= mod
    elif d < -mod / 2:
        d += mod
    return d


def _zone(offset: float) -> str | None:
    for name, lo, hi in SPRAY_BUCKETS:
        if lo <= offset <= hi:
            return name
    return None


def _stations_lookup(stations: list[dict], q: float) -> dict:
    """app.js stationsLookup: the station row at q (0 hardest to 1), interpolated between the two around it."""
    first, last = stations[0], stations[-1]
    if q <= first["q"]:
        return first
    if q >= last["q"]:
        return last
    for a, b in zip(stations, stations[1:]):
        if a["q"] <= q <= b["q"]:
            t = (q - a["q"]) / (b["q"] - a["q"]) if b["q"] - a["q"] > 0 else 0
            return {k: a[k] + (b[k] - a[k]) * t for k in ("laTopped", "evTopped", "distTopped", "laUppercut", "evUppercut", "distUppercut")}
    return last


def flight_for_play(play: dict, tables: dict | None) -> dict | None:
    """The compact form stored on a play in the site data: {"la", "ev", "dist", "zone", "over"} (degrees, mph, feet), None when there is no batted ball."""
    s = flight_summary(play, tables)
    return None if s is None else {k: s[k] for k in ("la", "ev", "dist", "zone", "over")}


def flight_summary(play: dict, tables: dict | None) -> dict | None:
    result = play.get("result")
    if not tables or result in (tables.get("excluded") or []):
        return None
    pitch, swing = play.get("pitch"), play.get("swing")
    band = (tables.get("bands") or {}).get(result)
    if pitch is None or swing is None or not band or not band.get("stations"):
        return None
    bucket = _signed_circ(pitch % 10, swing % 10, 10)
    diff = play.get("diff")
    q = 0 if diff is None else 1 - min(1, max(0, (diff - band["lo"]) / (band["hi"] - band["lo"])))
    on_top = _signed_circ(pitch, swing, 1000) > 0
    hand = play.get("batter_hand") if play.get("batter_hand") in ("L", "R") else "R"
    frac = bucket / 5
    angle = 45 - frac * 40 if hand == "L" else 45 + frac * 40
    zone = _zone(angle - 45)
    rows = (band.get("stationsBySpray") or {}).get(zone) or band["stations"]
    st = _stations_lookup(rows, q)
    la, ev, target = ((st["laTopped"], st["evTopped"], st["distTopped"]) if on_top else (st["laUppercut"], st["evUppercut"], st["distUppercut"]))
    is_hr = result == "HR"
    cap = FENCE_FT - FIELD_MARGIN_FT   # fair territory: the boundary is the fence
    if not is_hr and band.get("archetype") in CAUGHT_IN_AIR and (abs(angle - 45) >= 24 or la >= 60):
        sim = traj.simulate(ev, la, angle - 45, hand)   # sidespin can carry a fly ball past the line: it is capped at the foul-territory boundary
        if sim:
            cap = _boundary(math.degrees(math.atan2(sim["x"], sim["y"]))) - FIELD_MARGIN_FT
    dist = target if is_hr else min(target, FENCE_FT, cap)
    return {"la": round(la, 1), "ev": round(ev, 1), "dist": round(dist), "off": round(angle - 45, 1), "zone": zone, "over": bool(is_hr and dist > FENCE_FT),
            "_exact": {"la": la, "ev": ev, "dist": dist, "angle": angle}}
