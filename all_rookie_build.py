"""All-Rookie teams (docs/data/all_rookie.json), read by /rookie.

For every season from S2 (the first class that followed an inaugural season) up to the live one: the rookies (the `rookie` flag
in that season's players.json, set by rookie_tags.py) ranked by WAR (docs/data/war.json, MLN Reference) at their listed primary
position. Hitters use their hitter WAR, pitchers (pos1 P) their pitcher WAR. 1st Team = best at each position, then the best bat left as DH. 2nd Team = the best not already
placed at each position, then the best bat left as DH. Nobody is picked twice (a runner-up can become the 1st Team DH). No playing-time minimum: WAR already
carries it. The file keeps the top rows per position so the page can show a leaderboard behind each card.

Seasons also has an "all" entry: the same picks over every class (rows carry ss, the season, and teams come from that season's entry).
Output: {"updated", "seasons": {"2": {"teams": {code: {n, l, p, s}}, "lists": {"P": [row...], "C": [...], ..., "DH": [...]}}}}
  row = {id, n (name), l (last name), tm, pos, war, side ("b"|"p"), st ({raw season counts}), sp (1 for a starter, pitchers only),
         t (1|2 = on that team at his position), d (1|2 = on that team as DH)}
Run after war_build.py and career_build.py. A missing input just skips the build (CI stays green).
"""
import json
import os
import sys

D = os.path.join("docs", "data")
OUT = os.path.join(D, "all_rookie.json")
FIRST = 2
POS = ["P", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"]
KEEP = 8                 # rows kept per position
BAT_KEYS = ["pa", "ab", "h", "2b", "3b", "hr", "rbi", "bb", "sf", "sb", "r", "k"]
PIT_KEYS = ["outs", "er", "h", "bb", "k", "w", "l", "sv", "dp", "hd"]


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def season_dirs(live):
    out = {live: D}
    for n in sorted(os.listdir(D)):
        if len(n) == 3 and n[0] == "s" and n[1:].isdigit() and os.path.exists(os.path.join(D, n, "meta.json")):
            out[int(n[1:])] = os.path.join(D, n)
    return out


def assign(lists, bats):
    # 1st Team: the best at each position, then the DH = the best bat left (a position's runner-up can take it).
    # 2nd Team: the best not already placed at each position, then the DH = the best bat left. Nobody is picked twice.
    for p in POS:
        lists[p].sort(key=lambda r: -r["war"])
    bats.sort(key=lambda r: -r["war"])
    placed = set()
    for p in POS:
        if lists[p]:
            lists[p][0]["t"] = 1
            placed.add(lists[p][0]["id"])
    dh1 = next((r for r in bats if r["id"] not in placed), None)
    if dh1:
        dh1["d"] = 1
        placed.add(dh1["id"])
    for p in POS:
        r = next((r for r in lists[p] if r["id"] not in placed), None)
        if r:
            r["t"] = 2
            placed.add(r["id"])
    dh2 = next((r for r in bats if r["id"] not in placed), None)
    if dh2:
        dh2["d"] = 2
        placed.add(dh2["id"])
    # DH leaderboard: the bats not placed at a position (the two DH picks lead it)
    lists["DH"] = [r for r in bats if not r.get("t")]
    for p in lists:
        lists[p] = lists[p][:KEEP]
    return lists


def main():
    war = load(os.path.join(D, "war.json"))
    tot = load(os.path.join(D, "career", "totals.json"))["players"]
    live_meta = load(os.path.join(D, "meta.json"))
    live = int(live_meta["season"])
    seasons = {}
    pool = []   # every season's rookies, for the All Seasons team
    for s, sdir in sorted(season_dirs(live).items()):
        if s < FIRST or str(s) not in war["seasons"]:
            continue
        w = war["seasons"][str(s)]
        meta = live_meta if s == live else load(os.path.join(sdir, "meta.json"))
        roster = {str(p["id"]): p for p in load(os.path.join(sdir, "players.json"))}
        teams = {c: {"n": t.get("name") or c, "l": t.get("logo_url") or "", "p": t.get("primary_hex") or "", "s": t.get("secondary_hex") or ""}
                 for c, t in (meta.get("teams") or {}).items()}
        lists = {p: [] for p in POS}
        bats = []
        for pid, p in roster.items():
            if not p.get("rookie"):
                continue
            ts = (tot.get(pid, {}).get("s") or {}).get(str(s)) or {}
            pos1 = p.get("pos1") or ""
            row = {"id": int(pid), "n": p.get("name") or "", "l": p.get("last_name") or p.get("name") or "", "tm": ts.get("t") or p.get("team") or "", "pos": pos1}
            if pos1 == "P":
                wp = w["p"].get(pid)
                if not wp:
                    continue
                st = {k: ts.get("p", {}).get(k) for k in PIT_KEYS if ts.get("p", {}).get(k)}
                row.update({"war": wp[0], "side": "p", "st": st, "sp": 1 if len(wp) > 5 and wp[4] * 2 >= wp[4] + wp[5] and wp[4] > 0 else 0})
                lists["P"].append(row)
            else:
                wh = w["h"].get(pid)
                if not wh:
                    continue
                st = {k: ts.get("b", {}).get(k) for k in BAT_KEYS if ts.get("b", {}).get(k)}
                row.update({"war": wh[0], "side": "b", "st": st})
                if pos1 in lists:
                    lists[pos1].append(row)
                bats.append(row)
        pool.extend(dict(r, ss=s) for r in {r["id"]: r for r in bats + lists["P"]}.values())   # copies, before the picks mark the rows
        assign(lists, bats)
        used = {r["tm"] for rows in lists.values() for r in rows}
        seasons[str(s)] = {"teams": {c: t for c, t in teams.items() if c in used}, "lists": lists}
    # All Seasons: the same picks over every rookie class (each player is a rookie once, so nobody repeats)
    lists = {"P": [r for r in pool if r["side"] == "p"]}
    for p in POS[1:]:
        lists[p] = [r for r in pool if r["side"] == "b" and r["pos"] == p]
    assign(lists, [r for r in pool if r["side"] == "b"])
    seasons["all"] = {"teams": {}, "lists": lists}
    out = {"updated": war.get("updated", ""), "live": live, "seasons": seasons}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"), ensure_ascii=False)
    print("all_rookie.json:", {s: sum(len(v) for v in d["lists"].values()) for s, d in seasons.items()}, os.path.getsize(OUT), "bytes")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # keep CI green; the page shows a message if the file is missing
        print("all_rookie_build failed:", e, file=sys.stderr)
