"""Game sampler for the Records tab: play a game (or the rest of one) many times and count what happens.

It reuses the exact pieces the offense lab is built on (offense_sim.py): the sheet calculator for every plate
appearance (batter build vs pitcher build, outs, runner speeds) and import_BRC.csv for where everyone ends up.
What is new is that it SAMPLES whole games, two teams, with pitching changes, and keeps a tally per player, so a
record's chance is "in how many of the simulated games / seasons did the total pass the mark".

Rules it follows (confirmed from S11-S13 plays): 6 innings (games the session clock ends early, about 8%, are not modeled); tied after the 6th plays on, one inning at a time, with
no runner placed; the home team does not bat in the 6th or later when it already leads, and the game ends the moment
the home team takes the lead in its half (every run on that play counts); no bunts, intentional walks, autos or
hit and runs are sampled; a steal is attempted whenever the win-probability table says it is worth it.

Pitching changes: the pitcher on the mound is pulled with a probability that rises with the runs he has allowed and
the batters he has faced (fit from S11-S13, fit_pull); the replacement comes from the team's bullpen, weighted by
how much each pitcher has relieved this season.
"""
from __future__ import annotations

import glob
import json
import math
import os
import random
from bisect import bisect_right
from collections import defaultdict

import numpy as np

import key_moments_build as kmb
import offense_sim as osim

DATA = os.path.join("docs", "data")
INNINGS = 6
STEAL_RESULTS = set(kmb.NON_TURN_CODES)
HIT = set(kmb.HIT_CODES)
WALK = set(kmb.WALK_CODES)
STRIKEOUT = set(kmb.STRIKEOUT_CODES)
SAC = set(kmb.SAC_CODES)
SACFLY = set(kmb.SAC_FLY_CODES)
DP = set(kmb.DOUBLE_PLAY_CODES)
TWO = set(kmb.TWO_BASE_CODES)
THREE = set(kmb.THREE_BASE_CODES)
BAT_KEYS = ("pa", "ab", "h", "2b", "3b", "hr", "bb", "k", "sf", "gidp", "rbi", "r", "sb", "cs")
PIT_KEYS = ("bf", "outs", "h", "hr", "bb", "k", "r")
_BRC_CODE = osim._BRC_CODE


# ------------------------------------------------------------------------------------------------ data
def regular_cutoff(season: int) -> int:
    return 14          # regular season sessions since S3


def load_builds() -> dict:
    with open(os.path.join(DATA, "builds.json"), encoding="utf-8") as fh:
        b = json.load(fh)
    cols = b["cols"]
    return {(r[0], r[1]): dict(zip(cols, r)) for r in b["rows"]}


def season_plays(season: int, archive_seasons=(11, 12)) -> list[dict]:
    pat = os.path.join(DATA, f"s{season:02d}", "plays_*.json") if season in archive_seasons else os.path.join(DATA, "plays_*.json")
    out = []
    for f in sorted(glob.glob(pat)):
        with open(f, encoding="utf-8") as fh:
            for p in json.load(fh):
                if p.get("result") is not None and p["session_number"] <= regular_cutoff(season):
                    out.append(p)
    return out


def hitter_build(b: dict) -> tuple:
    return (b["hand"], b["con"], b["eye"], b["pwr"], b["spd"])


def pitcher_of(b: dict) -> osim.Pitcher:
    return osim.Pitcher(b["hand"], b["mov"], b["cmd"], b["vel"], b["awr"], b.get("name", ""))


def games_from_plays(plays: list[dict]) -> dict:
    """game_code -> {'plays': [...sorted], 'away': abbr, 'home': abbr}."""
    g: dict = {}
    for p in sorted(plays, key=lambda p: p["play_num"]):
        e = g.setdefault(p["game_code"], {"plays": [], "away": p["away_team_abbr"], "home": p["home_team_abbr"]})
        e["plays"].append(p)
    return g


