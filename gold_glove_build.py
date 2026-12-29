"""Gold Glove leaderboards for /tools/gold-glove/ -> docs/data/gold_glove.json.

The game does not record who fielded a ball, so the credits come from the Gameday animation's own fielder logic, run in headless
Chromium (fielding_build.Chains): for every out of every final regular-season game, which fielder caught it in the air, took it
alone, or received a throw; and for every infield single, which fielder got to the ball. Assists, double plays, innings and
caught-stealing counts come from the per-game store fielding_build.py already keeps (fielding/sNN.json).

Score (per player, per position he played):
    air + solo + cover putouts + REC x 0.5 + assists + 1/2 double plays
    catchers: + 2 x (caught stealings - league caught-stealing rate x attempts); strikeout putouts never count
    minus 1 per infield single he fielded (IFH_WEIGHT)
REC (a putout for receiving a throw) counts half (REC_WEIGHT): the receiver mostly finishes a play a teammate made, and a first baseman gets
one on most grounders, so at full weight his award would mostly measure how many grounders his infielders handled.
Every player who recorded an out at a position is ranked there (no innings minimum: the score is all counting stats, so a part-timer cannot
out-score a regular on volume). Ties on score go to more innings.

Takes about 10 minutes (every final game of S11-S13 is worked out in the browser). Run from the repo root:  python gold_glove_build.py
"""
import collections
import datetime
import json
import os
import sys

import career_build as cb
import fielding_build as fb

SEASONS = (11, 12, 13)
POS = ["P", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"]
IFH_WEIGHT = 1.0
REC_WEIGHT = 0.5
SBA_WEIGHT = 1.0   # pitchers: points lost per stolen base allowed above the league rate for the attempts they faced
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
                for m in gp:
                    d = m.get("defense") or {}
                    ids = {pos: fb.pid_of(d[pos], by_name) for pos in fb.POSITIONS if d.get(pos)}
                    res = m.get("result")
                    if ids.get("P") and (res in fb.STEAL_OK or res in fb.STEAL_CS):
                        cnt[(ids["P"], "P")]["psb" if res in fb.STEAL_OK else "pcs"] += 1   # steals against this pitcher, same plays the catcher is charged for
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
                    p = ifh_at.get(id(m))
                    if p and ids.get(p):
                        cnt[(ids[p], p)]["ifh"] += 1
            print(f"  S{season} session {session}: done", flush=True)
        seasons[season] = dict(meta=meta, roster=roster, live=live, cnt=cnt, team=team)
    chains.close()
    return seasons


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
                             air=c["air"], solo=c["solo"], rec=c["rec"], csp=c["csp"], ifh=c["ifh"], psb=c["psb"], pcs=c["pcs"]))
    cs_rate = {}
    for s in SEASONS:
        cr = [r for r in rows if r["s"] == s and r["pos"] == "C"]
        cs_rate[s] = sum(r["cs"] for r in cr) / max(1, sum(r["cs"] + r["sb"] for r in cr))

    safe_rate = {}   # share of steal attempts against pitchers that succeeded, per season
    for s in SEASONS:
        pr = [r for r in rows if r["s"] == s and r["pos"] == "P"]
        safe_rate[s] = sum(r["psb"] for r in pr) / max(1, sum(r["psb"] + r["pcs"] for r in pr))

    def parts(r):
        rec_w = REC_WEIGHT * r["rec"]
        cs_b = 2 * (r["cs"] - cs_rate[r["s"]] * (r["cs"] + r["sb"])) if r["pos"] == "C" else 0.0
        # pitchers are charged for stolen bases above what the league rate predicts for the attempts they faced
        sba = SBA_WEIGHT * (r["psb"] - safe_rate[r["s"]] * (r["psb"] + r["pcs"])) if r["pos"] == "P" else 0.0
        return rec_w, cs_b, sba

    def score(r):
        rec_w, cs_b, sba = parts(r)
        return r["air"] + r["solo"] + r["csp"] + rec_w + r["a"] + 0.5 * r["dp"] + cs_b - IFH_WEIGHT * r["ifh"] - sba

    out = {"built": datetime.date.today().isoformat(), "rec_weight": REC_WEIGHT,
           "ifh_weight": IFH_WEIGHT, "cs_rate": {str(s): round(cs_rate[s], 4) for s in SEASONS},
           "sba_weight": SBA_WEIGHT, "sb_safe_rate": {str(s): round(safe_rate[s], 4) for s in SEASONS}, "seasons": {}}
    for season in SEASONS:
        sc = scanned[season]
        teams = {a: {"name": t.get("name"), "logo": t.get("logo_url"), "p": t.get("primary_hex"), "s": t.get("secondary_hex"),
                     "lg": t.get("sub_league")} for a, t in sc["meta"]["teams"].items()}
        lgs = {}
        for lg in ("GL", "LL"):
            bypos = {}
            for pos in POS:
                allp = [r for r in rows if r["s"] == season and r["pos"] == pos]
                if not allp:
                    continue
                pool = [r for r in allp if r["lg"] == lg and r["outs"] > 0]
                pool.sort(key=lambda r: (-round(score(r), 6), -r["outs"]))
                lst = []
                for i, r in enumerate(pool):
                    rec_w, cs_b, sba = parts(r)
                    sc_ = score(r)
                    tied = (i > 0 and abs(score(pool[i - 1]) - sc_) < 1e-9) or (i + 1 < len(pool) and abs(score(pool[i + 1]) - sc_) < 1e-9)
                    lst.append({"pid": r["pid"], "n": r["n"], "l": r["last"], "tm": r["tm"], "sc": round(sc_, 2), "o": r["outs"],
                                "air": r["air"], "solo": r["solo"], "rec": r["rec"], "recw": round(rec_w, 2), "csp": r["csp"],
                                "a": r["a"], "dp": r["dp"], "cs": r["cs"], "sb": r["sb"], "csb": round(cs_b, 2), "ifh": r["ifh"], "psb": r["psb"], "pcs": r["pcs"], "sba": round(sba, 2),
                                "tie": tied})
                bypos[pos] = {"rows": lst}
            lgs[lg] = bypos
        out["seasons"][str(season)] = {"live": sc["live"], "teams": teams, "lg": lgs}
    with open(OUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(out, fh, separators=(",", ":"))
    print(f"wrote {OUT_PATH} ({os.path.getsize(OUT_PATH) // 1024} KB)")


if __name__ == "__main__":
    sys.exit(main())
