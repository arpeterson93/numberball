"""Gold Glove leaderboards for /tools/gold-glove/ -> docs/data/gold_glove.json.

The game does not record who fielded a ball, so the credits come from the Gameday animation's own fielder logic, run in headless
Chromium (fielding_build.Chains): for every out of every final regular-season game, which fielder caught it in the air, took it
alone, or received a throw; and for every infield single, which fielder got to the ball. Assists, double plays, innings and
caught-stealing counts come from the per-game store fielding_build.py already keeps (fielding/sNN.json).

Score at each position (then graded: 50 = the average qualified player at that position, +/-10 per standard deviation, the 20-80 scale):
    pitchers   strikeouts per 6 innings (K/6); their fielding stats are shown but do not count
    catchers   caught stealings above the league rate (CS - rate x attempts); their fielding stats are shown but do not count
    others     air + solo + cover putouts + REC x 1/4 + assists + 1/2 double plays - 1 per infield single fielded (outfielders also
               + 1/4 per HLD and - 1 per ADV: see ADV_WEIGHT), minus what an average
               player at the position scores in the same innings (so it is points above average)
REC (a putout for receiving a throw) counts a quarter (REC_WEIGHT): the receiver mostly finishes a play a teammate made, and a first baseman
gets one on most grounders; the advanced fielding metrics (UZR) do not credit first basemen for receiving at all.
Only qualified players are graded and ranked (Q_FRAC): fielders need 40% of a season's team games x 6 innings (MLN Reference's hitter qualifier is
60% of a full-time regular's PA, and a regular spends about two thirds of his innings at one position), pitchers 1.25 IP per team game.
Ties on the grade go to more innings.

Takes about 10 minutes (every final game of S11-S13 is worked out in the browser). Run from the repo root:  python gold_glove_build.py
"""
import collections
import datetime
import json
import math
import os
import statistics
import sys

import career_build as cb
import fielding_build as fb