def lineups_and_starters(game: dict) -> dict:
    """{'away'/'home': {'order': [batter ids x9], 'start': pitcher id}} read from the plays (first nine batters; first pitcher)."""
    res = {}
    for side in ("away", "home"):
        order, start = [], None
        for p in game["plays"]:
            bat_is_home = bool(p["batting_is_home"])
            if (side == "home") == bat_is_home and p["result"] not in STEAL_RESULTS and p.get("batter_id") and p["batter_id"] not in order and len(order) < 9:
                order.append(p["batter_id"])
            if (side == "home") != bat_is_home and start is None and p.get("pitcher_id"):
                start = p["pitcher_id"]
        res[side] = {"order": order, "start": start}
    return res


# ------------------------------------------------------------------------------------------------ pulling a pitcher
def fit_pull(plays_by_game: dict, iters: int = 25) -> list[float]:
    """Logistic hazard: P(the pitcher is replaced before the next batter) from [1, runs allowed, batters faced, innings pitched-ish].
    Fit by Newton steps on every plate appearance decision point."""
    X, y = [], []
    for g in plays_by_game.values():
        byteam = defaultdict(list)
        for p in g["plays"]:
            if p["result"] in STEAL_RESULTS:
                continue
            byteam[p["def_team_abbr"]].append(p)
        for pl in byteam.values():
            cur, bf, runs = None, 0, 0
            for i, p in enumerate(pl[:-1]):
                if cur is None or p["pitcher_id"] != cur:
                    cur, bf, runs = p["pitcher_id"], 0, 0
                bf += 1
                runs += p.get("runs") or 0
                nxt = pl[i + 1]
                X.append((1.0, min(runs, 7), bf / 10.0))
                y.append(1.0 if nxt["pitcher_id"] != cur else 0.0)
    X = np.asarray(X)
    y = np.asarray(y)
    w = np.zeros(X.shape[1])
    w[0] = -3.0
    for _ in range(iters):
        z = X @ w
        pr = 1 / (1 + np.exp(-z))
        g = X.T @ (y - pr) - 1e-3 * w
        H = (X * (pr * (1 - pr))[:, None]).T @ X + 1e-3 * np.eye(len(w))
        w = w + np.linalg.solve(H, g)
    return [float(v) for v in w]


def pull_prob(w, runs: int, bf: int) -> float:
    z = w[0] + w[1] * min(runs, 7) + w[2] * bf / 10.0
    return 1 / (1 + math.exp(-z))


# ------------------------------------------------------------------------------------------------ swing difference and called games
NO_DIFF = {"bAuto", "IBB", "AutoK", "AutoBB", "pAuto", "cAuto"}
NO_TURN_DIFF = NO_DIFF | set(kmb.NON_TURN_CODES)
DIFF_BIN = 25


