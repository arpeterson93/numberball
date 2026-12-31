"""All-Star teams (docs/data/all_star.json), read by /allstar.

Who was picked, from docs/data/season_awards.json (the awards sheet): for every season and league, the starters, reserves and
(championship game) replacements, each with their listed position, team, season WAR (docs/data/war.json, MLN Reference) and
season stat line (docs/data/career/totals.json). Hitters carry hitter WAR, pitchers (P / SP / RP) pitcher WAR.

Output: {"updated", "seasons": {"12": {"teams": {code: {n, l, p, s}}, "lg": {"GL": {"starter": [row...], "reserve": [...], "replacement": [...]}, "LL": {...}}}}}
  row = {id, n (name), l (last name), tm, pos, war, side ("b"|"p"), st ({raw season counts}), sp (1 for a starter, pitchers only)}
Rows are sorted by WAR, best first. Run after war_build.py and career_build.py. A missing input skips the build (CI stays green).
"""
import json
import os
import sys

D = os.path.join("docs", "data")
OUT = os.path.join(D, "all_star.json")
BAT_KEYS = ["pa", "ab", "h", "2b", "3b", "hr", "rbi", "bb", "sf", "sb", "r", "k"]
PIT_KEYS = ["outs", "er", "h", "bb", "k", "w", "l", "sv", "dp", "hd"]
PITCH = ("P", "SP", "RP")


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    awards = load(os.path.join(D, "season_awards.json"))
    war = load(os.path.join(D, "war.json"))
    tot = load(os.path.join(D, "career", "totals.json"))["players"]
    live_meta = load(os.path.join(D, "meta.json"))
    live = int(live_meta["season"])
    picks = {}   # season -> [(pid, league, pos, role)]
    for pid, rows in awards.items():
        for r in rows:
            if r[1] == "all_star":
                picks.setdefault(int(r[0]), []).append((pid, r[2], r[4], r[5]))
    seasons = {}
    for s in sorted(picks):
        sdir = D if s == live else os.path.join(D, "s%02d" % s)
        if not os.path.exists(os.path.join(sdir, "players.json")):
            continue
        roster = {str(p["id"]): p for p in load(os.path.join(sdir, "players.json"))}
        meta = live_meta if s == live else load(os.path.join(sdir, "meta.json"))
        teams = {c: {"n": t.get("name") or c, "l": t.get("logo_url") or "", "p": t.get("primary_hex") or "", "s": t.get("secondary_hex") or ""}
                 for c, t in (meta.get("teams") or {}).items()}
        w = war["seasons"].get(str(s), {"h": {}, "p": {}})
        lg = {}
        used = set()
        for pid, league, pos, role in picks[s]:
            p = roster.get(pid, {})
            ts = (tot.get(pid, {}).get("s") or {}).get(str(s)) or {}
            name = p.get("name") or tot.get(pid, {}).get("n") or pid
            row = {"id": int(pid), "n": name, "l": p.get("last_name") or name, "tm": ts.get("t") or p.get("team") or "", "pos": pos}
            if pos in PITCH:
                wp = w["p"].get(pid)
                st = {k: ts.get("p", {}).get(k) for k in PIT_KEYS if ts.get("p", {}).get(k)}
                row.update({"war": wp[0] if wp else 0, "side": "p", "st": st, "sp": 1 if wp and len(wp) > 5 and wp[4] > 0 and wp[4] * 2 >= wp[4] + wp[5] else 0})
            else:
                wh = w["h"].get(pid)
                st = {k: ts.get("b", {}).get(k) for k in BAT_KEYS if ts.get("b", {}).get(k)}
                row.update({"war": wh[0] if wh else 0, "side": "b", "st": st})
            lg.setdefault(league, {"starter": [], "reserve": [], "replacement": []}).setdefault(role, []).append(row)
            used.add(row["tm"])
        for league in lg.values():
            for rows in league.values():
                rows.sort(key=lambda r: -r["war"])
        seasons[str(s)] = {"teams": {c: t for c, t in teams.items() if c in used}, "lg": lg}
    out = {"updated": war.get("updated", ""), "seasons": seasons}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"), ensure_ascii=False)
    print("all_star.json:", {s: sum(len(r) for l in d["lg"].values() for r in l.values()) for s, d in seasons.items()}, os.path.getsize(OUT), "bytes")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # keep CI green; the page shows a message if the file is missing
        print("all_star_build failed:", e, file=sys.stderr)
