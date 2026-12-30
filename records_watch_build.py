"""Record watch: which MLN regular-season records could fall before the regular season ends.

Reads the files career_build.py already writes (docs/data/career/totals.json, career/p/<id>.json game logs,
records.json team games, the season rosters for rookie flags) and writes docs/data/records_watch.json for
docs/tools/records/.

Scope
  - Regular season only (postseason rows and "<n>p" season keys are skipped).
  - Individual and rookie single-season marks, team single-season marks; batting and pitching; counting and rate.
  - A rookie is the first season a player has a game line (rookie_tags.py). Season 1 counts for individual rookie marks, but
    is skipped for rookie-team marks (every founding player is a rookie there, so a team's counting totals are sky-high).
  - Rate stats need the site's qualifiers (accomplishments_build.py): hitters 2.067 PA per team game, pitchers
    1.25 IP (3.75 outs) per team game, both rounded up (MLN Reference's), judged at the end of the regular season.
  - "Prior record" is the best mark through the last finished season; the current season is then compared to it,
    so marks already tied or broken this year show up too.

In range
  A chaser is listed when one more team game could take it to (or past) the mark: some recent game of the player's own,
  or a league game of the same kind from the last few seasons as good as the top 10% of them (LG_TOP), added to the current
  line would reach it. No odds are attached. Rookie-team marks add every rookie on a team together (batting lines, or pitching lines) for the season.

Runs from the repo root: python records_watch_build.py
"""
from __future__ import annotations

import glob
import json
import math
import os
import re
from datetime import datetime, timezone
import sys
try:
    import numpy as np
except ImportError:      # the chances need it, the marks do not
    np = None
from collections import Counter, defaultdict

try:
    import records_odds
except Exception:                  # numpy / scipy missing: the page just has no chances
    records_odds = None

DATA = os.path.join("docs", "data")
OUT = os.path.join(DATA, "records_watch.json")
OUT_ODDS = os.path.join(DATA, "records_odds.json")
# Every abbreviation a franchise has used, oldest first (same list as career_build.FRANCHISES)
FRANCHISES = [
    ["ACP"], ["GHG"], ["MAL", "OGO", "RLY"], ["POR"], ["CIN", "ASS"], ["HMH"], ["REK", "OO"], ["SMD"],
    ["LPJ", "BBG", "BBEG"], ["VAN", "HFX"], ["SUN"], ["GRZ"], ["KYM", "CAR"], ["OAK", "SHH", "BUF", "KC"],
    ["BFB", "MIA"], ["NO", "RC"],
]
REG_GAMES = 14            # regular season length since S3 (S1 was 12, S2 16)
PA_PER_G, OUTS_PER_G = 2.067, 3.75      # MLN Reference's qualifiers: hitters 2.067 PA, pitchers 1.25 IP (3.75 outs) per team game, rounded up
# "One act away" (individual and rookie marks): whoever one more act could take to the record is in range, whatever the league-game rule says.
# A counting mark is +1 for one event, more where one play is worth more; a rate mark is its best case over one more plate appearance / out.
ACT_SIZE = {("b", "tb"): 4, ("b", "rbi"): 4, ("p", "ip"): 1 / 3}
ACT_ROWS = {
    "b": [{"pa": 1, "ab": 1, "h": 1, "hr": 1}, {"pa": 1, "bb": 1}, {"pa": 1, "ab": 1}, {"pa": 1, "ab": 1, "k": 1}],
    "p": [{"outs": 1}, {"outs": 1, "k": 1}],
}
DIST_P = (0, .1, .2, .3, .4, .5, .6, .7, .8, .9, .95, .98)     # the quantiles shipped per mark (see dist_points)
LG_TOP = 0.10      # league games count as a possible final game only up to this top share of them (0 = the single best)
GROUP_MIN = {"b": 3, "p": 2}   # a team's rookies only get a rate mark with at least this many hitters / pitchers who played...
GROUP_MULT = 2                  # ...and this many times the usual per-game qualifier between them
CAND_KEEP = 8            # chasers shipped per mark (the page filters them against whatever record the slider leaves)
RECENT = 2                # own games drawn from the last N seasons (current included)
LEAGUE_SEASONS = 3


def _load(p):
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------- stat catalogue
def _tb(d):
    return d.get("h", 0) + d.get("2b", 0) + 2 * d.get("3b", 0) + 3 * d.get("hr", 0)


def _avg(d):
    return d.get("h", 0) / d["ab"] if d.get("ab") else None


def _obp(d):
    den = d.get("ab", 0) + d.get("bb", 0) + d.get("sf", 0)
    return (d.get("h", 0) + d.get("bb", 0)) / den if den else None


def _slg(d):
    return _tb(d) / d["ab"] if d.get("ab") else None


def _ops(d):
    o, s = _obp(d), _slg(d)
    return o + s if o is not None and s is not None else None


def _dx(d):
    """DPA (hitters) / DBF (pitchers): the average pitch-swing difference per plate appearance / batter faced."""
    return d.get("ds", 0) / d["dn"] if d.get("dn") else None


def _ip(d):
    return d.get("outs", 0) / 3


def _r6(key):
    return lambda d: (d.get(key, 0) * 18 / d["outs"]) if d.get("outs") else None