SEASONS = (11, 12, 13)
POS = ["P", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"]
IFH_WEIGHT = 1.0
REC_WEIGHT = 0.25
# Outfielders and runners who could advance. The sheet calculator (docs/js/sheet_calculator.js, rows 41-44) only has a DSacF / DFO / SacF range, and
# takes the plain FO range away, when fewer than 2 are out and a runner is on 3rd (SacF / DSacF) or on 2nd with 3rd empty (DFO). So a fly out
# the outfielder caught is ADV (a runner advanced or scored: SacF, DSacF, DFO) in any state, and HLD only when a plain FO could have been one of
# them: fewer than 2 outs, a runner on 2nd, 3rd empty. (Any runner on 3rd with fewer than 2 out is always a sac fly, no plain FO in that state.)
ADV_WEIGHT = 1.0
HLD_WEIGHT = 0.25
ADV_RESULTS = ("SacF", "DSacF", "DFO")
OUTFIELD = ("LF", "CF", "RF")
# Qualifying (MLN Reference's PA qualifier, 2.067 per team game, is about 60% of a full-time regular's PA). Fielders: a regular spends about
# two thirds of that at one position, so 60% x 2/3 = 40% of the season's team games x 6 innings. Pitchers: MLN Reference's 1.25 IP per team game.
Q_FRAC = 0.40
INN_PER_GAME = 6
P_OUTS_PER_GAME = 3.75
UTIL_POS = ["1B", "2B", "3B", "SS", "LF", "CF", "RF"]   # pitchers and catchers are graded on something else, so they are not part of UTIL
UTIL_FLOOR = 10   # innings at each of at least two positions (more than a full game at the second one)
GRADE_MEAN, GRADE_SD = 50, 10   # the scouting 20-80 scale: 50 = the average qualified player at the position, 10 = one standard deviation
OUT_PATH = os.path.join(cb.DATA, "gold_glove.json")

IFH_JS = """(a) => {
    KMFlight.setProbeFlightTables(a.tables);
    return a.plays.map(function (m) {
        try { var r = KMFlight.resolvePlayFlightReconciled(m); return r && r.flight && r.flight.fielder ? r.flight.fielder : null; }
        catch (e) { return null; }
    });
}"""


def kinds(m, chain, air):
    """[(pos, kind)] for the putouts of one out play, mirroring fielding_build.credits."""
    outs = (m.get("outs_after") or 0) - (m.get("outs_before") or 0)
    res = m.get("result") or ""
    if outs <= 0:
        return []
    if res in fb.STRIKEOUT_OUTS:
        return [("C", "k")] * outs
    if res in fb.STEAL_CS:
        base = next((mv.get("assist") for mv in (m.get("runner_moves") or []) if mv.get("to") == "OUT"), None)
        cover = fb.STEAL_COVER.get(base)
        return [(cover, "csp")] if cover else []
    if not chain:
        return []
    pos = [c[0] for c in chain]
    if len(chain) == 1:
        return [(pos[0], "air" if air else "solo")] * outs
    out = []
    n = 0
    if air:
        out.append((pos[0], "air"))
        n += 1
    for i, (p, base) in enumerate(chain):
        if i >= 1 and base is not None:
            out.append((p, "rec"))
            n += 1
    if n < outs:
        out += [(pos[0], "solo")] * (outs - n)
    return out


def could_advance(m) -> bool:
    """A plain fly out in a state where the sheet calculator could have given DFO: fewer than 2 out, a runner on 2nd, 3rd empty
    (obc_before reads 3B-2B-1B left to right)."""
    b = str(m.get("obc_before") or "000")
    return (m.get("outs_before") or 0) < 2 and b[1] == "1" and b[0] == "0"


def scan():
    """Per season: {(pid, pos): Counter(air, solo, rec, csp, ifh)}, team of each pid, and the season's meta/roster."""
    chains = fb.Chains()
    seasons = {}
    for season, sdir in cb.season_dirs():
        if season not in SEASONS:
            continue
        meta = cb._load(os.path.join(sdir, "meta.json"))
        roster = cb._load(os.path.join(sdir, "players.json"))
        live = os.path.abspath(sdir) == os.path.abspath(cb.DATA)
        by_name, _ = fb.resolve_ids(roster)
        post = cb.post_sessions(meta)
        tables = meta["flight"]
        cnt = collections.defaultdict(collections.Counter)
        team = collections.defaultdict(collections.Counter)
        played = collections.defaultdict(set)   # team abbr -> final regular-season game codes (the season's team-game count)
        for session in meta["sessions"]:
            if session in post:
                continue
            path = os.path.join(sdir, f"plays_{session:02d}.json")
            if not os.path.exists(path):
                continue
            plays = [m for m in cb._load(path) if m.get("result") is not None]
            plays.sort(key=lambda m: (m["game_code"], m["play_num"]))
            by_game = collections.defaultdict(list)
            for m in plays:
                by_game[m["game_code"]].append(m)
            for code, gp in by_game.items():
                if live and not any(m.get("is_game_final") for m in gp):
                    continue
                flat = [m for m in gp if (m.get("outs_after") or 0) > (m.get("outs_before") or 0)
                        and m["result"] not in fb.STRIKEOUT_OUTS and m["result"] not in fb.STEAL_CS]
                res = chains.run(flat, tables)
                ch = {id(m): res["chains"][j] for j, m in enumerate(flat)}
                ifh = [m for m in gp if m["result"] == "IF1B"]
                ifh_pos = chains.page.evaluate(IFH_JS, {"plays": ifh, "tables": tables}) if ifh else []
                ifh_at = {id(m): p for m, p in zip(ifh, ifh_pos)}
                played[gp[0].get("away_team_abbr")].add(code)
                played[gp[0].get("home_team_abbr")].add(code)
                for m in gp:
                    d = m.get("defense") or {}
                    ids = {pos: fb.pid_of(d[pos], by_name) for pos in fb.POSITIONS if d.get(pos)}
                    res = m.get("result")
                    if ids.get("P") and (res in fb.STEAL_OK or res in fb.STEAL_CS):
                        cnt[(ids["P"], "P")]["psb" if res in fb.STEAL_OK else "pcs"] += 1   # steals against this pitcher, same plays the catcher is charged for
                    if ids.get("P") and res in fb.STRIKEOUT_OUTS and (m.get("outs_after") or 0) > (m.get("outs_before") or 0):
                        cnt[(ids["P"], "P")]["k"] += 1
                    for pid in ids.values():
                        if pid and m.get("def_team_abbr"):
                            team[pid][m["def_team_abbr"]] += 1
                    c = ch.get(id(m))
                    chain = c["c"] if c else None
                    air = bool(c and c["air"])
                    for pos, k in kinds(m, chain, air):
                        pid = ids.get(pos)
                        if pid:
                            cnt[(pid, pos)][k] += 1
                            if k == "air" and pos in OUTFIELD:
                                if res in ADV_RESULTS:
                                    cnt[(pid, pos)]["adv"] += 1
                                elif res == "FO" and could_advance(m):
                                    cnt[(pid, pos)]["hld"] += 1
                    p = ifh_at.get(id(m))
                    if p and ids.get(p):
                        cnt[(ids[p], p)]["ifh"] += 1
            print(f"  S{season} session {session}: done", flush=True)
        seasons[season] = dict(meta=meta, roster=roster, live=live, cnt=cnt, team=team, tg=max((len(v) for v in played.values()), default=0))
    chains.close()
    return seasons


def add_util(out):
    """The utility award: a player who played 2+ positions (UTIL_FLOOR innings at each) and has a qualifying total of fielding innings.
    Score = the sum over the positions he played of (points above the position average) / (that position's standard deviation among
    qualified players), so every position is on one scale; then graded 50 +/- 10 among the eligible players of both leagues."""
    for s, sv in out["seasons"].items():
        sd = {pos: v["sd"] for pos, v in out["norm"].get(s, {}).items() if pos in UTIL_POS}
        min_o = 3 * out["qual"][s]["inn"]
        pool = []
        for lg in ("GL", "LL"):
            by = {}
            for pos in UTIL_POS:
                for r in sv["lg"][lg].get(pos, {}).get("rows", []):
                    if pos not in sd:
                        continue
                    d = by.setdefault(r["pid"], {"pid": r["pid"], "n": r["n"], "l": r["l"], "tm": r["tm"], "lg": lg, "pos": {}, "st": {}})
                    d["pos"][pos] = (r["o"], r["adj"] / sd[pos])
                    for k in ("air", "solo", "rec", "a", "dp", "ifh", "adv", "hld"):
                        d["st"][k] = d["st"].get(k, 0) + r[k]
            for d in by.values():
                tot = sum(o for o, _ in d["pos"].values())
                if tot >= min_o and sum(1 for o, _ in d["pos"].values() if o >= 3 * UTIL_FLOOR) >= 2:
                    d["o"], d["z"] = tot, sum(z for _, z in d["pos"].values())
                    pool.append(d)
        if len(pool) < 2:
            continue
        mu, sdv = statistics.mean(d["z"] for d in pool), statistics.pstdev(d["z"] for d in pool) or 1.0
        res = {}
        for lg in ("GL", "LL"):
            rows = sorted([d for d in pool if d["lg"] == lg], key=lambda d: (-round(d["z"], 6), -d["o"]))
            lst = []
            for i, d in enumerate(rows):
                tied = (i > 0 and abs(rows[i - 1]["z"] - d["z"]) < 1e-9) or (i + 1 < len(rows) and abs(rows[i + 1]["z"] - d["z"]) < 1e-9)
                lst.append({"pid": d["pid"], "n": d["n"], "l": d["l"], "tm": d["tm"], "q": 1,
                            "g": round(GRADE_MEAN + GRADE_SD * (d["z"] - mu) / sdv, 1), "z": round(d["z"], 2), "o": d["o"], "st": d["st"], "tie": tied,
                            "pos": [[pos, o, round(z, 2)] for pos, (o, z) in sorted(d["pos"].items(), key=lambda x: -x[1][0])]})
            res[lg] = {"rows": lst}
        sv["util"] = {"min_o": min_o, "floor_o": 3 * UTIL_FLOOR, "lg": res, "norm": {"mean": round(mu, 3), "sd": round(sdv, 3), "n": len(pool)}}


def store_totals(season):
    """(pid, pos) -> [g, gs, outs, po, a, dp, sb, cs] summed over the season's stored regular-season games."""
    d = cb._load(fb.store_path(season))
    tot = collections.defaultdict(lambda: [0] * 8)
    for g in d.get("games", {}).values():
        if g.get("k") != str(season):
            continue
        for pid, pos, row in g["st"]:
            if pos in POS:
                t = tot[(pid, pos)]
                for i, v in enumerate(row):
                    t[i] += v
    return tot


def main():
    if "--util-only" in sys.argv:   # recompute just the UTIL award from the data file already built (no browser, a second)
        with open(OUT_PATH, encoding="utf-8") as fh:
            out = json.load(fh)
        add_util(out)
        with open(OUT_PATH, "w", encoding="utf-8") as fh:
            json.dump(out, fh, separators=(",", ":"))
        print("util updated in", OUT_PATH)
        return
    scanned = scan()
    rows = []
    for season in SEASONS:
        sc = scanned[season]
        lg_of = {a: t.get("sub_league") for a, t in sc["meta"]["teams"].items()}
        names = {p["id"]: (p.get("name"), p.get("last_name")) for p in sc["roster"] if p.get("id")}
        for (pid, pos), v in store_totals(season).items():
            c = sc["cnt"].get((pid, pos), collections.Counter())
            t = sc["team"][pid].most_common(1)
            tm = t[0][0] if t else None
            full, last = names.get(pid, (str(pid), None))
            career = os.path.join(cb.DATA, "career", "p", f"{pid}.json")   # the roster sheet sometimes prefixes a name (sort keys); the career file does not
            if os.path.exists(career):
                full = cb._load(career).get("name") or full
            rows.append(dict(s=season, pid=pid, pos=pos, tm=tm, lg=lg_of.get(tm), n=full or str(pid),
                             last=last or (full or str(pid)).split()[-1], outs=v[2], a=v[4], dp=v[5], sb=v[6], cs=v[7],
                             air=c["air"], solo=c["solo"], rec=c["rec"], csp=c["csp"], ifh=c["ifh"], psb=c["psb"], pcs=c["pcs"], k=c["k"], adv=c["adv"], hld=c["hld"]))
    cs_rate = {}
    for s in SEASONS:
        cr = [r for r in rows if r["s"] == s and r["pos"] == "C"]
        cs_rate[s] = sum(r["cs"] for r in cr) / max(1, sum(r["cs"] + r["sb"] for r in cr))

    def raw(r):
        """The position's own score. P: strikeouts per 6 innings. C: caught stealings above the league rate. Everyone else: the counting formula."""
        if r["pos"] == "P":
            return 6 * r["k"] / (r["outs"] / 3) if r["outs"] else 0.0
        if r["pos"] == "C":
            return r["cs"] - cs_rate[r["s"]] * (r["cs"] + r["sb"])
        return r["air"] + r["solo"] + r["csp"] + REC_WEIGHT * r["rec"] + r["a"] + 0.5 * r["dp"] - IFH_WEIGHT * r["ifh"] + HLD_WEIGHT * r["hld"] - ADV_WEIGHT * r["adv"]

    def min_outs(season, pos):
        tg = scanned[season]["tg"]
        return math.ceil(P_OUTS_PER_GAME * tg) if pos == "P" else 3 * math.ceil(Q_FRAC * INN_PER_GAME * tg)

    # fielders are scored on what they did above what an average player at the position does in the same innings; P and C are already
    # rates / above-expected, so they are used as they are
    adj, grade, norm = {}, {}, {}
    for season in SEASONS:
        for pos in POS:
            pool = [r for r in rows if r["s"] == season and r["pos"] == pos and r["outs"] > 0]
            if not pool:
                continue
            rate = sum(raw(r) for r in pool) / sum(r["outs"] for r in pool)
            for r in pool:
                adj[id(r)] = raw(r) if pos in ("P", "C") else raw(r) - rate * r["outs"]
            q = [r for r in pool if r["outs"] >= min_outs(season, pos)]
            if len(q) >= 2:
                vals = [adj[id(r)] for r in q]
                mu, sd = statistics.mean(vals), statistics.pstdev(vals) or 1.0
                for r in q:
                    grade[id(r)] = GRADE_MEAN + GRADE_SD * (adj[id(r)] - mu) / sd
                norm.setdefault(str(season), {})[pos] = {"mean": round(mu, 3), "sd": round(sd, 3), "n": len(q)}

    out = {"built": datetime.date.today().isoformat(), "rec_weight": REC_WEIGHT, "ifh_weight": IFH_WEIGHT, "adv_weight": ADV_WEIGHT, "hld_weight": HLD_WEIGHT,
           "cs_rate": {str(s): round(cs_rate[s], 4) for s in SEASONS}, "grade": [GRADE_MEAN, GRADE_SD], "norm": norm,
           "qual": {str(s): {"tg": scanned[s]["tg"], "inn": math.ceil(Q_FRAC * INN_PER_GAME * scanned[s]["tg"]),
                             "p_outs": math.ceil(P_OUTS_PER_GAME * scanned[s]["tg"])} for s in SEASONS}, "seasons": {}}
    for season in SEASONS:
        sc = scanned[season]
        teams = {a: {"name": t.get("name"), "logo": t.get("logo_url"), "p": t.get("primary_hex"), "s": t.get("secondary_hex"),
                     "lg": t.get("sub_league")} for a, t in sc["meta"]["teams"].items()}
        lgs = {}
        for lg in ("GL", "LL"):
            bypos = {}
            for pos in POS:
                pool = [r for r in rows if r["s"] == season and r["pos"] == pos and r["lg"] == lg and r["outs"] > 0]
                if not pool:
                    continue
                qd = [r for r in pool if id(r) in grade]
                qd.sort(key=lambda r: (-round(adj[id(r)], 6), -r["outs"]))
                rest = sorted([r for r in pool if id(r) not in grade], key=lambda r: -r["outs"])
                lst = []
                for i, r in enumerate(qd + rest):
                    is_q = id(r) in grade
                    tied = is_q and ((i > 0 and abs(adj[id(qd[i - 1])] - adj[id(r)]) < 1e-9) or (i + 1 < len(qd) and abs(adj[id(qd[i + 1])] - adj[id(r)]) < 1e-9))
                    lst.append({"pid": r["pid"], "n": r["n"], "l": r["last"], "tm": r["tm"], "q": 1 if is_q else 0,
                                "g": round(grade[id(r)], 1) if is_q else None, "sc": round(raw(r), 2), "adj": round(adj[id(r)], 2),
                                "o": r["outs"], "air": r["air"], "solo": r["solo"], "rec": r["rec"], "csp": r["csp"],
                                "a": r["a"], "dp": r["dp"], "cs": r["cs"], "sb": r["sb"], "ifh": r["ifh"], "adv": r["adv"], "hld": r["hld"],
                                "psb": r["psb"], "pcs": r["pcs"], "k": r["k"], "tie": tied})
                bypos[pos] = {"rows": lst, "min_o": min_outs(season, pos)}
            lgs[lg] = bypos
        out["seasons"][str(season)] = {"live": sc["live"], "teams": teams, "lg": lgs}
    add_util(out)
    with open(OUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(out, fh, separators=(",", ":"))
    print(f"wrote {OUT_PATH} ({os.path.getsize(OUT_PATH) // 1024} KB)")


if __name__ == "__main__":
    sys.exit(main())
