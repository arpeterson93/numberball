"""Where a game stands after N hours of a session, and how long a game takes to reach each out, from the same wait data as pace_timer_proposal.py
(tools/probe_output/pace_league/pa_detail.csv, S11-S13: 226 games from 12 stadium channels as of 2026-12-04). Writes tools/pace_checkpoints/checkpoints.json and the committed copy the
site's pace page reads, docs/data/pace_checkpoints.json (mlngameday.com/tools/pace). After adding games to pa_detail.csv, rerun this and commit
that file.

  python -I tools/pace_checkpoints.py

Progress is outs recorded: (inning - 1) * 6 + (3 in the bottom) + outs. Innings completed = outs / 6, so 0.5 is the top of the 1st done. The
state before a PA begins when its ping goes up, so a game "reaches" N outs at the ping of the first PA that starts with N or more outs recorded.
A session starts at the earliest ping of any of its games in the data (all but a few start about 11 AM Central). The live site only has result
timestamps, so the file also carries startLag: the median hours from a session's first ping to its first result, which the page subtracts
from the live session's first result to put live games on the same clock.
"""
from __future__ import annotations

import json
import os

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QS = (10, 25, 50, 75, 90)
FINAL = 1000   # sort key of a finished game, past every out count
END_GAP_H = 48  # a sheet end this far past the last timed result is trusted; further is treated as a bad stamp


def label(o: int) -> str:
    """The state with o outs recorded: "Top 3, 1 out"."""
    return f"{'Top' if o % 6 < 3 else 'Bot'} {o // 6 + 1}, {o % 3} out"


def load() -> tuple[list[dict], float]:
    d = pd.read_csv(os.path.join(ROOT, "tools", "probe_output", "pace_league", "pa_detail.csv"), parse_dates=["ping_central", "swing_central", "result_central"])
    d["sess"] = d.game_code.astype(str).str[:4]
    d = d.sort_values(["game_code", "pa_seq"])
    d["ping_central"] = d.ping_central.fillna(d.groupby("game_code").result_central.shift(1))
    d = d.dropna(subset=["ping_central"])
    start = d.groupby("sess").ping_central.min()
    # a few games' last PAs never made it into the channel dumps (the game ends 2-11h after its last timed result on the sheet): end those
    # at the sheet's last play timestamp, a result time like result_central, unless it is a bad stamp more than END_GAP_H later
    gc = pd.read_csv(os.path.join(ROOT, "tools", "probe_output", "pace_league", "games.csv"), dtype={"game_code": str})
    sheet_end = pd.to_datetime(gc.set_index("game_code").last_play, utc=True).dt.tz_convert("America/Chicago").dt.tz_localize(None)
    start_lag = float(((d.groupby("sess").result_central.min() - start).dt.total_seconds() / 3600).median())
    games = []
    n_ext = 0
    for code, g in d.groupby("game_code"):
        s0 = start[g.sess.iloc[0]]
        end = g.result_central.max()
        se = sheet_end.get(str(code))
        if se is not None and pd.notna(se) and end < se <= end + pd.Timedelta(hours=END_GAP_H):
            end, n_ext = se, n_ext + 1
        outs = (g.inning - 1) * 6 + (g.half == "bottom") * 3 + g.outs
        games.append({"id": str(code), "sess": g.sess.iloc[0], "pa": len(g),
                      "t": ((g.ping_central - s0).dt.total_seconds() / 3600).tolist(), "o": outs.astype(int).tolist(),
                      "end": float((end - s0).total_seconds() / 3600), "start_off": float((g.ping_central.min() - s0).total_seconds() / 3600),
                      "season": int(g.season.iloc[0]), "session": int(str(code)[2:4]), "away": g.batting_team.iloc[0], "home": g.fielding_team.iloc[0]})   # the first PA is the away team's
    print(n_ext, "games end at the sheet's last play, after their last timed result")
    return games, start_lag


def state_at(g: dict, t: float) -> int:
    """Outs recorded at hour t, FINAL once the game is over."""
    if t >= g["end"]:
        return FINAL
    i = int(np.searchsorted(g["t"], t, side="right")) - 1
    return 0 if i < 0 else g["o"][i]


def reach(g: dict, o: int) -> float:
    """Hour the game has o outs recorded (o == FINAL: its last result)."""
    if o == FINAL:
        return g["end"]
    for t, x in zip(g["t"], g["o"]):
        if x >= o:
            return t
    return g["end"]


def main() -> int:
    games, start_lag = load()
    print(len(games), "games,", len({g["sess"] for g in games}), "sessions; median end", np.median([g["end"] for g in games]), "h; max", max(g["end"] for g in games))
    print("start offsets > 1h:", sum(g["start_off"] > 1 for g in games))
    hours = list(range(12, 337, 12))
    at = []
    for t in hours:
        keys = np.array([state_at(g, t) for g in games])
        q = {str(p): int(np.percentile(keys, p, method="lower")) for p in QS}
        at.append({"h": t, "done": float((keys == FINAL).mean()), "q": q, "n_started": int((keys > 0).sum()),
                   "hist": np.bincount(np.minimum(np.where(keys == FINAL, 37, keys), 37), minlength=38).tolist()})
    checkpoints = list(range(3, 37, 3)) + [FINAL]
    outs_tbl = []
    for o in range(1, 37):
        ts = np.array([reach(g, o) for g in games])
        outs_tbl.append({"o": o, "q": {str(p): float(np.percentile(ts, p)) for p in QS}, "mean": float(ts.mean())})
    fin = np.array([g["end"] for g in games])
    outs_tbl.append({"o": FINAL, "q": {str(p): float(np.percentile(fin, p)) for p in QS}, "mean": float(fin.mean())})
    # remaining hours from each out count, per game, for the lookup (the whole curve so the page can read any (hour, out) pair)
    # one row per game: the hour it reached 1..36 outs recorded, then the hour it ended (the page reads every checkpoint off this matrix)
    matrix = [[round(reach(g, o), 1) for o in range(1, 37)] + [round(g["end"], 1)] for g in games]
    out = {"n": len(games), "sessions": len({g["sess"] for g in games}), "startLag": round(start_lag, 2), "g": matrix, "off": [round(g["start_off"], 1) for g in games],
           "meta": [{"id": g["id"], "s": g["season"], "n": g["session"], "away": g["away"], "home": g["home"]} for g in games]}
    os.makedirs(os.path.join(ROOT, "tools", "pace_checkpoints"), exist_ok=True)
    for path in (os.path.join(ROOT, "tools", "pace_checkpoints", "checkpoints.json"), os.path.join(ROOT, "docs", "data", "pace_checkpoints.json")):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, separators=(",", ":"))
    print("start lag (first ping to first result, median over sessions):", round(start_lag, 2), "h")
    for r in at:
        if r["h"] % 24 == 0 and r["h"] <= 288:
            print(f"{r['h']:4}h done {r['done']:.0%}  " + "  ".join(f"p{p} {label(v) if v != FINAL else 'Final'}" for p, v in r["q"].items()))
    for o in (3, 6, 12, 18, 24, 30, 36):
        r = outs_tbl[o - 1]
        print(f"{label(o):14} " + "  ".join(f"p{p} {r['q'][str(p)]:.0f}h" for p in QS))
    print("final", {p: round(outs_tbl[-1]["q"][str(p)]) for p in QS})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
