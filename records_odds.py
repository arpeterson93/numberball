"""Odds for the Records tab: runs records_sim_season and turns its additions into, for each chaser, a table of
P(final value at least as good as v) the page can read against whatever mark the season slider leaves.

Supported: hitters' counting and rate marks (not DPA), pitchers' innings, strikeouts, walks, hits, home runs, earned runs, double
plays induced, wins, losses, saves, holds (the sampler's decision rules, see records_sim.Sampler._decide) and the rate marks built
from them (not DBF), team marks, and a team's rookies added together. Earned runs are the simulated runs thinned by this
season's earned share of runs.
"""
from __future__ import annotations

import math
import os
import sys

import numpy as np

SIM_N = int(os.environ.get("RECORDS_SIM_N", "10000"))
BAT_SIM = ("pa", "ab", "h", "2b", "3b", "hr", "bb", "k", "sf", "gidp", "rbi", "r", "sb", "cs", "ds", "dn")
PIT_SIM = ("outs", "h", "hr", "bb", "k", "dp", "w", "l", "sv", "hd", "ds", "dn")
BAT_OK = {"csc", "pa", "ab", "r", "h", "2b", "3b", "hr", "tb", "xbh", "rbi", "bb", "k", "sb", "cs", "gidp", "sf", "avg", "obp", "slg", "ops", "kpct", "bbpct", "dpa"}
PIT_OK = {"ip", "k", "bb", "h", "hr", "er", "er6", "whip", "k6", "bb6", "hr6", "kbb", "w", "l", "sv", "hd", "dp", "dbf"}
TEAM_OK = {"csc", "wpct", "rs", "ra", "diff", "sho_p", "sho_b", "h", "2b", "3b", "hr", "tb", "bb", "k", "sb", "cs", "gidp", "avg", "obp", "slg", "ops",
           "pk", "pbb", "ph", "phr", "per", "pdp", "er6", "whip"}
POINTS = 24


def _plain(dd):
    return {k: {kk: np.asarray(vv) for kk, vv in d.items()} for k, d in dd.items()}


def _work(args):
    remaining, n, seed = args
    import records_sim_season as S
    sim = S.SeasonSim(S.Inputs(), remaining, seed=seed)
    bat, pit, team = sim.run(n)
    return _plain(bat), _plain(pit), _plain(team), sorted({t for x in sim.live for t in (x[0], x[1])}), sorted(sim.known_bat), sorted(sim.known_pit)


def _merge(parts, sizes):
    out = {}
    for idx, part in enumerate(parts):
        for k, d in part.items():
            o = out.setdefault(k, {})
            for kk in d:
                if kk not in o:
                    o[kk] = [np.zeros(sz, dtype=np.int32) for sz in sizes]
                o[kk][idx] = d[kk]
    return {k: {kk: np.concatenate(v) for kk, v in d.items()} for k, d in out.items()}


