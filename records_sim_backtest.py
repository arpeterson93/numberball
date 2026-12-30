"""Backtest of records_sim.py on S11-S13 regular-season games.

Per game it samples the game N times with the real lineups and starting pitchers (read from the plays), the bullpen
weighted by relief use so far that season, and a pull model fit on the OTHER seasons. It then compares, over every
game, what the sampler said with what happened:

  - bases-empty plate appearances: predicted vs actual share of each result (checks the calculator ranges + the uniform diff)
  - team runs, home win rate, extra innings
  - per batter-game: calibration of P(>=1 X) for hits, homers, walks, strikeouts, RBI, runs
  - starting pitchers: batters faced and runs allowed

Run from the repo root:  python records_sim_backtest.py [sims per game] [max games]
"""
import json
import math
import random
import sys
import time
from collections import defaultdict

import numpy as np

import records_sim as rs

N = int(sys.argv[1]) if len(sys.argv) > 1 else 300
MAXG = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 10**9
SEASONS = (11, 12, 13)
USE_DIFF = "nodiff" not in sys.argv
USE_STEALS = "nosteal" not in sys.argv
USE_CALLED = "called" in sys.argv          # off by default: games that end early (session out of time) are not modeled


def actual_lines(game):
    bat, pit = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int))
    for p in game["plays"]:
        res = p["result"]
        runs = p["runs"] or 0
        bid = p.get("batter_id")
        if bid and res not in rs.STEAL_RESULTS:
            t = bat[bid]
            t["pa"] += 1
            if res not in rs.WALK and res not in rs.SAC:
                t["ab"] += 1
            if res in rs.HIT:
                t["h"] += 1
                if res in rs.TWO:
                    t["2b"] += 1
                elif res in rs.THREE:
                    t["3b"] += 1
                elif res == "HR":
                    t["hr"] += 1
            if res in rs.WALK:
                t["bb"] += 1
            elif res in rs.STRIKEOUT:
                t["k"] += 1
            if res in rs.SACFLY:
                t["sf"] += 1
            t["rbi"] += runs
        rid = p.get("runner_id")
        if rid and (res in rs.kmb.STEAL_SUCCESS_CODES or res in rs.kmb.STEAL_SUCCESS_MULTI_CODES or res in rs.kmb.AUTO_STEAL_CODES):
            bat[rid]["sb"] += 1
        elif rid and res in rs.kmb.CAUGHT_STEALING_CODES:
            bat[rid]["cs"] += 1
        sc = list(p.get("scoring_ids") or [])
        if res == "HR" and bid:
            sc.append(bid)
        for sid in sc:
            bat[sid]["r"] += 1
    return bat


