"""Baseline for the session pace page (mlngameday.com/tools/pace): for every finished regular-season game from S11 on, the hour of the
session it reached each out count, and the plate appearances it had by then. Reads the site's own play data and writes
docs/data/pace_checkpoints.json. The site build runs it after key_moments_build.py, so each session joins the baseline once its games end.

  python -I tools/pace_checkpoints.py                 # reads docs/data (archive seasons in docs/data/sNN/, the current season at the top)
  python -I tools/pace_checkpoints.py --data DIR      # the same layout somewhere else (e.g. a local copy of the live site's data)
  python -I tools/pace_checkpoints.py --out FILE      # write somewhere other than <data>/pace_checkpoints.json

Clock: play timestamps (Central, to the minute) mark when a result was posted. A session starts at the earliest play timestamp of any of
its games, and a game reaches N outs recorded at the earliest timestamp among its plays that leave N or more outs recorded (so one late
stamp can't hold it back). Outs recorded = (inning - 1) * 6 + (3 in the bottom) + outs after the play. A game ends at its last play.
Extra-inning games also list the hour they reached each out count past 36 ("x"), for the page's extra-innings view.
For the finish odds each game also lists "last", the highest out count it kept playing after reaching (under 33 means the bottom of the 6th
was never needed), and "mg", the home lead (clipped to +/-MARGIN) when it reached each of 1..32 outs.
Plate appearances are plays other than steals, caught stealing, balks, catcher autos and blank results.
Seasons 11 and later only (earlier plays have no timestamps); postseason sessions are left out (their scheduling differs).
The Discord stadium-thread version of this baseline (ping times) is in git history; tools/pace_league.py still builds its input.
"""
from __future__ import annotations

import json
import os
import re
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIRST_SEASON = 11
MARGIN = 4   # score margins past this are one bucket
NON_PA = re.compile(r"^(SB\d|CS\d|Balk|None|cAuto)$")


def load_season(folder: str) -> tuple[dict, pd.DataFrame] | None:
    """(meta, plays) for one season's folder, or None when it has no meta.json."""
    mp = os.path.join(folder, "meta.json")
    if not os.path.exists(mp):
        return None
    with open(mp, encoding="utf-8") as f:
        meta = json.load(f)
    rows = []
    for name in sorted(os.listdir(folder)):
        if re.fullmatch(r"plays_\d+\.json", name):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                for p in json.load(f):
                    rows.append({k: p.get(k) for k in ("play_num", "game_code", "timestamp", "inning", "half", "outs_after", "result", "runs")})
    return meta, pd.DataFrame(rows)


def season_folders(data: str) -> list[str]:
    """The current season (data itself) plus every archive season folder from FIRST_SEASON on."""
    out = [data]
    for name in sorted(os.listdir(data)):
        m = re.fullmatch(r"s(\d+)", name)
        if m and int(m.group(1)) >= FIRST_SEASON:
            out.append(os.path.join(data, name))
    return out


def build(data: str) -> dict:
    games, seen = [], set()
    for folder in season_folders(data):
        got = load_season(folder)
        if not got:
            continue
        meta, d = got
        season = int(meta.get("season") or 0)
        if season < FIRST_SEASON or d.empty or season in seen:
            continue
        seen.add(season)
        post = {int(s) for s in meta.get("post_sessions") or []}
        final = {str(g["game_code"]): g for s, gs in (meta.get("games") or {}).items() if int(s) not in post
                 for g in gs if g.get("game_code") and g.get("is_game_final")}
        d = d.dropna(subset=["timestamp"]).copy()
        d["game_code"] = d.game_code.astype(str)
        d["sess"] = d.game_code.str[2:4].astype(int)
        d["t"] = pd.to_datetime(d.timestamp).dt.tz_localize("America/Chicago", ambiguous="NaT", nonexistent="shift_forward").dt.tz_convert("UTC")
        d = d.dropna(subset=["t"])                 # a play stamped in the repeated fall-back hour can't be placed; skip it
        d["oa"] = (d.inning.astype(int) - 1) * 6 + (d.half == "bottom") * 3 + d.outs_after.fillna(0).astype(int)
        d["pa"] = ~d.result.astype(str).str.match(NON_PA)
        d = d.sort_values(["game_code", "play_num"])
        start = d.groupby("sess").t.min()          # every game in the session counts, finished or not
        for code, g in d.groupby("game_code"):
            if code not in final:
                continue
            s0 = start[g.sess.iloc[0]]
            h = ((g.t - s0).dt.total_seconds() / 3600).to_numpy()
            oa, pa = g.oa.to_numpy(), np.cumsum(g.pa.to_numpy())
            first_at = np.minimum.accumulate(h[::-1])[::-1]     # earliest stamp from each play on
            reach, pas = [], []
            for o in range(1, 37):
                hit = np.nonzero(oa >= o)[0]
                if len(hit):
                    reach.append(round(float(first_at[hit[0]]), 2))
                    pas.append(int(pa[hit[0]]))
                else:                                         # ended short of o outs (walk-off, deadline): it is over
                    reach.append(round(float(h.max()), 2))
                    pas.append(int(pa[-1]))
            last = max((o for o in range(1, int(oa.max()) + 1) if np.argmax(oa >= o) < len(oa) - 1), default=0)
            lead = np.cumsum(np.where(g.half == "bottom", 1, -1) * g.runs.fillna(0).astype(int).to_numpy())     # home minus away after each play
            mg = [int(np.clip(lead[np.argmax(oa >= o)] if (oa >= o).any() else lead[-1], -MARGIN, MARGIN)) for o in range(1, 33)]
            extra = [round(float(first_at[np.nonzero(oa >= o)[0][0]]), 2) for o in range(37, int(oa.max()) + 1)]   # extra-inning outs it reached
            m = final[code]
            games.append({"id": code, "s": season, "n": int(g.sess.iloc[0]), "away": m.get("away_team_abbr"), "home": m.get("home_team_abbr"),
                          "g": reach + [round(float(h.max()), 2)], "p": pas + [int(pa[-1])], "off": round(float(h.min()), 2), "x": extra,
                          "last": last, "mg": mg})
    games.sort(key=lambda x: x["id"])
    return {"n": len(games), "sessions": len({(x["s"], x["n"]) for x in games}), "seasons": sorted(seen),
            "g": [x["g"] for x in games], "p": [x["p"] for x in games], "off": [x["off"] for x in games],
            "last": [x["last"] for x in games], "mg": [x["mg"] for x in games],
            "x": [[i, x["x"]] for i, x in enumerate(games) if x["x"]],      # [game index, hours it reached 37, 38, ... outs recorded]
            "meta": [{k: x[k] for k in ("id", "s", "n", "away", "home")} for x in games]}


def main() -> int:
    argv = sys.argv[1:]
    data = argv[argv.index("--data") + 1] if "--data" in argv else os.path.join(ROOT, "docs", "data")
    out_path = argv[argv.index("--out") + 1] if "--out" in argv else os.path.join(data, "pace_checkpoints.json")
    out = build(data)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))
    ends = np.array([g[36] for g in out["g"]]) if out["g"] else np.zeros(1)
    print(f"pace baseline: {out['n']} games, {out['sessions']} sessions, seasons {out['seasons']}; finish p10/p50/p90 "
          f"{np.percentile(ends, [10, 50, 90]).round(0).tolist()} h -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