# (key, label, fn, directions, rate?)   directions: "hi" most / best-high, "lo" fewest / best-low
BAT = [
    ("pa", "Plate appearances", lambda d: d.get("pa", 0), ["hi"], False),
    ("ab", "At-bats", lambda d: d.get("ab", 0), ["hi"], False),
    ("r", "Runs", lambda d: d.get("r", 0), ["hi"], False),
    ("h", "Hits", lambda d: d.get("h", 0), ["hi"], False),
    ("2b", "Doubles", lambda d: d.get("2b", 0), ["hi"], False),
    ("3b", "Triples", lambda d: d.get("3b", 0), ["hi"], False),
    ("hr", "Home runs", lambda d: d.get("hr", 0), ["hi"], False),
    ("tb", "Total bases", _tb, ["hi"], False),
    ("xbh", "Extra-base hits", lambda d: d.get("2b", 0) + d.get("3b", 0) + d.get("hr", 0), ["hi"], False),
    ("rbi", "RBI", lambda d: d.get("rbi", 0), ["hi"], False),
    ("bb", "Walks", lambda d: d.get("bb", 0), ["hi"], False),
    ("k", "Strikeouts", lambda d: d.get("k", 0), ["hi"], False),
    ("sb", "Stolen bases", lambda d: d.get("sb", 0), ["hi"], False),
    ("cs", "Caught stealing", lambda d: d.get("cs", 0), ["hi"], False),
    ("gidp", "Grounded into DP", lambda d: d.get("gidp", 0), ["hi"], False),
    ("sf", "Sacrifice flies", lambda d: d.get("sf", 0), ["hi"], False),
    ("avg", "Batting average", _avg, ["hi"], True),
    ("obp", "On-base %", _obp, ["hi"], True),
    ("slg", "Slugging %", _slg, ["hi"], True),
    ("ops", "OPS", _ops, ["hi"], True),
    ("dpa", "DPA", _dx, ["lo"], True),
    ("kpct", "Strikeout rate (K/PA)", lambda d: d.get("k", 0) / d["pa"] if d.get("pa") else None, ["hi", "lo"], True),
    ("bbpct", "Walk rate (BB/PA)", lambda d: d.get("bb", 0) / d["pa"] if d.get("pa") else None, ["hi"], True),
    ("csc", "Runners caught stealing", lambda d: d.get("csc", 0), ["hi"], False),      # as the catcher; shown with the pitching marks (FIELD_KEYS)
]
PIT = [
    ("w", "Wins", lambda d: d.get("w", 0), ["hi"], False),
    ("l", "Losses", lambda d: d.get("l", 0), ["hi"], False),
    ("sv", "Saves", lambda d: d.get("sv", 0), ["hi"], False),
    ("hd", "Holds", lambda d: d.get("hd", 0), ["hi"], False),
    ("ip", "Innings pitched", _ip, ["hi"], False),
    ("k", "Strikeouts", lambda d: d.get("k", 0), ["hi"], False),
    ("bb", "Walks allowed", lambda d: d.get("bb", 0), ["hi"], False),
    ("h", "Hits allowed", lambda d: d.get("h", 0), ["hi"], False),
    ("hr", "Home runs allowed", lambda d: d.get("hr", 0), ["hi"], False),
    ("er", "Earned runs", lambda d: d.get("er", 0), ["hi"], False),
    ("dp", "Double plays induced", lambda d: d.get("dp", 0), ["hi"], False),
    ("er6", "ER6", _r6("er"), ["lo"], True),
    ("whip", "WHIP", lambda d: (d.get("h", 0) + d.get("bb", 0)) * 3 / d["outs"] if d.get("outs") else None, ["lo"], True),
    ("k6", "K/6", _r6("k"), ["hi"], True),
    ("bb6", "BB/6", _r6("bb"), ["lo"], True),
    ("hr6", "Home runs per 6 IP", _r6("hr"), ["lo"], True),
    ("dbf", "DBF", _dx, ["hi"], True),
    ("kbb", "K/BB", lambda d: d.get("k", 0) / d["bb"] if d.get("bb") else None, ["hi"], True),
]
# team lines: bat.* / pit.* are the team's batting and pitching totals; rs/ra/w/l/g from the team-game rows
TEAM = [
    ("wpct", "Winning percentage", lambda d: d["w"] / d["g"] if d["g"] else None, ["hi", "lo"], False),
    ("rs", "Runs scored", lambda d: d["rs"], ["hi", "lo"], False),
    ("ra", "Runs allowed", lambda d: d["ra"], ["hi", "lo"], False),
    ("diff", "Run differential", lambda d: d["rs"] - d["ra"], ["hi", "lo"], False),
    ("sho_p", "Shutouts pitched", lambda d: d["sho_p"], ["hi"], False),
    ("sho_b", "Times shut out", lambda d: d["sho_b"], ["hi"], False),
    ("h", "Hits", lambda d: d["bat"].get("h", 0), ["hi", "lo"], False),
    ("2b", "Doubles", lambda d: d["bat"].get("2b", 0), ["hi"], False),
    ("3b", "Triples", lambda d: d["bat"].get("3b", 0), ["hi"], False),
    ("hr", "Home runs", lambda d: d["bat"].get("hr", 0), ["hi", "lo"], False),
    ("tb", "Total bases", lambda d: _tb(d["bat"]), ["hi"], False),
    ("bb", "Walks", lambda d: d["bat"].get("bb", 0), ["hi", "lo"], False),
    ("k", "Strikeouts (batting)", lambda d: d["bat"].get("k", 0), ["hi", "lo"], False),
    ("sb", "Stolen bases", lambda d: d["bat"].get("sb", 0), ["hi"], False),
    ("cs", "Caught stealing", lambda d: d["bat"].get("cs", 0), ["hi"], False),
    ("csc", "Runners caught stealing", lambda d: d["bat"].get("csc", 0), ["hi"], False),      # by the team's catchers; shown with the pitching marks
    ("gidp", "Grounded into DP", lambda d: d["bat"].get("gidp", 0), ["hi", "lo"], False),
    ("avg", "Batting average", lambda d: _avg(d["bat"]), ["hi"], False),
    ("obp", "On-base %", lambda d: _obp(d["bat"]), ["hi"], False),
    ("slg", "Slugging %", lambda d: _slg(d["bat"]), ["hi"], False),
    ("ops", "OPS", lambda d: _ops(d["bat"]), ["hi"], False),
    ("pk", "Strikeouts (pitching)", lambda d: d["pit"].get("k", 0), ["hi", "lo"], False),
    ("pbb", "Walks issued", lambda d: d["pit"].get("bb", 0), ["hi", "lo"], False),
    ("ph", "Hits allowed", lambda d: d["pit"].get("h", 0), ["hi", "lo"], False),
    ("phr", "Home runs allowed", lambda d: d["pit"].get("hr", 0), ["hi", "lo"], False),
    ("per", "Earned runs allowed", lambda d: d["pit"].get("er", 0), ["hi", "lo"], False),
    ("pdp", "Double plays induced", lambda d: d["pit"].get("dp", 0), ["hi", "lo"], False),
    ("er6", "ER6", lambda d: d["pit"]["er"] * 18 / d["pit"]["outs"] if d["pit"].get("outs") else None, ["lo"], False),
    ("whip", "WHIP", lambda d: (d["pit"].get("h", 0) + d["pit"].get("bb", 0)) * 3 / d["pit"]["outs"] if d["pit"].get("outs") else None, ["lo"], False),
]

BAT_FIELDS = ("pa", "ab", "r", "h", "2b", "3b", "hr", "rbi", "bb", "k", "sb", "cs", "gidp", "sf", "lob", "ds", "dn", "csc")
FIELD_KEYS = {"csc"}      # marks that sit on the batting line but are fielding feats: listed with the pitching marks
PIT_FIELDS = ("outs", "h", "bb", "k", "er", "hr", "dp", "lob", "ds", "dn")


# How much a mark matters, for ordering the page: +1 a headline stat, -1 a shame stat (or volume that is nothing to chase), 0 the rest.
# "group" is "b" / "p" for a hitter or pitcher (a team's rookies too) and "t" for a team season.
_PRESTIGE = {
    "b": {"h": 1, "hr": 1, "rbi": 1, "r": 1, "sb": 1, "tb": 1, "xbh": 1, "avg": 1, "obp": 1, "slg": 1, "ops": 1,
          "cs": -1, "gidp": -1, "sf": -1, "k": -1, "kpct": -1, "ab": -1, "pa": -1},
    "p": {"w": 1, "sv": 1, "k": 1, "ip": 1, "er6": 1, "whip": 1, "k6": 1, "kbb": 1,
          "l": -1, "bb": -1, "h": -1, "hr": -1, "er": -1, "bb6": -1, "hr6": -1},
    "t": {"w": 1, "wpct": 1, "diff": 1, "rs": 1, "hr": 1, "avg": 1, "obp": 1, "slg": 1, "ops": 1, "er6": 1, "whip": 1,
          "l": -1, "sho_b": -1, "cs": -1, "gidp": -1, "k": -1, "pbb": -1, "ph": -1, "phr": -1, "per": -1},
}
_SHAME_LOW_IS_GOOD = {"l", "sho_b", "cs", "gidp", "k", "pbb", "ph", "phr", "per", "ra", "bb", "h", "hr", "er"}


