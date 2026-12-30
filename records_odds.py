"""Odds for the Records tab: runs records_sim_season and turns its additions into, for each chaser, a table of
P(final value at least as good as v) the page can read against whatever mark the season slider leaves.

Supported: hitters' counting and rate marks (not DPA), pitchers' innings, strikeouts, walks, hits, home runs, earned runs and the
rate marks built from them (not wins, losses, saves, holds, double plays or DBF, which the sampler does not decide), and team marks
(not double plays induced). Earned runs are the simulated runs thinned by this season's earned share of runs.
"""
from __future__ import annotations

import math
import os
import sys

import numpy as np

SIM_N = int(os.environ.get("RECORDS_SIM_N", "1000"))
BAT_SIM = ("pa", "ab", "h", "2b", "3b", "hr", "bb", "k", "sf", "gidp", "rbi", "r", "sb", "cs")
PIT_SIM = ("outs", "h", "hr", "bb", "k")
BAT_OK = {"pa", "ab", "r", "h", "2b", "3b", "hr", "tb", "xbh", "rbi", "bb", "k", "sb", "cs", "gidp", "sf", "avg", "obp", "slg", "ops", "kpct", "bbpct"}
PIT_OK = {"ip", "k", "bb", "h", "hr", "er", "er6", "whip", "k6", "bb6", "hr6", "kbb"}
TEAM_OK = {"wpct", "rs", "ra", "diff", "sho_p", "sho_b", "h", "2b", "3b", "hr", "tb", "bb", "k", "sb", "cs", "gidp", "avg", "obp", "slg", "ops",
           "pk", "pbb", "ph", "phr", "per", "er6", "whip"}
POINTS = 24


class Odds:
    def __init__(self, remaining: int, er_share: float, n: int = SIM_N, seed: int = 11):
        import records_sim_season as S
        self.n = n
        self.inputs = S.Inputs()
        sim = S.SeasonSim(self.inputs, remaining, seed=seed)
        self.live = len(sim.live)
        self.bat, self.pit, self.team = sim.run(n)
        rng = np.random.default_rng(seed)
        self.er_share = er_share
        self.er = {}
        for pid, d in self.pit.items():
            self.er[pid] = rng.binomial(d["r"], er_share) if "r" in d else np.zeros(n, dtype=np.int32)
        self.er_team = {t: rng.binomial(d["p_r"], er_share) if "p_r" in d else np.zeros(n, dtype=np.int32) for t, d in self.team.items()}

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


def table(vals, ok, dr, integral):
    """[[v, P(final at least as good as v)], ...] ascending in v, over all runs (a run that misses the qualifier never counts)."""
    n = len(vals)
    good = np.asarray([v for v, o in zip(vals, ok) if o and v is not None], dtype=float)
    if good.size == 0:
        return None
    uniq = np.unique(np.round(good, 6))
    if uniq.size > POINTS:
        grid = np.unique(np.round(np.quantile(good, np.linspace(0, 1, POINTS)), 6))
    else:
        grid = uniq
    ge = (lambda v: float((good >= v - 2e-6).sum()) / n) if dr == "hi" else (lambda v: float((good <= v + 2e-6).sum()) / n)
    return [[float(v), round(ge(v), 4)] for v in grid]