def fit_diff(plays_by_game: dict, blend: float = 0.5) -> dict:
    """The sheet's ranges are cut on the circular difference between pitch and swing. The offense lab assumes it is uniform
    (two independent uniform numbers); real swings land a little closer than that (about 10% more of them in the best
    range, more with runners on), so the weights are fit from the real diffs: 25-wide bins, one fit for bases empty and
    one for runners on, uniform inside a bin. Returns {'empty': w, 'on': w}, each 501 weights."""
    ring = np.asarray(osim.ring_weights())
    out = {}
    for name in ("empty", "on"):
        cnt = np.zeros(21)
        for g in plays_by_game.values():
            for p in g["plays"]:
                if p["result"] in STEAL_RESULTS or p["result"] in NO_DIFF or p.get("diff") is None or not p.get("pitch") or not p.get("swing"):
                    continue
                if (p["obc_before"] == "000") != (name == "empty"):
                    continue
                cnt[min(p["diff"] // DIFF_BIN, 20)] += 1
        w = np.zeros(501)
        for b in range(21):
            lo, hi = b * DIFF_BIN, min(b * DIFF_BIN + DIFF_BIN, 501)
            if b == 20:
                lo, hi = 500, 501
            seg = ring[lo:hi]
            w[lo:hi] = (cnt[b] / max(cnt.sum(), 1)) * seg / seg.sum()
        base = ring / ring.sum()
        out[name] = (1 - blend) * base + blend * w        # shrunk toward uniform: the backtest sits between the two
    return out


# ------------------------------------------------------------------------------------------------ the sampler
class Sampler:
    def __init__(self, pull_w, seed: int = 1, diff_w: dict | None = None, called: float = 0.0, steals: bool = True, steal_k: float = 0.4):
        """diff_w = fit_diff(...) (None: the uniform assumption); called = share of games that end after 5 innings."""
        self.models = ({False: osim.OffenseModel(diff_weights=list(diff_w["empty"])), True: osim.OffenseModel(diff_weights=list(diff_w["on"]))}
                       if diff_w else {False: osim.OffenseModel(), True: None})
        if self.models[True] is None:
            self.models[True] = self.models[False]
        self.model = self.models[False]
        self.brc = self.model.brc
        self.pull_w = pull_w
        self.called = called
        self.steals = steals
        self.steal_k = steal_k        # share of worth-it steals actually tried (real teams run about 40% of them)
        self.plain = osim.OffenseModel()          # uniform diff: the steal roll is its own draw
        self.wp = self.plain.wp                   # win_probability_table.csv, the table MLN Gameday uses
        self._steal: dict = {}
        self.rng = random.Random(seed)
        self._cum: dict = {}

    def _dist(self, batter: tuple, pit: tuple, outs: int, speeds: tuple):
        on = any(x is not None for x in speeds)
        key = (batter, pit, outs, speeds)
        d = self._cum.get(key)
        if d is None:
            ranges = self.models[on]._pa_single(batter, pit, outs, speeds)
            bounds = self.models[on]._pa_bounds[(batter, pit, outs, speeds, False)]
            names = [n for n, _ in ranges]
            acc, c = 0.0, []
            for _, p in ranges:
                acc += p
                c.append(acc)
            c[-1] = 1.0
            d = (c, names, bounds, self.models[on].diff_cdf)
            self._cum[key] = d
        return d

    def _steal_choice(self, rem: int, outs: int, bases: list, lead: int, spd: int, awr: int):
        """(safe result, caught result, P(safe)) when a steal beats the state's win probability, else None. With a runner
        on 2nd it is the runner on 2nd who goes (the runner on 1st moves up either way); only with 1st taken it is a steal
        of 2nd; a runner on 3rd never goes home. Same call and table as the offense lab's 'wp' mode."""
        occ = (bases[0] >= 0, bases[1] >= 0, bases[2] >= 0)
        names = osim.steal_names(occ)
        if not names:
            return None
        key = (rem, outs, occ, lead, spd, awr)
        if key in self._steal:
            return self._steal[key]
        sb, cs, base = names
        p = float(self.plain.diff_cdf[osim.steal_safe_range(base, spd, awr, 3) + 1])
        brc = _BRC_CODE[occ]
        def val(res):
            _, rt, runs, eo = self.brc[(outs, brc, res)]
            new = (any(t == 1 for t in rt), any(t == 2 for t in rt), any(t == 3 for t in rt))
            return self.plain.wp_after(rem, eo, f"{int(new[2])}{int(new[1])}{int(new[0])}", lead + runs)
        now = self.plain.wp_after(rem, outs, f"{int(occ[2])}{int(occ[1])}{int(occ[0])}", lead)
        ch = (sb, cs, p) if p * val(sb) + (1 - p) * val(cs) > now else None
        self._steal[key] = ch
        return ch

    def play(self, teams: dict, start: dict | None = None) -> dict:
        """Sample one game. teams[side] = {'hit': [(id, build, spd) x9], 'pit0': (id, key), 'pen': [(w, id, key)],
        'order_start': int}. Returns per-player tallies and the score. `start` resumes a game in progress:
        {'inning','half','outs','bases':[b1,b2,b3 as lineup idx or -1],'score':[away,home],'idx':{side:next batter idx},
         'pit':{side:(id,key,runs,bf,used_ids)}} (see Live in the build; unused by the backtest)."""
        rng = self.rng
        innings_n = INNINGS - 1 if (self.called and not start and rng.random() < self.called) else INNINGS
        brc_t = self.brc
        pull_w = self.pull_w
        bat = {s: [] for s in ("away", "home")}
        tally = defaultdict(lambda: defaultdict(int))
        ptally = defaultdict(lambda: defaultdict(int))
        csd = {"away": 0, "home": 0}                    # runners the fielding side threw out stealing (the Records tab's catcher marks)
        nxt = {"away": 0, "home": 0}
        pit = {}
        for s in ("away", "home"):
            pid, key = teams[s]["pit0"]
            pit[s] = {"id": pid, "key": key, "runs": 0, "bf": 0, "used": {pid}}
        score = {"away": 0, "home": 0}
        inning, half = 1, "top"
        if start:
            inning, half = start["inning"], start["half"]
            score = dict(start["score"])
            nxt = dict(start["idx"])
            pit = {s: dict(v, used=set(v["used"])) for s, v in start["pit"].items()}
        first = True
        halfs = []
        # decisions: the stints of each side's pitchers and every score change (see _decide)
        stints = {}
        for sd_ in ("away", "home"):
            oth = "home" if sd_ == "away" else "away"
            fresh = not start or len(pit[sd_]["used"]) <= 1
            pre = 0 if (not start or fresh and not pit[sd_]["bf"]) else int(round(pit[sd_]["bf"] * 0.68))
            stints[sd_] = [{"id": pit[sd_]["id"], "enter": score[sd_] - score[oth] if start else 0, "leave": None, "st": fresh, "pre": pre}]
        events = [(score["away"], score["home"], pit["away"]["id"], pit["home"]["id"], [])]
        while True:
            bats = "away" if half == "top" else "home"
            fld = "home" if half == "top" else "away"
            team = teams[bats]
            hit = team["hit"]
            if first and start:
                outs, bases = start["outs"], list(start["bases"])
            else:
                outs, bases = 0, [-1, -1, -1]
            first = False
            who_owner = {}          # lineup idx -> pitcher id charged if he scores
            for ix in bases:
                if ix >= 0:
                    who_owner[ix] = start["owner"].get(ix) if start and start.get("owner") else pit[fld]["id"]
            lead_needed = half == "bottom" and inning >= innings_n
            ended = False
            r0 = score[bats]
            rem = 2 if half == "top" else 1
            if inning <= innings_n:
                rem = 2 * (innings_n - inning + 1) - (1 if half == "bottom" else 0)
            while outs < 3:
                b = nxt[bats]
                bid, bbuild, _ = hit[b]
                pc = pit[fld]
                # a steal, when the win-probability table says it is worth it (repeats while it stays worth it)
                if self.steals and (bases[0] >= 0 or bases[1] >= 0):
                    ch = self._steal_choice(rem, outs, bases, score[bats] - score[fld], hit[bases[1] if bases[1] >= 0 else bases[0]][2], pc["key"][4])
                    if ch is not None and rng.random() < self.steal_k:
                        sb_n, cs_n, psafe = ch
                        res = sb_n if rng.random() < psafe else cs_n
                        brc = _BRC_CODE[(bases[0] >= 0, bases[1] >= 0, bases[2] >= 0)]
                        _, rt, runs, eo = brc_t[(outs, brc, res)]
                        lead_ix = bases[1] if bases[1] >= 0 else bases[0]
                        tally[hit[lead_ix][0]]["sb" if res.startswith("SB") else "cs"] += 1
                        if res.startswith("CS"):
                            csd[fld] += 1
                        sown = []
                        for tok, ix in zip(rt, bases):
                            if ix >= 0 and tok == 4:
                                tally[hit[ix][0]]["r"] += 1
                                ptally[who_owner.get(ix, pc["id"])]["r"] += 1
                                sown.append(who_owner.get(ix, pc["id"]))
                        if runs:
                            pc["runs"] += runs
                            score[bats] += runs
                            events.append((score["away"], score["home"], pit["away"]["id"], pit["home"]["id"], sown[::-1]))
                        ptally[pc["id"]]["outs"] += max(0, eo - outs) if eo <= 3 else 0
                        if eo >= 3:
                            outs = 3
                            break
                        outs = eo
                        new = [-1, -1, -1]
                        for tok, ix in zip(rt, bases):
                            if ix >= 0 and tok in (1, 2, 3):
                                new[tok - 1] = ix
                        bases = new
                        if lead_needed and score["home"] > score["away"]:
                            ended = True
                            break
                        continue
                # pulled?
                if pc["bf"] and teams[fld]["pen"]:
                    if rng.random() < pull_prob(pull_w, pc["runs"], pc["bf"]):
                        pool = [x for x in teams[fld]["pen"] if x[1] not in pc["used"]]
                        if pool:
                            tot = sum(x[0] for x in pool)
                            u, acc = rng.random() * tot, 0.0
                            pick = pool[-1]
                            for x in pool:
                                acc += x[0]
                                if u < acc:
                                    pick = x
                                    break
                            pc["used"].add(pick[1])
                            stints[fld][-1]["leave"] = score[fld] - score[bats]
                            pc.update(id=pick[1], key=pick[2], runs=0, bf=0)
                            stints[fld].append({"id": pick[1], "enter": score[fld] - score[bats], "leave": None, "st": False, "pre": 0})
                runner_spd = tuple(hit[ix][2] if ix >= 0 else None for ix in bases)
                brc = _BRC_CODE[(bases[0] >= 0, bases[1] >= 0, bases[2] >= 0)]
                cum, names, bnds, dcdf = self._dist(bbuild, pc["key"], outs, runner_spd)
                ri = bisect_right(cum, rng.random()) if len(names) > 1 else 0
                res = names[ri]
                bt, rt, runs, eo = brc_t[(outs, brc, res)]
                t = tally[bid]
                pt = ptally[pc["id"]]
                t["pa"] += 1
                pt["bf"] += 1
                if res not in NO_TURN_DIFF:                 # the pitch-swing difference of this swing, drawn inside the range that came up (DPA / DBF)
                    lo, hi = bnds[ri]
                    a0 = dcdf[lo]
                    k = int(np.searchsorted(dcdf, a0 + rng.random() * (dcdf[hi + 1] - a0), side="right")) - 1
                    dv = min(max(k, lo), hi)
                    t["ds"] += dv
                    t["dn"] += 1
                    pt["ds"] += dv
                    pt["dn"] += 1
                if res not in WALK and res not in SAC:
                    t["ab"] += 1
                if res in HIT:
                    t["h"] += 1
                    pt["h"] += 1
                    if res in TWO:
                        t["2b"] += 1
                    elif res in THREE:
                        t["3b"] += 1
                    elif res == "HR":
                        t["hr"] += 1
                        pt["hr"] += 1
                if res in WALK:
                    t["bb"] += 1
                    pt["bb"] += 1
                elif res in STRIKEOUT:
                    t["k"] += 1
                    pt["k"] += 1
                if res in SACFLY:
                    t["sf"] += 1
                if res in DP:
                    t["gidp"] += 1
                    pt["dp"] += 1
                t["rbi"] += runs
                pt["outs"] += max(0, eo - outs) if eo <= 3 else 0
                # who scored
                if runs:
                    scorers = []
                    if bt == 4:
                        scorers.append(b)
                    for tok, ix in zip(rt, bases):
                        if ix >= 0 and tok == 4:
                            scorers.append(ix)
                    owners_ = []
                    for ix in scorers:
                        tally[hit[ix][0]]["r"] += 1
                        owner = pc["id"] if ix == b else who_owner.get(ix, pc["id"])
                        ptally[owner]["r"] += 1
                        owners_.append(owner)
                    pc["runs"] += runs if True else 0
                score[bats] += runs
                if runs:
                    events.append((score["away"], score["home"], pit["away"]["id"], pit["home"]["id"], owners_[::-1] if bt == 4 else owners_[::-1]))
                pc["bf"] += 1
                nxt[bats] = (b + 1) % 9
                if eo >= 3:
                    outs = 3
                else:
                    outs = eo
                    new = [-1, -1, -1]
                    for tok, ix in zip((bt,) + tuple(rt), (b,) + tuple(bases)):
                        if ix >= 0 and tok in (1, 2, 3):
                            new[tok - 1] = ix
                    for ix in new:
                        if ix >= 0 and ix not in who_owner:
                            who_owner[ix] = pc["id"]
                    bases = new
                if lead_needed and score["home"] > score["away"]:
                    ended = True
                    break
            halfs.append((inning, half, score[bats] - r0))
            if ended:
                break
            # half over: is the game over?
            if half == "top":
                if inning >= innings_n and score["home"] > score["away"]:
                    break
                half = "bottom"
            else:
                if inning >= innings_n and score["home"] != score["away"]:
                    break
                inning += 1
                half = "top"
        for sd_ in stints:
            stints[sd_][-1]["leave"] = score[sd_] - score["home" if sd_ == "away" else "away"]
        self._decide(stints, events, score, ptally)
        return {"bat": tally, "pit": ptally, "score": score, "innings": inning, "halfs": halfs, "csd": csd}

    @staticmethod
    def _decide(stints, events, score, ptally):
        """W / L / SV / H into ptally, from what the league's own decisions follow on S11-S13 (102 games checked):
        the pitcher on the mound when the winners took the lead for good gets the win, unless he is the starter with fewer than
        9 outs (then the next pitcher); the loss goes to the pitcher charged with that go-ahead run (same starter rule, then the
        pitcher on the mound); the finisher gets a save entering with a lead of 1-2 (3 needs an inning, 4+ two); a reliever who
        enters with a lead of 1-3, gets an out and leaves still ahead gets a hold."""
        if score["away"] == score["home"]:
            return
        ws = "away" if score["away"] > score["home"] else "home"
        ls = "home" if ws == "away" else "away"
        mg = [(e[0] - e[1]) if ws == "away" else (e[1] - e[0]) for e in events]
        dec = 1
        for k in range(len(mg)):
            if mg[k] <= 0:
                dec = k + 1
        if dec >= len(events):
            return
        ev = events[dec]
        need = max(1, 1 - mg[dec - 1])

        def outs(sd, st):
            return ptally[st["id"]].get("outs", 0) + st["pre"]
        def pitcher_at(sd):
            return ev[2] if sd == "away" else ev[3]
        wst, lst = stints[ws], stints[ls]
        w = pitcher_at(ws)
        if wst[0]["id"] == w and wst[0]["st"] and outs(ws, wst[0]) < 9 and len(wst) > 1:
            w = wst[1]["id"]
        owners = ev[4]
        l = owners[need - 1] if 0 < need <= len(owners) else pitcher_at(ls)
        if lst[0]["id"] == l and lst[0]["st"] and outs(ls, lst[0]) < 9 and len(lst) > 1:
            l = pitcher_at(ls) if pitcher_at(ls) != l else lst[1]["id"]
        ptally[w]["w"] += 1
        ptally[l]["l"] += 1
        for j, st in enumerate(wst):
            if j == 0 and st["st"] or st["id"] == w:
                continue
            o = outs(ws, st)
            if j == len(wst) - 1:
                lead = st["enter"]
                if lead >= 1 and (lead <= 2 or (lead == 3 and o >= 3) or o >= 6):
                    ptally[st["id"]]["sv"] += 1
            elif 1 <= st["enter"] <= 3 and o >= 1 and (st["leave"] or 0) >= 1:
                ptally[st["id"]]["hd"] += 1