def prestige(group, key, dr):
    if group == "t" and dr == "lo":
        # the low end of a team stat: fewest losses / runs allowed / errors-type marks are achievements, fewest home runs or wins are not
        return 1 if key in _SHAME_LOW_IS_GOOD or key in ("ra", "er6", "whip") else -1
    return _PRESTIGE.get(group, {}).get(key, 0)


def dist_points(cands):
    """A dozen quantiles of every qualifying season's value (ascending), so the page can place any value in the field."""
    vals = sorted(v for v, _h, _s in cands)
    n = len(vals)
    return [rnd(vals[min(n - 1, int(p * (n - 1)))]) for p in DIST_P]


def add_bat(d, r):
    o = dict(d)
    for k in BAT_FIELDS:
        o[k] = o.get(k, 0) + r.get(k, 0)
    o["g"] = o.get("g", 0) + 1
    return o


def add_pit(d, r):
    o = dict(d)
    for k in PIT_FIELDS:
        o[k] = o.get(k, 0) + r.get(k, 0)
    dec = r.get("dec")
    for k, v in (("w", "W"), ("l", "L"), ("sv", "SV"), ("hd", "H")):
        o[k] = o.get(k, 0) + ((1 if dec == v else 0) if "dec" in r else r.get(k, 0))      # a real game row carries its decision as "dec"; a simulated finish carries counts
    o["g"] = o.get("g", 0) + 1
    return o


def add_team_n(d, r, games):
    """add_team for a whole simulated finish: `games` games summed in one row."""
    o = {"g": d["g"] + games, "w": d["w"] + r["w"], "l": d["l"] + r["l"], "rs": d["rs"] + r["rs"], "ra": d["ra"] + r["ra"],
         "sho_p": d["sho_p"] + r["sho_p"], "sho_b": d["sho_b"] + r["sho_b"], "bat": dict(d["bat"]), "pit": dict(d["pit"])}
    for k in BAT_FIELDS:
        o["bat"][k] = o["bat"].get(k, 0) + r["bat"].get(k, 0)
    for k in PIT_FIELDS:
        o["pit"][k] = o["pit"].get(k, 0) + r["pit"].get(k, 0)
    return o


def add_group_pit(d, r):
    """Add one summed session of a team's rookie pitchers (w/l/sv/hd already counted in the row)."""
    o = dict(d)
    for k in PIT_FIELDS + ("w", "l", "sv", "hd"):
        o[k] = o.get(k, 0) + r.get(k, 0)
    o["g"] = o.get("g", 0) + r.get("ap", 0)
    return o


def add_team(d, r):
    o = {"g": d["g"] + 1, "w": d["w"] + r["w"], "l": d["l"] + r["l"], "rs": d["rs"] + r["rs"], "ra": d["ra"] + r["ra"],
         "sho_p": d["sho_p"] + (1 if r["ra"] == 0 else 0), "sho_b": d["sho_b"] + (1 if r["rs"] == 0 else 0),
         "bat": dict(d["bat"]), "pit": dict(d["pit"])}
    for k in BAT_FIELDS:
        o["bat"][k] = o["bat"].get(k, 0) + r["bat"].get(k, 0)
    for k in PIT_FIELDS:
        o["pit"][k] = o["pit"].get(k, 0) + r["pit"].get(k, 0)
    return o



# ---------------------------------------------------------------- what the next game would have to be
def _fr(key, v):
    if key in ("kpct", "bbpct"):
        return f"{v * 100:.1f}%"
    if key in ("avg", "obp", "slg", "ops"):
        return (f"{v:.3f}".lstrip("0") if v < 1 else f"{v:.3f}")
    return f"{v:.2f}"


def workload_player(side, line, own=None):
    """The biggest game he has had lately (most PA / AB, or longest outing); his average game if there are none."""
    g = max(1, line.get("g", 1))
    if own:
        if side == "b":
            return {"pa": max(1, max(r.get("pa", 0) for r in own)), "ab": max(1, max(r.get("ab", 0) for r in own))}
        return {"outs": max(1, max(r.get("outs", 0) for r in own))}
    if side == "b":
        return {"pa": max(1, round(line.get("pa", 0) / g)), "ab": max(1, round(line.get("ab", 0) / g))}
    return {"outs": max(1, round(line.get("outs", 0) / g))}


def workload_rows(rows, side, flat=True):
    """Typical game for a team (rows hold bat/pit blocks); biggest recent session for a team's rookies (flat summed rows)."""
    if not rows:
        return None
    blk = [r if flat else (r["bat"] if side == "b" else r["pit"]) for r in rows]
    agg = max if flat else (lambda v: sum(v) / len(v))      # whole-team games barely vary: use the average one
    if side == "b":
        return {"pa": max(1, round(agg([b.get("pa", 0) for b in blk]))), "ab": max(1, round(agg([b.get("ab", 0) for b in blk])))}
    return {"outs": max(1, round(agg([b.get("outs", 0) for b in blk])))}



# ---------------------------------------------------------------- data
def load():
    tot = _load(os.path.join(DATA, "career", "totals.json"))
    recs = _load(os.path.join(DATA, "records.json"))
    meta = _load(os.path.join(DATA, "meta.json"))
    cur = int(meta["season"])
    # roster flags
    rookie_seasons = defaultdict(set)   # pid -> {season}
    for p in _load(os.path.join(DATA, "players.json")):
        if p.get("rookie"):
            rookie_seasons[p["id"]].add(cur)
    for name in sorted(os.listdir(DATA)):
        m = re.fullmatch(r"s(\d{2})", name)
        if m and os.path.exists(os.path.join(DATA, name, "players.json")):
            for p in _load(os.path.join(DATA, name, "players.json")):
                if p.get("rookie"):
                    rookie_seasons[p["id"]].add(int(m.group(1)))
    cur_roster = {p["id"]: p for p in _load(os.path.join(DATA, "players.json"))}
    return tot, recs, meta, cur, rookie_seasons, cur_roster


def team_games_by_season(recs):
    tg = defaultdict(lambda: defaultdict(int))
    for x in recs["teams"]:
        if not x["po"]:
            tg[x["s"]][x["t"]] += 1
    return tg


def player_seasons(tot, tg):
    """[(pid, name, season, team, side, line, team_games)] for regular-season lines."""
    out = []
    for pid, v in tot["players"].items():
        for sk, e in v["s"].items():
            if sk.endswith("p"):
                continue
            s = int(sk)
            games = tg[s].get(e["t"], 0)
            for side in ("b", "p"):
                if side in e:
                    out.append((int(pid), v["n"], s, e["t"], side, e[side], games))
    return out