def main():
    t0 = time.time()
    builds = rs.load_builds()
    by_season = {s: rs.games_from_plays(rs.season_plays(s)) for s in SEASONS}
    pulls = {s: rs.fit_pull({k: v for t in SEASONS if t != s for k, v in by_season[t].items()}) for s in SEASONS}
    print("pull model (const, runs, bf/10) by held-out season:", {s: [round(x, 3) for x in w] for s, w in pulls.items()})
    diffs = {s: rs.fit_diff({k: v for t in SEASONS if t != s for k, v in by_season[t].items()}) for s in SEASONS}
    called = {}
    for s in SEASONS:
        o = [g["plays"][-1] for t in SEASONS if t != s for g in by_season[t].values()]
        called[s] = sum(1 for l in o if l["inning"] == 5) / len(o)
    print("called-after-5 share by held-out season:", {s: round(c, 3) for s, c in called.items()})
    sam = None
    # accumulators
    team_runs_pred, team_runs_act = [], []
    home_win = []                    # (p_home_win, actual)
    extra = []                       # (p_extra, actual)
    pa_pred = defaultdict(float)
    pa_act = defaultdict(float)
    pa_n = 0
    cal = defaultdict(list)          # stat>=k -> [(pred, act)]
    sp = []                          # (pred BF mean, actual BF, pred runs mean, actual runs)
    gcount = 0
    steal_n = []
    hp, ha = defaultdict(float), defaultdict(float)
    hn_p = hn_a = 0
    for s in SEASONS:
        games = by_season[s]
        sam = rs.Sampler(pulls[s], seed=s, diff_w=diffs[s] if USE_DIFF else None, called=called[s] if USE_CALLED else 0.0, steals=USE_STEALS)
        relief = defaultdict(lambda: defaultdict(int))           # team -> pitcher id -> relief BF so far
        pitchers_of = defaultdict(set)
        for gc in sorted(games):
            g = games[gc]
            lu = rs.lineups_and_starters(g)
            ok = all(len(lu[x]["order"]) == 9 and lu[x]["start"] for x in lu)
            # who pitched for each defense (for the bullpen weights)
            tm = {"away": g["away"], "home": g["home"]}
            pen_ids = {x: defaultdict(int) for x in tm}
            starter_of = {}
            for p in g["plays"]:
                if p["result"] in rs.STEAL_RESULTS:
                    continue
                d = "home" if not p["batting_is_home"] else "away"
                if p.get("pitcher_id"):
                    starter_of.setdefault(d, p["pitcher_id"])
                    if p["pitcher_id"] != starter_of[d]:
                        pen_ids[d][p["pitcher_id"]] += 1
            if not ok:
                continue
            if g["plays"][-1]["inning"] < 6:
                continue          # the session ran out of time: not modeled, so not compared
            # names for builds
            idname = {}
            for p in g["plays"]:
                for a, b in (("batter_id", "batter_name"), ("pitcher_id", "pitcher_name")):
                    if p.get(a):
                        idname[p[a]] = p[b]
            def bld(pid):
                return builds.get((s, idname.get(pid)))
            teams = {}
            bad = False
            for side in ("away", "home"):
                hit = []
                for pid in lu[side]["order"]:
                    b = bld(pid)
                    if not b or b["con"] is None:
                        bad = True
                        break
                    hit.append((pid, rs.hitter_build(b), b["spd"]))
                st = bld(lu[side]["start"])
                if bad or not st or st["mov"] is None:
                    bad = True
                    break
                # bullpen: team's pitchers (this season) weighted 1 + relief use so far
                pool = {}
                for (ss, nm), b in builds.items():
                    if ss == s and b["team"] == tm[side] and b["pos"] == "P" and b["mov"] is not None:
                        pool[nm] = b
                pen = []
                for nm, b in pool.items():
                    pid = next((i for i, n in idname.items() if n == nm), None)
                    pen.append((1.0 + relief[tm[side]].get(nm, 0), nm, rs.pitcher_of(b).key()))
                teams[side] = {"hit": hit, "pit0": (lu[side]["start"], rs.pitcher_of(st).key()), "pen": [(w, idn, k) for w, idn, k in pen]}
            if bad:
                continue
            # pen entries are keyed by NAME here; the sampler tracks ids - use names consistently for the pen, ids for starters
            for side in teams:
                teams[side]["pen"] = [(w, nm, k) for w, nm, k in teams[side]["pen"]]
            # update relief use AFTER this game (use names)
            sims = [sam.play(teams) for _ in range(N)]
            gcount += 1
            act = actual_lines(g)
            ar = defaultdict(int)
            for p in g["plays"]:
                ar[(p["inning"], p["half"])] += p["runs"] or 0
            for (i_, h_), v in ar.items():
                if i_ <= 6 and not (h_ == "bottom" and i_ == 6):
                    ha[min(v, 5)] += 1; hn_a += 1
            for r_ in sims:
                for i_, h_, v in r_["halfs"]:
                    if i_ <= 6 and not (h_ == "bottom" and i_ == 6):
                        hp[min(v, 5)] += 1.0 / len(sims); hn_p += 1.0 / len(sims)
            # final score
            last = g["plays"][-1]
            aw, hm = last["away_score"], last["home_score"]
            pr = np.array([[r["score"]["away"], r["score"]["home"]] for r in sims])
            team_runs_pred += [pr[:, 0].mean(), pr[:, 1].mean()]
            team_runs_act += [aw, hm]
            home_win.append(((pr[:, 1] > pr[:, 0]).mean(), 1.0 if hm > aw else 0.0))
            extra.append((np.mean([r["innings"] > 6 for r in sims]), 1.0 if last["inning"] > 6 else 0.0))
            for side in ("away", "home"):
                for pid, bb, spd in teams[side]["hit"]:
                    a = act.get(pid, {})
                    if a.get("pa", 0) < 1:
                        continue
                    arr = {k: np.array([r["bat"][pid][k] if pid in r["bat"] else 0 for r in sims]) for k in ("h", "hr", "bb", "k", "rbi", "r", "pa", "2b", "3b", "sb", "cs")}
                    steal_n.append((arr["sb"].mean(), a.get("sb", 0), arr["cs"].mean(), a.get("cs", 0), (arr["sb"] >= 1).mean()))
                    arr["tb"] = arr["h"] + arr["2b"] + 2 * arr["3b"] + 3 * arr["hr"]
                    aa = {k: a.get(k, 0) for k in ("h", "hr", "bb", "k", "rbi", "r", "pa", "2b", "3b")}
                    aa["tb"] = aa["h"] + aa["2b"] + 2 * aa["3b"] + 3 * aa["hr"]
                    for stat, ks in (("h", (1, 2)), ("hr", (1,)), ("bb", (1,)), ("k", (1, 2)), ("rbi", (1, 2)), ("r", (1,)), ("tb", (2, 4))):
                        for k in ks:
                            cal[(stat, k)].append(((arr[stat] >= k).mean(), 1.0 if aa[stat] >= k else 0.0))
                    cal[("pa", 0)].append((arr["pa"].mean(), aa["pa"]))
                # starter
                spid = teams[side]["pit0"][0]
                bf_p = np.array([r["pit"][spid]["bf"] if spid in r["pit"] else 0 for r in sims])
                ru_p = np.array([r["pit"][spid]["r"] if spid in r["pit"] else 0 for r in sims])
                bf_a = sum(1 for p in g["plays"] if p["result"] not in rs.STEAL_RESULTS and p.get("pitcher_id") == spid)
                ru_a = sum((p["runs"] or 0) for p in g["plays"] if p.get("pitcher_id") == spid)
                sp.append((bf_p.mean(), bf_a, ru_p.mean(), ru_a))
            # bases-empty PAs: predicted vs actual result share (actual batter, actual pitcher)
            for p in g["plays"]:
                if p["result"] in rs.STEAL_RESULTS or p["obc_before"] != "000" or p["result"] in ("bAuto", "IBB", "AutoK", "AutoBB", "pAuto", "cAuto") or not p.get("batter_id"):
                    continue
                bb = builds.get((s, p["batter_name"])); pp = builds.get((s, p["pitcher_name"]))
                if not bb or not pp or bb["con"] is None or pp["mov"] is None:
                    continue
                cum, names = sam._dist(rs.hitter_build(bb), rs.pitcher_of(pp).key(), p["outs_before"], (None, None, None))
                prev = 0.0
                for c, n in zip(cum, names):
                    pa_pred[n] += c - prev
                    prev = c
                pa_act[p["result"]] += 1
                pa_n += 1
            # relief use for next games
            for side in ("away", "home"):
                for nm_id, c in pen_ids[side].items():
                    nm = idname.get(nm_id)
                    relief[tm[side]][nm] += c
            if gcount >= MAXG:
                break
            if gcount % 25 == 0:
                print(f"  {gcount} games, {time.time()-t0:.0f}s", flush=True)
    print(f"\n{gcount} games x {N} sims in {time.time()-t0:.0f}s\n")
    print("TEAM RUNS per game: predicted mean %.3f, actual mean %.3f" % (np.mean(team_runs_pred), np.mean(team_runs_act)))
    pw = np.array([x[0] for x in home_win]); aw_ = np.array([x[1] for x in home_win])
    print("HOME WIN: predicted mean %.3f, actual %.3f, Brier %.4f (coin flip 0.25)" % (pw.mean(), aw_.mean(), ((pw - aw_) ** 2).mean()))
    ex = np.array(extra)
    print("EXTRA INNINGS: predicted %.3f, actual %.3f" % (ex[:, 0].mean(), ex[:, 1].mean()))
    st = np.array(steal_n)
    print("HALF-INNING RUNS (innings 1-6, excl. the walk-off-affected 6th bottom): share scoring k runs, predicted vs actual")
    print("  " + "  ".join("%s:%.3f/%.3f" % ("5+" if k == 5 else k, hp[k] / hn_p, ha[k] / hn_a) for k in range(6)), " mean pred %.3f act %.3f" % (sum(k * hp[k] for k in hp) / hn_p, sum(k * ha[k] for k in ha) / hn_a))
    print("STEALS per batter-game: predicted SB %.4f vs actual %.4f; predicted CS %.4f vs actual %.4f; P(>=1 SB) predicted %.4f vs actual %.4f" % (
        st[:, 0].mean(), st[:, 1].mean(), st[:, 2].mean(), st[:, 3].mean(), st[:, 4].mean(), (st[:, 1] >= 1).mean()))
    print("\nBASES-EMPTY PAs (%d): result share, predicted vs actual" % pa_n)
    for n in sorted(set(pa_pred) | set(pa_act), key=lambda n: -pa_act.get(n, 0)):
        if pa_act.get(n, 0) + pa_pred.get(n, 0) >= 10:
            print("  %-6s pred %.3f   act %.3f   (n=%d)" % (n, pa_pred[n] / pa_n, pa_act[n] / pa_n, pa_act[n]))
    print("\nBATTER-GAME CALIBRATION (P(stat >= k)):  predicted mean | actual rate | n | Brier | skill vs always-base-rate")
    for (stat, k), rows in sorted(cal.items()):
        if stat == "pa":
            print("  PA per game: predicted %.3f, actual %.3f" % (np.mean([r[0] for r in rows]), np.mean([r[1] for r in rows])))
            continue
        pr = np.array([r[0] for r in rows]); ac = np.array([r[1] for r in rows])
        br = ((pr - ac) ** 2).mean(); base = ac.mean(); b0 = ((base - ac) ** 2).mean()
        print("  %-4s>=%d  %.3f | %.3f | %d | %.4f | %+.1f%%" % (stat, k, pr.mean(), ac.mean(), len(rows), br, 100 * (1 - br / b0) if b0 else 0))
        # reliability bins
    print("\nRELIABILITY (all of the above pooled: predicted prob bin -> actual rate)")
    allp = np.array([r[0] for rows in cal.values() for r in rows if True]); alla = np.array([r[1] for key, rows in cal.items() if key[0] != "pa" for r in rows])
    allp = np.array([r[0] for key, rows in cal.items() if key[0] != "pa" for r in rows])
    for lo, hi in ((0, .02), (.02, .05), (.05, .1), (.1, .2), (.2, .35), (.35, .5), (.5, .7), (.7, .9), (.9, 1.01)):
        m = (allp >= lo) & (allp < hi)
        if m.sum():
            print("  %.2f-%.2f  pred %.3f  actual %.3f  (n=%d)" % (lo, min(hi, 1), allp[m].mean(), alla[m].mean(), m.sum()))
    spa = np.array(sp)
    print("\nSTARTERS (%d): batters faced predicted %.2f vs actual %.2f; runs allowed predicted %.2f vs actual %.2f" % (len(spa), spa[:, 0].mean(), spa[:, 1].mean(), spa[:, 2].mean(), spa[:, 3].mean()))


if __name__ == "__main__":
    main()