def run_sim(remaining: int, n: int, seed: int):
    """The season simulator over n finishes; split over several processes for a large n."""
    workers = min(os.cpu_count() or 1, int(os.environ.get("RECORDS_SIM_PROCS", "6")))
    if n < 2000 or workers < 2:
        import records_sim_season as S
        sim = S.SeasonSim(S.Inputs(), remaining, seed=seed)
        bat, pit, team = sim.run(n)
        return bat, pit, team, sorted({t for x in sim.live for t in (x[0], x[1])}), sorted(sim.known_bat), sorted(sim.known_pit)
    from concurrent.futures import ProcessPoolExecutor
    sizes = [n // workers + (1 if i < n % workers else 0) for i in range(workers)]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        res = list(ex.map(_work, [(remaining, sz, seed + 1000 * i) for i, sz in enumerate(sizes)]))
    return (_merge([r[0] for r in res], sizes), _merge([r[1] for r in res], sizes), _merge([r[2] for r in res], sizes), res[0][3], res[0][4], res[0][5])


class Odds:
    def __init__(self, remaining: int, er_share: float, n: int = SIM_N, seed: int = 11):
        import records_sim_season as S
        self.n = n
        self.inputs = S.Inputs()
        self.bat, self.pit, self.team, self.live_teams, kb, kp = run_sim(remaining, n, seed)
        self.known_bat, self.known_pit = set(kb), set(kp)
        self.live = len(self.live_teams) // 2
        rng = np.random.default_rng(seed)
        self.er_share = er_share
        self.er = {}
        for pid, d in self.pit.items():
            self.er[pid] = rng.binomial(d["r"], er_share) if "r" in d else np.zeros(n, dtype=np.int32)
        self.er_team = {t: rng.binomial(d["p_r"], er_share) if "p_r" in d else np.zeros(n, dtype=np.int32) for t, d in self.team.items()}
        self.csc = {}                                # pid -> runners he catches out stealing, in every finish (set_catchers)

    def set_catchers(self, shares):
        """shares: team -> {pid: that catcher's share of the team's runners caught stealing so far this season}. The simulation counts the
        team's throw-outs; they are split between its catchers by those shares (one at a time, so they never add past the team's total)."""
        rng = np.random.default_rng(23)
        for t, sh in shares.items():
            d = self.team.get(t)
            if d is None or "b_csc" not in d or not sh:
                continue
            left, rest = d["b_csc"].astype(np.int64), 1.0
            for pid, s in sorted(sh.items(), key=lambda x: -x[1]):
                p = min(1.0, s / rest) if rest > 1e-9 else 0.0
                x = rng.binomial(left, p)
                self.csc[pid] = x.astype(np.int32)
                left = left - x
                rest -= s

    # ---- every simulated finish at once, as columns (the builder evaluates each distinct row once)
    def played(self, side, pid):
        """(mask of the finishes in which he played in a game whose lineup is not set yet, share of finishes) - or None when his
        chance should not be read "if he plays": he is already in a game that is on or posted, or he barely ever plays."""
        d = (self.bat if side == "b" else self.pit).get(pid)
        if d is None or "_u" not in d or pid in (self.known_bat if side == "b" else self.known_pit):
            return None
        m = d["_u"] > 0
        return (m, float(m.mean())) if m.sum() >= 100 else None

    def bat_cols(self, pid):
        d = self.bat.get(pid)
        if d is None:                                         # not in any simulated lineup: he does not play again, his line stays as it is
            c = {k: np.zeros(self.n, dtype=np.int32) for k in BAT_SIM}
            c["csc"] = self.csc.get(pid, np.zeros(self.n, dtype=np.int32))
            return c
        c = {k: d[k] for k in BAT_SIM if k in d}
        c["csc"] = self.csc.get(pid, np.zeros(self.n, dtype=np.int32))
        return c

    def pit_cols(self, pid):
        d = self.pit.get(pid)
        if d is None:
            c = {k: np.zeros(self.n, dtype=np.int32) for k in PIT_SIM}
            c["er"] = np.zeros(self.n, dtype=np.int32)
            return c
        c = {k: d[k] for k in PIT_SIM if k in d}
        c["er"] = self.er[pid]
        return c

    def team_cols(self, t):
        d = self.team.get(t)
        if d is None:
            return None
        c = {"g": d["g"], "w": d["w"], "l": d["l"], "rs": d["rs"], "ra": d["ra"], "sho_p": d["sho_p"], "sho_b": d["sho_b"]}
        for k in BAT_SIM:
            if "b_" + k in d:
                c["b_" + k] = d["b_" + k]
        for k in PIT_SIM:
            if "p_" + k in d:
                c["p_" + k] = d["p_" + k]
        c["p_er"] = self.er_team[t]
        if "b_csc" in d:
            c["b_csc"] = d["b_csc"]
        return c

    def league_cols(self):
        """Every team's simulated columns added together: the league as one team (the Records tab's League marks). Games are team-games."""
        if getattr(self, "_lg", None) is None:
            out = {}
            for t in self.team:
                for k, v in self.team_cols(t).items():
                    out[k] = out[k] + v if k in out else v.astype(np.int32).copy()
            self._lg = out
        return self._lg

    # ---- rows for one simulated finish
    def bat_row(self, pid, i):
        d = self.bat.get(pid)
        return None if d is None else {k: int(d[k][i]) for k in BAT_SIM if k in d}

    def pit_row(self, pid, i):
        d = self.pit.get(pid)
        if d is None:
            return None
        r = {k: int(d[k][i]) for k in PIT_SIM if k in d}
        r["er"] = int(self.er[pid][i])
        return r

    def team_row(self, t, i):
        d = self.team.get(t)
        if d is None:
            return None, 0
        g = int(d["g"][i])
        bat = {k: int(d["b_" + k][i]) for k in BAT_SIM if "b_" + k in d}
        pit = {k: int(d["p_" + k][i]) for k in PIT_SIM if "p_" + k in d}
        pit["er"] = int(self.er_team[t][i])
        return {"w": int(d["w"][i]), "l": int(d["l"][i]), "rs": int(d["rs"][i]), "ra": int(d["ra"][i]), "sho_p": int(d["sho_p"][i]), "sho_b": int(d["sho_b"][i]),
                "bat": bat, "pit": pit}, g


def eval_rows(cols, f):
    """f(row dict) for every simulated finish, evaluated once per distinct row. Returns two lists, values and ok flags."""
    names = list(cols)
    all_names = list(names)
    n = len(cols[names[0]]) if names else 0
    if not names:
        return [], []
    # keep only the columns the statistic reads (checked by nudging each one on a few rows), so far fewer rows are distinct
    probe = [0, n // 2, n - 1]

    def at(i, bump=None):
        row = {k: int(cols[k][i]) for k in names}
        if bump:
            row[bump] += 5
        r = f(row)
        return (None if r[0] is None else round(float(r[0]), 9), bool(r[1]))
    base = [at(i) for i in probe]
    names = [k for k in names if any(at(i, k) != b for i, b in zip(probe, base))] or names[:1]
    cols = {k: cols[k] for k in names}
    M = np.stack([np.asarray(cols[k]) for k in names], axis=1)
    u, inv = np.unique(M, axis=0, return_inverse=True)
    zero = {k: 0 for k in all_names}
    res = [f({**zero, **{k: int(v) for k, v in zip(names, row)}}) for row in u]
    inv = np.asarray(inv).reshape(-1)
    uv = np.array([np.nan if r[0] is None else float(r[0]) for r in res])
    uo = np.array([bool(r[1]) and r[0] is not None for r in res])
    return uv[inv], uo[inv]


def cap_table(tab, now, cap):
    """Drop the points past what is possible (now + cap): the page reads anything beyond the last point as 0%."""
    if not tab or cap is None or now is None:
        return tab
    return [p for p in tab if p[0] <= now + cap + 1e-9] or tab[:1]


def table(vals, ok, dr, integral):
    """[[v, P(final at least as good as v)], ...] ascending in v, over all runs (a run that misses the qualifier never counts)."""
    vals = np.asarray(vals, dtype=float)
    ok = np.asarray(ok, dtype=bool)
    n = len(vals)
    good = vals[ok & ~np.isnan(vals)]
    if good.size == 0:                      # never counts in any finish (e.g. a rate mark that cannot qualify in the games left): 0%
        return [[0.0, 0.0]]
    uniq = np.unique(np.round(good, 6))
    if uniq.size > POINTS:
        grid = np.unique(np.round(np.quantile(good, np.linspace(0, 1, POINTS)), 6))
    else:
        grid = uniq
    ge = (lambda v: float((good >= v - 2e-6).sum()) / n) if dr == "hi" else (lambda v: float((good <= v + 2e-6).sum()) / n)
    return [[float(v), round(ge(v), 4)] for v in grid]