def player_team_seasons(tot, tg, psess):
    """Like player_seasons, but one line per team a player played for in a season, from his session lines: only what he did
    for that team counts toward that team (a traded player is split, never counted twice). Same tuple shape, regular season only."""
    out = []
    names = {int(k): v["n"] for k, v in tot["players"].items()}
    acc = {}
    for side, sd in (("bat", "b"), ("pit", "p")):
        keys = psess["keys"][side]
        for r in psess[side]:
            if r[3]:                                   # postseason
                continue
            a = acc.setdefault((r[0], r[1], r[4], sd), {})
            a["g"] = a.get("g", 0) + r[5]
            for k, v in zip(keys, r[6:6 + len(keys)]):
                a[k] = a.get(k, 0) + v
            a["wpa"] = a.get("wpa", 0) + (r[6 + len(keys)] or 0)
            if r[7 + len(keys)] is not None:
                a["gsm"] = a.get("gsm", 0) + r[7 + len(keys)]
    for (pid, s_, t, sd), line in acc.items():
        out.append((pid, names.get(pid, "Player %d" % pid), s_, t, sd, line, tg[s_].get(t, 0)))
    return out


def pstat(side, key):
    return next(x for x in (BAT if side == "b" else PIT) if x[0] == key)


def qualified(side, line, games):
    if side == "b":
        return line.get("pa", 0) >= math.ceil(PA_PER_G * games)
    return line.get("outs", 0) >= math.ceil(OUTS_PER_G * games)


def beats(v, rec, dr, strict=True):
    if v is None or rec is None:
        return False
    return v > rec if dr == "hi" else v < rec


def better_or_equal(v, rec, dr):
    return v >= rec - 1e-12 if dr == "hi" else v <= rec + 1e-12


def rnd(v):
    return None if v is None else round(v, 6)


# ---------------------------------------------------------------- draws
class Draws:
    """Game rows to add for one more game."""

    def __init__(self, tot, cur, recs, rookie_seasons=None):
        self.cur = cur
        rookie_seasons = rookie_seasons or {}
        gb, gp = {}, {}         # (season, team, session) -> summed rookie row
        self.bat_rows = {}      # pid -> [row]
        self.pit_rows = {}
        self.lg_bat = []        # (pa, row)
        self.lg_pit = []        # (is_start, row)
        want = set(range(cur - RECENT + 1, cur + 1))
        lg = set(range(cur - LEAGUE_SEASONS + 1, cur + 1))
        for f in glob.glob(os.path.join(DATA, "career", "p", "*.json")):
            d = _load(f)
            pid = d["id"]
            for r in d.get("bat", []):
                if r.get("po") or "pa" not in r:
                    continue
                if r["s"] in want:
                    self.bat_rows.setdefault(pid, []).append(r)
                if r["s"] in lg and r.get("pa", 0) >= 1:
                    self.lg_bat.append(r)
                if r["s"] in lg and r["s"] != 1 and r["s"] in rookie_seasons.get(pid, ()):
                    g = gb.setdefault((r["s"], r["t"], r["n"]), {})
                    for k in BAT_FIELDS:
                        g[k] = g.get(k, 0) + r.get(k, 0)
            for r in d.get("pit", []):
                if r.get("po") or "outs" not in r:
                    continue
                if r["s"] in want:
                    self.pit_rows.setdefault(pid, []).append(r)
                if r["s"] in lg:
                    self.lg_pit.append(r)
                if r["s"] in lg and r["s"] != 1 and r["s"] in rookie_seasons.get(pid, ()):
                    g = gp.setdefault((r["s"], r["t"], r["n"]), {})
                    for k in PIT_FIELDS:
                        g[k] = g.get(k, 0) + r.get(k, 0)
                    g["ap"] = g.get("ap", 0) + 1
                    for k, v in (("w", "W"), ("l", "L"), ("sv", "SV"), ("hd", "H")):
                        g[k] = g.get(k, 0) + (1 if r.get("dec") == v else 0)
        # one session of a team's rookies, summed (rookie-team marks)
        self.grp_own = {"b": defaultdict(list), "p": defaultdict(list)}
        self.lg_grp = {"b": [], "p": []}
        for side, src in (("b", gb), ("p", gp)):
            for (s_, t, n), row in src.items():
                self.lg_grp[side].append(row)
                if s_ == cur:
                    self.grp_own[side][t].append(row)
        self.team_rows = defaultdict(list)
        self.lg_team = []
        for x in recs["teams"]:
            if x["po"]:
                continue
            row = {"w": x["w"], "l": x["l"], "rs": x["rs"], "ra": x["ra"], "bat": x["bat"], "pit": x["pit"]}
            if x["s"] in want:
                self.team_rows[x["t"]].append(row)
            if x["s"] in lg:
                self.lg_team.append(row)

    def bat_pool(self, pid, mean_pa):
        own = self.bat_rows.get(pid, [])
        # one pool for every hitter (a regular's game, 3+ PA), so two players on the same count get the same verdict;
        # a pool matched to each hitter's own PA per game put one of two players tied on 2 triples in range and not the other
        lg = [r for r in self.lg_bat if r.get("pa", 0) >= 3] or self.lg_bat
        return own, lg

    def pit_pool(self, pid, starter):
        own = self.pit_rows.get(pid, [])
        lg = [r for r in self.lg_pit if bool(r.get("gs")) == starter] or self.lg_pit
        return own, lg


def sample(rows, n=600):
    """An even-stride subsample so the league pool stays cheap to scan."""
    if len(rows) <= n:
        return rows
    step = len(rows) / n
    return [rows[int(i * step)] for i in range(n)]


def reach(own, lg, value_after, best, dr, plays, now_v):
    """(can break, can tie) in one more team game.

    True when some game the player (or team) has recently had, or some league game of the same kind from the last
    few seasons, added to the current line would reach the mark. No odds are attached: it only says whether one
    game could do it. A player who has never appeared this season cannot."""
    brk = tie = False
    if now_v is not None and beats(now_v, best, dr):
        return True, True
    if now_v is not None and abs(now_v - best) < 1e-12:
        tie = True
    if plays:
        for rows in (own, lg):
            for r in rows:
                v = value_after(r)
                if v is None:
                    continue
                if beats(v, best, dr):
                    return True, True
                if abs(v - best) < 1e-12:
                    tie = True
    return brk, tie


# ---------------------------------------------------------------- build
def build():
    tot, recs, meta, cur, rookie_seasons, roster = load()
    tg = team_games_by_season(recs)
    final_games = {}
    for t, n in tg[cur].items():
        final_games[t] = max(REG_GAMES, n)
    played = max(tg[cur].values())
    remaining = REG_GAMES - played
    seasons_meta = {s["season"]: s for s in recs["seasons"]}
    team_names = {t: n for t, n in seasons_meta[cur]["teams"].items()}

    ps = player_seasons(tot, tg)
    ps_fr = player_team_seasons(tot, tg, _load(os.path.join(DATA, "career", "psessions.json")))      # franchise boards: a traded player is split by team
    draws = Draws(tot, cur, recs, rookie_seasons)

    # ---- chances: the rest of the season played out many times (records_sim_season), see records_odds.py
    ODDS = None
    odds_out = {}          # "b|<id>|<stat>|<dir>" / "p|..." / "t|<team>|..." / "gb|<team>|..." / "gp|<team>|..." -> {"od": table, "pu": share that he plays}
    if records_odds is not None and not os.environ.get("RECORDS_NO_SIM"):
        try:
            er = sum(l.get("er", 0) for _p, _n, s_, _t, sd, l, _g in ps if s_ == cur and sd == "p")
            rr = sum(l.get("r", 0) for _p, _n, s_, _t, sd, l, _g in ps if s_ == cur and sd == "b")
            ODDS = records_odds.Odds(remaining, er / rr if rr else 0.9)
            if remaining <= 0 and not ODDS.live:
                ODDS = None
            else:
                sh = defaultdict(dict)                 # each team's catchers: their share of its runners caught stealing so far
                for _p, _n, s_, t_, sd_, l_, _g in ps:
                    if s_ == cur and sd_ == "b" and l_.get("csc"):
                        sh[t_][_p] = l_["csc"]
                ODDS.set_catchers({t_: {p_: v / sum(d_.values()) for p_, v in d_.items()} for t_, d_ in sh.items()})
                print(f"records_watch: simulated {ODDS.n} finishes ({ODDS.live} live game(s), {remaining} session(s) after)", flush=True)
        except Exception as exc:  # noqa: BLE001
            print("records_watch: no chances this run:", repr(exc))
            ODDS = None

    def od_player(side, c, ctx, fn, rate, dr, adder, key):
        if ODDS is None or key not in (records_odds.BAT_OK if side == "b" else records_odds.PIT_OK) or c.get("id") not in ctx:
            return None
        line, fg = ctx[c["id"]]
        cols = ODDS.bat_cols(c["id"]) if side == "b" else ODDS.pit_cols(c["id"])

        def f(row):
            nl = adder(line, row)
            if rate and not qualified(side, nl, fg):
                return None, False
            v = fn(nl)
            return v, v is not None
        vals, ok = records_odds.eval_rows(cols, f)
        pl = ODDS.played(side, c["id"])
        if pl is not None:                    # lineups not set yet: his chance if he plays (those finishes only), with the share that he does
            vals = vals[pl[0]]
            ok = ok[pl[0]]
            c["pu"] = round(pl[1], 3)
        tab = records_odds.table(vals, ok, dr, not rate)
        if rate and remaining > 0:                           # the typical volume left: the median over the finishes he plays in (what the what-it-takes tables call "expected")
            sel = pl[0] if pl is not None else slice(None)
            def med(k):
                v = np.asarray(cols.get(k, []))[sel]
                v = v[v > 0]
                return int(np.median(v)) if v.size else 0
            c["ev"] = {k: med(k) for k in (("pa", "ab", "dn") if side == "b" else ("outs", "dn"))}
        if side == "p" and key in ("w", "l", "sv", "hd") and dr == "hi":     # at most one decision per game left, plus the game in progress
            t = c.get("team")
            tab = records_odds.cap_table(tab, fn(line), max(0, final_games.get(t, REG_GAMES) - tg[cur].get(t, 0)) + (1 if t in ODDS.live_teams else 0))
        return tab

    def od_team(c, ctx, fn, rate, dr, key, qual_fn, s_):
        lg = c["team"] == "LG"                                  # the league as one team: every team's columns added up
        if ODDS is None or key not in records_odds.TEAM_OK or c["team"] not in ctx or (not lg and ODDS.team.get(c["team"]) is None):
            return None
        d = ctx[c["team"]]
        cols = ODDS.league_cols() if lg else ODDS.team_cols(c["team"])

        def f(r):
            row = {"w": r["w"], "l": r["l"], "rs": r["rs"], "ra": r["ra"], "sho_p": r["sho_p"], "sho_b": r["sho_b"],
                   "bat": {k[2:]: v for k, v in r.items() if k.startswith("b_")},
                   "pit": {k[2:]: v for k, v in r.items() if k.startswith("p_")}}
            nd = add_team_n(d, row, r["g"])
            v = fn(nd)
            return v, v is not None
        vals, ok = records_odds.eval_rows(cols, f)
        tab = records_odds.table(vals, ok, dr, not rate)
        if rate and remaining > 0:
            def medt(k):
                v = np.asarray(cols.get(k, []))
                v = v[v > 0]
                return int(np.median(v)) if v.size else 0
            c["ev"] = {"pa": medt("b_pa"), "ab": medt("b_ab"), "dn": medt("b_dn"), "outs": medt("p_outs"), "g": medt("g")}
        if key in ("sho_p", "sho_b") and dr == "hi":         # at most one per game still to play (a game in progress is already counted in the line)
            left = max(0, sum(v for k_, v in final_games.items() if k_ != "LG") - d["g"]) // 2 if lg else max(0, final_games.get(c["team"], REG_GAMES) - d["g"])      # games not counted yet (a league game is two team-games)
            tab = records_odds.cap_table(tab, fn(d), left)
        return tab

    def od_group(side, c, ctx, fn, rate, dr, adder, key, qual_fn, pids):
        """A team's rookies added together: each simulated finish sums the team's rookies' rows."""
        if ODDS is None or key not in (records_odds.BAT_OK if side == "b" else records_odds.PIT_OK) or c["team"] not in ctx or not pids:
            return None
        d = ctx[c["team"]]
        fg = final_games.get(c["team"], REG_GAMES)
        cols = {}
        for pid in pids:
            pc = ODDS.bat_cols(pid) if side == "b" else ODDS.pit_cols(pid)
            for k, v in (pc or {}).items():
                cols[k] = cols[k] + v if k in cols else v.copy()
        if not cols:
            return None

        def f(row):
            nd = adder(d, row)
            if rate and not qual_fn(nd, cur, c["team"], fg):
                return None, False
            v = fn(nd)
            return v, v is not None
        vals, ok = records_odds.eval_rows(cols, f)
        return records_odds.table(vals, ok, dr, not rate)

    league_of = {}
    for p in roster.values():
        league_of[p["id"]] = p.get("sub_league")

    result = {"built_at": meta.get("built_at"), "season": cur, "games_played": played, "regular_games": REG_GAMES,
              "remaining": remaining, "team_names": team_names, "scopes": []}

    def dir_word(dr, rate):
        return ("highest" if rate else "most") if dr == "hi" else ("lowest" if rate else "fewest")

    def season_hist(cands, dr):
        """[[season, best value, how many share it, [up to 3 holders]], ...] oldest first, from (value, holder, season)."""
        by = {}
        for v, h, s_ in cands:
            by.setdefault(s_, []).append((v, h))
        out = []
        for s_ in sorted(by):
            b = (max if dr == "hi" else min)(v for v, _ in by[s_])
            hs = [h for v, h in by[s_] if abs(v - b) < 1e-12]
            out.append([s_, rnd(b), len(hs), hs[:10]])
        return out

    def top_rows(cands, dr, n=30):
        """The n best single-season values ever (ties at the cut kept, up to 14): [[value, season, holder], ...]."""
        rows = sorted(cands, key=lambda c: c[0], reverse=(dr == "hi"))
        if n >= len(rows):
            return [[rnd(v), s_, h] for v, h, s_ in rows]
        cut = rows[n - 1][0]
        keep = [c for c in rows if (c[0] >= cut if dr == "hi" else c[0] <= cut)]
        return [[rnd(v), s_, h] for v, h, s_ in keep[:n + 10]]

    def best_reach(own, lg, value_after, now_v, plays, dr):
        """The best value one more game could leave him (or the team) at: the current value, or after any recent or
        typical league game. The page compares this with whichever record the season slider leaves."""
        vs = [now_v] if now_v is not None else []
        if plays:
            lv = sorted((v for v in (value_after(r) for r in lg) if v is not None), reverse=(dr == "hi"))
            if lv:                           # league games only up to the top LG_TOP of them, not the single best game ever
                vs.append(lv[min(len(lv) - 1, int(len(lv) * LG_TOP))])
        return (max if dr == "hi" else min)(vs) if vs else None

    def pick(items, dr):
        """Who to ship for a stat: the ones that could get furthest, plus the current leaders."""
        key_rv = lambda c: c["rv"] if c["rv"] is not None else (-1e18 if dr == "hi" else 1e18)
        by_rv = sorted(items, key=key_rv, reverse=(dr == "hi"))[:CAND_KEEP]
        have = {id(c) for c in by_rv}
        cur_ = [c for c in items if c["now"] is not None]
        for c in sorted(cur_, key=lambda c: c["now"], reverse=(dr == "hi"))[:3]:
            if id(c) not in have:
                by_rv.append(c)
        return by_rv

    def bat_comp(d):
        o = {k: d.get(k, 0) for k in ("pa", "ab", "h", "bb", "sf", "k", "ds", "dn")}
        o["tb"] = _tb(d)
        return o

    def pit_comp(d):
        return {k: d.get(k, 0) for k in ("outs", "er", "h", "bb", "k", "hr", "ds", "dn")}

    def indiv_stats(side, cat, hist, now, no_odds=()):
        stats = []
        pools = {}
        ctx = {pid: (line, final_games.get(t, REG_GAMES)) for pid, name, s_, t, _sd, line, games in now}
        for pid, name, s_, t, _sd, line, games in now:
            if side == "b":
                own, lg = draws.bat_pool(pid, line.get("pa", 0) / max(1, line.get("g", 1)))
            else:
                rows = draws.pit_rows.get(pid, [])
                own, lg = draws.pit_pool(pid, sum(1 for r in rows if r.get("gs")) / max(1, len(rows)) >= 0.5)
            pools[pid] = (own, sample(lg), line.get("g", 0) > 0)
        adder = add_bat if side == "b" else add_pit
        for key, lab, fn, dirs, rate in cat:
            for dr in dirs:
                cands = []
                for pid, name, s_, t, _sd, line, games in hist:
                    if rate and not qualified(side, line, games):
                        continue
                    v = fn(line)
                    if v is not None:
                        cands.append((v, [pid, name, t], s_))
                if not cands:
                    continue
                items = []
                for pid, name, s_, t, _sd, line, games in now:
                    fg = final_games.get(t, REG_GAMES)
                    qual = qualified(side, line, games) if rate else True       # qualified on the games played so far
                    qfin = qualified(side, line, fg) if rate else True          # ...and if he never played again, over a full season
                    v_now = fn(line) if qual else None
                    own, lg, plays = pools[pid]

                    def after(r, line=line, fg=fg):
                        nl = adder(line, r)
                        if rate and not qualified(side, nl, fg):
                            return None
                        return fn(nl)

                    rv = best_reach(own, lg, after, v_now, plays and remaining > 0, dr)
                    if remaining > 0 and plays:                  # the one-act floor, on top of the league-game rule above
                        if rate:
                            acts = [v for v in (after(r) for r in ACT_ROWS[side]) if v is not None]
                            if acts:
                                rv = (max if dr == "hi" else min)(acts + ([rv] if rv is not None else []))
                        elif dr == "hi" and v_now is not None:
                            rv = max(rv if rv is not None else v_now, v_now + ACT_SIZE.get((side, key), 1))
                    it = {"id": pid, "name": name, "team": t, "lg": league_of.get(pid), "now": rnd(v_now), "rv": rnd(rv),
                          "q": qual, "g": line.get("g", 0)}
                    if not qual and fn(line) is not None:
                        it["raw"] = rnd(fn(line))                       # not qualified yet: shown as it stands, never ranked
                    if qual and not qfin and remaining > 0:
                        it["qf"] = False
                    if rate and remaining > 0:
                        it["comp"] = bat_comp(line) if side == "b" else pit_comp(line)
                        it["wl"] = workload_player(side, line, own)
                        it["nq"] = math.ceil((PA_PER_G if side == "b" else OUTS_PER_G) * fg)
                    items.append(it)
                picked = pick(items, dr)
                for c in picked:
                    od = None if c["id"] in no_odds else od_player(side, c, ctx, fn, rate, dr, adder, key)
                    if od:
                        odds_out["%s|%s|%s|%s" % (side, c["id"], key, dr)] = dict({"od": od}, **({"pu": c.pop("pu")} if "pu" in c else {}))
                stats.append({"key": key, "label": lab, "dir": dr, "dw": dir_word(dr, rate), "rate": rate,
                                           "hist": season_hist(cands, dr), "top": top_rows(cands, dr), "tn": len(cands), "dist": dist_points(cands), "tier": prestige(side, key, dr), "cands": picked})
        return stats

    # ---- individual & rookie
    for scope, label in (("all", "Individual"), ("rookie", "Rookie")):
        sc = {"id": scope, "label": label, "sides": []}
        for side, cat in (("b", BAT), ("p", PIT)):
            rows_side = {"id": side, "label": "Batting" if side == "b" else "Pitching", "stats": []}
            pool = [x for x in ps if x[4] == side]
            if scope == "rookie":
                pool = [x for x in pool if x[2] in rookie_seasons.get(x[0], ())]
            hist = [x for x in pool if x[2] < cur]
            now = [x for x in pool if x[2] == cur]
            rows_side["stats"] = indiv_stats(side, cat, hist, now)
            sc["sides"].append(rows_side)
        result["scopes"].append(sc)

    # ---- team seasons, and a team's rookies added together
    def team_scope(scope_id, label, sides):
        return {"id": scope_id, "label": label, "sides": sides}

    def team_marks(kind, cat, hist_rows, now_rows, own_rows_for, lg_rows, adder, is_rate_key, qual_fn, side=None, top_n=30):
        """hist_rows/now_rows: [(season, team, line, n_players)]. Returns the stats list."""
        stats = []
        tctx = {t: d for s_, t, d, n in now_rows}
        for key, lab, fn, dirs, rate in cat:
            rate = is_rate_key(key, rate)
            for dr in dirs:
                cands = [(fn(d), [t, seasons_meta[s_]["teams"].get(t, t), n], s_) for s_, t, d, n in hist_rows
                         if fn(d) is not None and (not rate or qual_fn(d, s_, t))]
                if not cands:
                    continue
                items = []
                for s_, t, d, n in now_rows:
                    fg = final_games.get(t, REG_GAMES)
                    qual = qual_fn(d, s_, t) if rate else True
                    qfin = qual_fn(d, s_, t, fg) if rate else True
                    v_now = fn(d) if qual else None

                    def after(r, d=d, fg=fg):
                        nd = adder(d, r)
                        if rate and not qual_fn(nd, s_, t, fg):
                            return None
                        return fn(nd)

                    rv = best_reach(own_rows_for(t), lg_rows, after, v_now, remaining > 0, dr)
                    it = {"team": t, "name": team_names.get(t, t), "players": n, "now": rnd(v_now), "rv": rnd(rv),
                          "q": qual, "g": d.get("g", 0)}
                    if not qual and fn(d) is not None:
                        it["raw"] = rnd(fn(d))
                    if qual and not qfin and remaining > 0:
                        it["qf"] = False
                    if rate and remaining > 0:
                        if kind == "team":
                            if key == "wpct":
                                it["comp"] = {"w": d["w"], "l": d["l"], "g": d["g"]}
                            else:
                                bat = key in ("avg", "obp", "slg", "ops")
                                it["comp"] = bat_comp(d["bat"]) if bat else pit_comp(d["pit"])
                                it["wl"] = workload_rows(draws.team_rows.get(t, []), "b" if bat else "p", flat=False)
                        else:
                            it["comp"] = bat_comp(d) if side == "b" else pit_comp(d)
                            it["wl"] = workload_rows(own_rows_for(t), side, flat=True) or (workload_player(side, d) if d.get("g") else None)
                            it["nq"] = GROUP_MULT * math.ceil((PA_PER_G if side == "b" else OUTS_PER_G) * fg)
                            if d.get("np", 0) < GROUP_MIN[side]:
                                npl = d.get("np", 0)
                                kind_w = "hitter" if side == "b" else "pitcher"
                                it["block"] = f"{npl} rookie {kind_w}{'' if npl == 1 else 's'} so far (needs {GROUP_MIN[side]})"
                    items.append(it)
                picked = pick(items, dr)
                if kind == "team":
                    for c in picked:
                        od = od_team(c, tctx, fn, rate, dr, key, qual_fn, now_rows[0][0] if now_rows else cur)
                        if od:
                            odds_out["t|%s|%s|%s" % (c["team"], key, dr)] = {"od": od}
                elif kind == "rookieteam":
                    for c in picked:
                        od = od_group(side, c, tctx, fn, rate, dr, adder, key, qual_fn, grp_pids[side].get((cur, c["team"]), []))
                        if od:
                            odds_out["g%s|%s|%s|%s" % (side, c["team"], key, dr)] = {"od": od}
                stats.append({"key": key, "label": lab, "dir": dr, "dw": dir_word(dr, rate), "rate": rate,
                              "hist": season_hist(cands, dr), "top": top_rows(cands, dr, top_n), "tn": len(cands), "dist": dist_points(cands), "tier": prestige(side or "t", key, dr), "cands": picked})
        return stats

    lines = defaultdict(lambda: {"g": 0, "w": 0, "l": 0, "rs": 0, "ra": 0, "sho_p": 0, "sho_b": 0, "bat": {}, "pit": {}})
    for x in recs["teams"]:
        if x["po"]:
            continue
        key = (x["s"], x["t"])
        lines[key] = add_team(lines[key], {"w": x["w"], "l": x["l"], "rs": x["rs"], "ra": x["ra"], "bat": x["bat"], "pit": x["pit"]})
    rate_keys = ("avg", "obp", "slg", "ops", "er6", "whip", "wpct")
    result["scopes"].append(team_scope("team", "Team", [{"id": "t", "label": "Team season", "stats": team_marks(
        "team", TEAM, [(s_, t, d, 0) for (s_, t), d in lines.items() if s_ < cur],
        [(s_, t, d, 0) for (s_, t), d in lines.items() if s_ == cur],
        lambda t: draws.team_rows.get(t, []), sample(draws.lg_team), add_team,
        lambda k, r: k in rate_keys, lambda d, *a: True)}]))

    # a team's rookies: every rookie's regular-season line that season, summed by the team he played for
    def sum_lines(lines_):
        out = {}
        for ln in lines_:
            for k, v in ln.items():
                if isinstance(v, (int, float)) and k not in ("wpa", "gsm"):
                    out[k] = out.get(k, 0) + v
        return out

    grp = {"b": defaultdict(list), "p": defaultdict(list)}
    grp_pids = {"b": defaultdict(list), "p": defaultdict(list)}
    for pid, name, s_, t, sd, line, games in ps:
        if s_ != 1 and s_ in rookie_seasons.get(pid, ()):
            grp[sd][(s_, t)].append(line)
            grp_pids[sd][(s_, t)].append(pid)
    rt_sides = []
    for side, cat in (("b", BAT), ("p", PIT)):
        rows_h, rows_n = [], []
        for (s_, t), lns in grp[side].items():
            d = sum_lines(lns)
            d["np"] = len(lns)
            if side == "b":
                d["g"] = 0
            (rows_h if s_ < cur else rows_n if s_ == cur else []).append((s_, t, d, len(lns)))
        cat_g = [c for c in cat if c[0] != "g" and c[0] not in FIELD_KEYS] if side == "b" else cat      # no rookie-team catcher mark: it would just echo the rookie one
        qf = (lambda d, s_, t, fg=None: d.get("np", 0) >= GROUP_MIN["b"] and d.get("pa", 0) >= GROUP_MULT * math.ceil(PA_PER_G * (fg or tg[s_].get(t, 0)))) if side == "b" else \
             (lambda d, s_, t, fg=None: d.get("np", 0) >= GROUP_MIN["p"] and d.get("outs", 0) >= GROUP_MULT * math.ceil(OUTS_PER_G * (fg or tg[s_].get(t, 0))))
        adder = add_bat if side == "b" else add_group_pit
        rt_sides.append({"id": side, "label": "Batting" if side == "b" else "Pitching", "stats": team_marks(
            "rookieteam", cat_g, rows_h, rows_n, lambda t, side=side: draws.grp_own[side].get(t, []),
            sample(draws.lg_grp[side]), adder, lambda k, r: r, qf, side=side)})
    result["scopes"].append(team_scope("rookieteam", "Rookie Team", rt_sides))
    # ---- a franchise's own single-season records: every abbreviation it has used counts, rookies and veterans alike
    fr_of = {ab: gi for gi, grp in enumerate(FRANCHISES) for ab in grp}
    fr_sides = {"t": [], "b": [], "p": []}
    lg_team_sample = sample(draws.lg_team)
    cur_ab = lambda grp: next((a for a in grp if a in team_names), grp[-1])      # the abbreviation the franchise plays under now (REK, not its S5-S6 name OO)
    for gi, grp in enumerate(FRANCHISES):
        fa = cur_ab(grp)
        tm_stats = team_marks("team", TEAM, [(s_, t, d, 0) for (s_, t), d in lines.items() if s_ < cur and fr_of.get(t) == gi],
                              [(s_, t, d, 0) for (s_, t), d in lines.items() if s_ == cur and fr_of.get(t) == gi],
                              lambda t: draws.team_rows.get(t, []), lg_team_sample, add_team,
                              lambda k, r: k in rate_keys, lambda d, *a: True, top_n=99)
        fr_sides["t"] += [dict(st, fr=fa) for st in tm_stats]
        for side, cat in (("b", BAT), ("p", PIT)):
            hist = [x for x in ps_fr if x[4] == side and x[2] < cur and fr_of.get(x[3]) == gi]
            now = [x for x in ps_fr if x[4] == side and x[2] == cur and fr_of.get(x[3]) == gi]
            # the simulated chances are for his whole season, so a player split across teams this season gets none on a franchise board
            moved = {pid for pid, n_ in Counter(x[0] for x in ps_fr if x[4] == side and x[2] == cur).items() if n_ > 1}
            fr_sides[side] += [dict(st, fr=fa) for st in indiv_stats(side, cat, hist, now, moved)]
    # ---- the league as a whole, season by season: every team's line added up (a mark here is a league total or rate; the franchise view's team marks
    # without the ones that just mirror each other across the league: runs scored = allowed, shutouts pitched = times shut out, and so on)
    def league_line(rows):
        d = {"g": 0, "w": 0, "l": 0, "rs": 0, "ra": 0, "sho_p": 0, "sho_b": 0, "bat": {}, "pit": {}}
        for x in rows:
            for k in ("g", "w", "l", "rs", "ra", "sho_p", "sho_b"):
                d[k] += x[k]
            for part in ("bat", "pit"):
                for k, v in x[part].items():
                    d[part][k] = d[part].get(k, 0) + v
        return d
    by_season = defaultdict(list)
    for (s_, t), d in lines.items():
        by_season[s_].append(d)
    LEAGUE = [dict_ for dict_ in (
        ("rs", "Runs", None), ("h", "Hits", None), ("2b", None, None), ("3b", None, None), ("hr", None, None), ("tb", None, None), ("bb", "Walks", None),
        ("k", "Strikeouts", None), ("sb", None, None), ("cs", None, None), ("gidp", "Double plays", None), ("sho_p", "Shutouts", None), ("per", "Earned runs", None),
        ("avg", None, None), ("obp", None, None), ("slg", None, None), ("ops", None, None), ("er6", None, None), ("whip", None, None))]
    tmap = {c[0]: c for c in TEAM}
    cat_lg = []
    for key, lab, _x in LEAGUE:
        k_, l_, fn_, dirs_, rate_ = tmap[key]
        cat_lg.append((k_, lab or l_, fn_, [d_ for d_ in dirs_ if d_ == "hi" or key in ("er6", "whip")], rate_))
    for s_ in list(seasons_meta):
        seasons_meta[s_]["teams"]["LG"] = "League"
    team_names["LG"] = "League"
    lg_stats = team_marks("team", cat_lg, [(s_, "LG", league_line(v), 0) for s_, v in by_season.items() if s_ < cur],
                          [(s_, "LG", league_line(v), 0) for s_, v in by_season.items() if s_ == cur],
                          lambda t: [], [], add_team, lambda k, r: k in rate_keys, lambda d, *a: True, top_n=99)
    fr_sides["t"] += [dict(st, fr="LG") for st in lg_stats]
    result["season_teams"] = {str(s_): len(m["teams"]) - 1 for s_, m in seasons_meta.items()}
    for s_ in list(seasons_meta):
        seasons_meta[s_]["teams"].pop("LG", None)
    team_names.pop("LG", None)
    result["scopes"].append({"id": "franchise", "label": "Franchise", "sides": [
        {"id": "t", "label": "Team season", "stats": fr_sides["t"]},
        {"id": "b", "label": "Batting", "stats": fr_sides["b"]},
        {"id": "p", "label": "Pitching", "stats": fr_sides["p"]}]})
    result["franchises"] = sorted(({"abbr": cur_ab(grp), "name": team_names.get(cur_ab(grp), cur_ab(grp))} for grp in FRANCHISES), key=lambda f: f["name"])

    # the one fielding mark (runners caught stealing, as the catcher) rides the batting data but is listed with the pitching marks, and its
    # chances move to the matching key ("b|id|..." -> "p|id|...", "gb|team|..." -> "gp|team|...")
    def split_field(sides):
        fld = []
        for sd in sides:
            if sd["id"] == "b":
                fld = [st for st in sd["stats"] if st["key"] in FIELD_KEYS]
                sd["stats"] = [st for st in sd["stats"] if st["key"] not in FIELD_KEYS]
        for sd in sides:
            if sd["id"] == "p":
                sd["stats"] += fld
        return sides
    for sc in result["scopes"]:
        if sc["id"] != "team":
            sc["sides"] = split_field(sc["sides"])
    for k in [k for k in odds_out if k.split("|")[2] in FIELD_KEYS]:
        a = k.split("|")
        odds_out["|".join([a[0].replace("b", "p")] + a[1:])] = odds_out.pop(k)

    logos = {}
    metas = [(int(m.group(1)), os.path.join(DATA, n, "meta.json")) for n in os.listdir(DATA) for m in [re.fullmatch(r"s(\d{2})", n)] if m]
    metas = sorted(metas) + [(cur, os.path.join(DATA, "meta.json"))]
    for _s, mp in metas:                       # newest season's logo wins for an abbreviation
        if os.path.exists(mp):
            for ab, t in _load(mp).get("teams", {}).items():
                if t.get("logo_url"):
                    logos[ab] = t["logo_url"]
    result["logos"] = logos
    # marks left off the page on purpose: (scope, side) -> {(stat key, direction)}
    _pit_drop = {("bb", "hi"), ("bb6", "lo"), ("hr6", "lo"), ("kbb", "hi")}
    drop = {("all", "p"): _pit_drop, ("rookie", "p"): _pit_drop, ("rookieteam", "p"): _pit_drop,
            ("team", "t"): {("bb", "lo"), ("pbb", "hi"), ("pbb", "lo"), ("per", "hi"), ("per", "lo")}}
    for sc in result["scopes"]:
        for sd in sc["sides"]:
            ds = drop.get((sc["id"], sd["id"]), set())
            if sc["id"] == "franchise":
                ds = {"t": {("bb", "lo"), ("gidp", "lo"), ("pbb", "hi"), ("pbb", "lo"), ("per", "hi"), ("per", "lo")}, "p": _pit_drop}.get(sd["id"], set())
            if ds:
                sd["stats"] = [st for st in sd["stats"] if (st["key"], st["dir"]) not in ds]
    result["season_games"] = {str(s_): max(tg[s_].values()) for s_ in tg if s_ < cur}
    if ODDS is not None:       # the simulated chances go in their own file (see records_odds.json): they are rebuilt on a slower schedule than this one
        result["odds_out"] = {"built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "season": cur, "games_played": played, "src": os.environ.get("RECORDS_SRC_HASH") or None, "n": ODDS.n,
                              "live": ODDS.live, "odds": odds_out}
    return result


def main():
    res = build()
    os.makedirs(DATA, exist_ok=True)
    oo = res.pop("odds_out", None)
    if oo is not None:
        with open(OUT_ODDS, "w", encoding="utf-8") as fh:
            json.dump(oo, fh, separators=(",", ":"), ensure_ascii=False)
        print(f"records_watch: {len(oo['odds'])} chance tables ({oo['n']} finishes) -> {OUT_ODDS}")
    if os.environ.get("RECORDS_ODDS_ONLY"):
        return
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(res, fh, separators=(",", ":"), ensure_ascii=False)
    tot = sum(len(sd["stats"]) for sc in res["scopes"] for sd in sc["sides"])
    print(f"records_watch: season {res['season']}, {res['games_played']}/{res['regular_games']} played, {res['remaining']} left; "
          f"{tot} marks -> {OUT}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - never fail the CI run over a side feature
        print("records_watch failed:", repr(exc))
        sys.exit(0 if os.environ.get("CI") else 1)
