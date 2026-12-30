"""Plays out the rest of the regular season many times for the Records tab (records_watch_build.py reads the result).

What is simulated, per run:
  1. every game of the current session that is still in progress, from its live state (inning, outs, runners and who they
     are, score, who bats next, the pitcher on the mound and what he has allowed), with the lineups posted for it;
  2. every remaining session: the 16 teams are paired at random (the schedule is not known ahead), home and away at
     random, each team sending its latest lineup and a starter drawn from its own starts this season.
Each game is played by records_sim.Sampler (sheet calculator + import_BRC.csv, pitcher pulls from a hazard fit, steals when the
win-probability table likes them, a share of them tried). Only what happens from now on is counted, so the totals are
what gets ADDED to the lines already on the page.

adds(n) returns (bat, pit, team):
  bat[pid]  = {key: int array of length n}   batting additions per run   (pa ab h 2b 3b hr bb k sf gidp rbi r sb cs)
  pit[pid]  = {key: int array of length n}   pitching additions per run  (outs h hr bb k r bf)
  team[abbr] = {key: array}                  rs ra w l sho_p sho_b g plus the sums of the above for its batters / pitchers
"""
from __future__ import annotations

import json
import os
import random
import re
from collections import defaultdict

import numpy as np

import records_sim as rs

DATA = os.path.join("docs", "data")


def _load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class Inputs:
    def __init__(self, season: int | None = None):
        self.meta = _load(os.path.join(DATA, "meta.json"))
        self.season = int(season or self.meta["season"])
        self.builds = rs.load_builds()
        self.roster = {p["id"]: p for p in _load(os.path.join(DATA, "players.json"))}
        self.plays = rs.season_plays(self.season, archive_seasons=())
        self.games = rs.games_from_plays(self.plays)
        self.name_of = {}
        for p in self.plays:
            for a, b in (("batter_id", "batter_name"), ("pitcher_id", "pitcher_name")):
                if p.get(a) and p.get(b):
                    self.name_of[p[a]] = p[b]
        for pid, p in self.roster.items():
            self.name_of.setdefault(pid, p["name"])
        self.id_of = {n: i for i, n in self.name_of.items()}
        self.teams = sorted({g["away"] for g in self.games.values()} | {g["home"] for g in self.games.values()})
        self._team_pieces()
        self.schedule = self._schedule()
        self.pull_w = rs.fit_pull(self._pull_games())
        self.diff_w = rs.fit_diff(self._pull_games())

    def _schedule(self):
        """{session: [(game_code, away, home)]} for games on the sheet's Games tab that have no plays yet (regular season only).
        Empty when the sheet cannot be read: the sim then pairs the teams at random."""
        if os.environ.get("RECORDS_NO_SHEET"):
            return {}
        try:
            import key_moments_build as kmb
            import utils
            rows = utils.read_mln_games_from_sheet(kmb.MLN_SHEET_ID)
        except Exception as exc:  # noqa: BLE001
            print("records_sim_season: no schedule from the sheet:", repr(exc))
            return {}
        out = defaultdict(list)
        for r in rows:
            if r.get("season") != self.season or not r.get("session_number") or r["session_number"] > rs.regular_cutoff(self.season):
                continue
            a, h = (r.get("away_team") or "").strip(), (r.get("home_team") or "").strip()
            if r["game_code"] in self.games or a not in self.teams or h not in self.teams:
                continue
            out[r["session_number"]].append((r["game_code"], a, h))
        return dict(out)

    # ---- history used to fit the pull hazard and the swing difference (this season plus the last two archived ones)
    def _pull_games(self):
        if not hasattr(self, "_hist"):
            hist = {}
            for s in (self.season - 2, self.season - 1):
                try:
                    hist.update({f"{s}:{k}": v for k, v in rs.games_from_plays(rs.season_plays(s)).items()})
                except Exception:
                    pass
            hist.update({f"{self.season}:{k}": v for k, v in self.games.items()})
            self._hist = hist
        return self._hist

    def _bld(self, pid):
        b = self.builds.get((self.season, self.name_of.get(pid)))
        if b is None:                       # not in builds.json (a name that differs): the roster row has the same ratings
            p = self.roster.get(pid)
            if p and p.get("bld"):
                x = p["bld"]
                b = {"name": p["name"], "team": p["team"], "pos": p.get("pos1") or "", "hand": p.get("hand") or "R", "con": x.get("con"), "eye": x.get("eye"),
                     "pwr": x.get("pwr"), "spd": x.get("spd"), "mov": x.get("mov"), "cmd": x.get("cmd"), "vel": x.get("vel"), "awr": x.get("awr")}
        return b

    def _team_pieces(self):
        """default lineup, starters and bullpen weights per team, from this season's plays."""
        self.lineup = {}                         # team -> its latest lineup [(pid, build, spd)] x9
        self.lineups = defaultdict(list)         # team -> every complete lineup it has used this season (a game draws one of them)
        self.starters = defaultdict(lambda: defaultdict(int))
        self.relief = defaultdict(lambda: defaultdict(int))
        self.staff = defaultdict(set)            # team -> pitcher ids
        last_game = {}
        for gc in sorted(self.games):
            g = self.games[gc]
            lu = rs.lineups_and_starters(g)
            for side, tm in (("away", g["away"]), ("home", g["home"])):
                if len(lu[side]["order"]) == 9 and all(self._bld(p) and self._bld(p)["con"] is not None for p in lu[side]["order"]):
                    last_game[tm] = lu[side]["order"]
                    self.lineups[tm].append([(pid, rs.hitter_build(self._bld(pid)), self._bld(pid)["spd"]) for pid in lu[side]["order"]])
                if lu[side]["start"]:
                    self.starters[tm][lu[side]["start"]] += 1
            seen_start = {}
            for p in g["plays"]:
                if p["result"] in rs.STEAL_RESULTS or not p.get("pitcher_id"):
                    continue
                tm = p["def_team_abbr"]
                self.staff[tm].add(p["pitcher_id"])
                seen_start.setdefault(tm, p["pitcher_id"])
                if p["pitcher_id"] != seen_start[tm]:
                    self.relief[tm][p["pitcher_id"]] += 1
        for tm, order in last_game.items():
            self.lineup[tm] = [(pid, rs.hitter_build(self._bld(pid)), self._bld(pid)["spd"]) for pid in order]
        # a team that has played no complete game yet gets its roster's hitters (best guess)
        for tm in self.teams:
            if tm not in self.lineup:
                hs = [p for p in self.roster.values() if p["team"] == tm and p.get("pos1") != "P" and self._bld(p["id"]) and self._bld(p["id"])["con"] is not None][:9]
                if len(hs) == 9:
                    self.lineup[tm] = [(p["id"], rs.hitter_build(self._bld(p["id"])), self._bld(p["id"])["spd"]) for p in hs]

    def pitcher(self, pid):
        b = self._bld(pid)
        return rs.pitcher_of(b).key() if b and b["mov"] is not None else None

    def pen(self, team, exclude=()):
        out = []
        for pid in self.staff[team]:
            k = self.pitcher(pid)
            if k and pid not in exclude:
                out.append((1.0 + self.relief[team].get(pid, 0), pid, k))
        return out

    def starter_pool(self, team):
        pool = [(c, pid) for pid, c in self.starters[team].items() if self.pitcher(pid)]
        return pool or [(1, pid) for pid in self.staff[team] if self.pitcher(pid)]

    # ---- a game of this team against that one
    def team_side(self, team, starter, rng=None):
        """A lineup nobody has posted yet: one of the lineups this team has actually used this season (variations of it), drawn at random."""
        pool = self.lineups.get(team) or [self.lineup[team]]
        hit = (rng or random).choice(pool)
        return {"hit": hit, "pit0": (starter, self.pitcher(starter)), "pen": self.pen(team, (starter,))}

    # ---- live games: resume points
    def live_games(self):
        """[(away, home, teams_dict, start_dict)] for games of the current session that are not final."""
        out = []
        for g in self.meta["games"].get(str(self.season), []):
            if g.get("is_game_final"):
                continue
            if g["game_code"] not in self.games:                     # posted lineups, no pitch thrown yet
                try:
                    r = self._fresh(g)
                except Exception:
                    r = None
                if r:
                    out.append(r + (g["game_code"],))
                continue
            plays = self.games[g["game_code"]]["plays"]
            try:
                r = self._resume(g, plays)
            except Exception:
                r = None
            if r:
                out.append(r + (g["game_code"],))
        return out

    def _fresh(self, g):
        away, home = g["away_team_abbr"], g["home_team_abbr"]
        teams = {}
        for side, tm in (("away", away), ("home", home)):
            rows = g.get("lineup_rows") or []
            bats = sorted((r for r in rows if r["team"] == tm and r.get("order_slot")), key=lambda r: (r["order_slot"], r.get("seq", 1)))
            seen, order = set(), []
            for r in bats:
                if r["order_slot"] not in seen:
                    seen.add(r["order_slot"])
                    order.append(self.id_of.get(r["player_name"]))
            sp = sorted((r for r in rows if r["team"] == tm and r["pos"] == "P"), key=lambda r: r.get("seq", 1))
            sid = self.id_of.get(sp[0]["player_name"]) if sp else None
            if len(order) != 9 or None in order or not sid or not self.pitcher(sid):
                return None
            hit = []
            for pid in order:
                b = self._bld(pid)
                if not b or b["con"] is None:
                    return None
                hit.append((pid, rs.hitter_build(b), b["spd"]))
            teams[side] = {"hit": hit, "pit0": (sid, self.pitcher(sid)), "pen": self.pen(tm, (sid,))}
        return away, home, teams, None

    def _resume(self, g, plays):
        away, home = g["away_team_abbr"], g["home_team_abbr"]
        # lineups from the posted rows (names -> ids), in batting order
        lu = {}
        for side, tm in (("away", away), ("home", home)):
            rows = sorted((r for r in g.get("lineup_rows") or [] if r["team"] == tm and r.get("order_slot")), key=lambda r: (r["order_slot"], r.get("seq", 1)))
            slot = {}
            for r in rows:                       # the last row of a slot is who is in the game now (a pinch hitter or replacement), not the starter
                slot[r["order_slot"]] = self.id_of.get(r["player_name"])
            order = [slot[k] for k in sorted(slot)]
            if len(order) != 9 or None in order:
                return None
            hit = []
            for pid in order:
                b = self._bld(pid)
                if not b or b["con"] is None:
                    return None
                hit.append((pid, rs.hitter_build(b), b["spd"]))
            lu[side] = hit
        real = [p for p in plays if p["result"] not in rs.STEAL_RESULTS or True]
        real = sorted(plays, key=lambda p: p["play_num"])
        last = real[-1]
        inning, half, outs, obc = last["inning"], last["half"], last["outs_after"], last["obc_after"]
        score = {"away": last["away_score"], "home": last["home_score"]}
        if outs >= 3:
            half, inning = ("bottom", inning) if half == "top" else ("top", inning + 1)
            outs, obc = 0, "000"
            if half == "top" and inning > rs.INNINGS and False:
                return None
        # who is on base: replay the half-inning's runner_moves
        bases_pid = {}
        cur_half = (last["inning"], last["half"])
        for p in real:
            if (p["inning"], p["half"]) != cur_half:
                continue
            bases_pid = self._apply(bases_pid, p)
        if outs == 0 and obc == "000" and (inning, half) != cur_half:
            bases_pid = {}
        # next batter index per side, the pitcher on the mound and what he has allowed
        nxt = {}
        for side, tm in (("away", away), ("home", home)):
            ids = [x[0] for x in lu[side]]
            idx = 0
            for p in real:
                if p["result"] in rs.STEAL_RESULTS or not p.get("batter_id"):
                    continue
                if p["off_team_abbr"] == tm and p["batter_id"] in ids:
                    idx = (ids.index(p["batter_id"]) + 1) % 9
            nxt[side] = idx
        pit = {}
        for side, tm in (("away", away), ("home", home)):
            mine = [p for p in real if p["def_team_abbr"] == tm and p["result"] not in rs.STEAL_RESULTS and p.get("pitcher_id")]
            if not mine:
                return None
            cur = mine[-1]["pitcher_id"]
            stint = [p for p in mine if p["pitcher_id"] == cur]
            used = {p["pitcher_id"] for p in mine}
            key = self.pitcher(cur)
            if not key:
                return None
            pit[side] = {"id": cur, "key": key, "runs": sum(p["runs"] or 0 for p in stint), "bf": len(stint), "used": used}
        ids_away = [x[0] for x in lu["away"]]
        ids_home = [x[0] for x in lu["home"]]
        bat_side = "away" if half == "top" else "home"
        order_ids = ids_away if bat_side == "away" else ids_home
        bases, owner = [-1, -1, -1], {}
        for base, pid in bases_pid.items():
            if pid in order_ids:
                bases[int(base[0]) - 1] = order_ids.index(pid)
        # a runner the moves did not name (an old row without them): stand in the batters who last came up
        for k, ch in ((0, obc[2]), (1, obc[1]), (2, obc[0])):
            if ch == "1" and bases[k] < 0:
                for back in range(1, 10):
                    cand = (nxt[bat_side] - back) % 9
                    if cand not in bases:
                        bases[k] = cand
                        break
        fld = "home" if bat_side == "away" else "away"
        for ix in bases:
            if ix >= 0:
                owner[ix] = pit[fld]["id"]
        teams = {s: {"hit": lu[s], "pit0": (pit[s]["id"], pit[s]["key"]),
                     "pen": self.pen(tm, tuple(pit[s]["used"]))} for s, tm in (("away", away), ("home", home))}
        start = {"inning": inning, "half": half, "outs": outs, "bases": bases, "score": score, "idx": nxt, "pit": pit, "owner": owner}
        return away, home, teams, start

    @staticmethod
    def _apply(bases, p):
        """Update {'1B': pid, ...} with one play's runner_moves (the batter has the id of the play)."""
        new = {}
        moves = p.get("runner_moves") or []
        if p["result"] in rs.STEAL_RESULTS and not moves:
            return bases
        occ = dict(bases)
        for m in moves:
            who = p["batter_id"] if m["from"] == "BATTER" else occ.get(m["from"])
            to = m["to"]
            if who is not None and not m.get("scored") and to in ("1B", "2B", "3B"):
                new[to] = who
        return new


class SeasonSim:
    def __init__(self, inputs: Inputs, remaining_sessions: int, seed: int = 7, called: float = 0.0):
        self.I = inputs
        self.rem = remaining_sessions
        self.sam = rs.Sampler(inputs.pull_w, seed=seed, diff_w=inputs.diff_w, called=called)
        self.rng = random.Random(seed + 1)
        allg = inputs.live_games()
        self.live = [x for x in allg if x[3] is not None]               # games in progress: resumed from their state
        self.fresh = {x[4]: x for x in allg if x[3] is None}             # posted lineups, not started: played whole when their session comes
        # who plays for whom, for the team sums
        self.hit_team = {}
        for tm, lus in inputs.lineups.items():
            for lu in lus:
                for pid, _b, _s in lu:
                    self.hit_team[pid] = tm
        for tm, lu in inputs.lineup.items():
            for pid, _b, _s in lu:
                self.hit_team.setdefault(pid, tm)
        for _a, _h, teams, _st, _c in list(self.live) + list(self.fresh.values()):
            for side, tm in (("away", _a), ("home", _h)):
                for pid, _b, _s in teams[side]["hit"]:
                    self.hit_team[pid] = tm
        self.sessions = [sorted(v) for _k, v in sorted(inputs.schedule.items())]   # the sheet's remaining sessions, in order
        self.pit_team = {pid: tm for tm, ids in inputs.staff.items() for pid in ids}
        # who is already part of a game that is on (or has its lineup posted): their chances are not conditioned on playing
        self.known_bat = {pid for x in list(self.live) + list(self.fresh.values()) for sd in ("away", "home") for pid, _b, _s in x[2][sd]["hit"]}
        self.known_pit = set()
        for x in self.live:
            for sd in ("away", "home"):
                self.known_pit |= {x[3]["pit"][sd]["id"]} | set(x[3]["pit"][sd]["used"])
        for x in self.fresh.values():
            for sd in ("away", "home"):
                self.known_pit.add(x[2][sd]["pit0"][0])

    def _game(self, away, home, rng):
        I = self.I
        sa = rng.choices([p for _c, p in I.starter_pool(away)], weights=[c for c, _p in I.starter_pool(away)])[0]
        sh = rng.choices([p for _c, p in I.starter_pool(home)], weights=[c for c, _p in I.starter_pool(home)])[0]
        return {"away": I.team_side(away, sa, rng), "home": I.team_side(home, sh, rng)}

    def run(self, n: int):
        I = self.I
        bat = defaultdict(lambda: defaultdict(lambda: np.zeros(n, dtype=np.int32)))
        pit = defaultdict(lambda: defaultdict(lambda: np.zeros(n, dtype=np.int32)))
        team = defaultdict(lambda: defaultdict(lambda: np.zeros(n, dtype=np.int32)))
        rng = self.rng
        teams_ok = [t for t in I.teams if t in I.lineup and I.starter_pool(t)]
        for i in range(n):
            games = []                                   # (away, home, teams, start)
            for a, h, tm, st, _c in self.live:
                games.append((a, h, tm, st, False))
            known = self.sessions[:max(self.rem, 0)] if self.sessions else []
            for sess in known:                           # matchups from the sheet's Games tab
                for code, a, h in sess:
                    f = self.fresh.get(code)
                    games.append((a, h, f[2] if f else self._game(a, h, rng), None, f is None))
            for _ in range(max(0, self.rem - len(known))):       # no schedule for these: pair the teams at random
                order = teams_ok[:]
                rng.shuffle(order)
                for k in range(0, len(order) - 1, 2):
                    a, h = (order[k], order[k + 1]) if rng.random() < 0.5 else (order[k + 1], order[k])
                    games.append((a, h, self._game(a, h, rng), None, True))
            for a, h, tm, st, unset in games:
                r = self.sam.play(tm, st)
                sc = r["score"]
                s0 = st["score"] if st else {"away": 0, "home": 0}     # a game in progress is already one game, its runs so far and a shutout (if scoreless) in the team lines: add only the change
                for side, t, o in (("away", a, h), ("home", h, a)):
                    ot = "home" if side == "away" else "away"
                    team[t]["rs"][i] += sc[side] - s0[side]
                    team[t]["ra"][i] += sc[ot] - s0[ot]
                    team[t]["w"][i] += 1 if sc[side] > sc[ot] else 0
                    team[t]["l"][i] += 1 if sc[side] < sc[ot] else 0
                    team[t]["sho_b"][i] += (1 if sc[side] == 0 else 0) - (1 if st and s0[side] == 0 else 0)
                    team[t]["sho_p"][i] += (1 if sc[ot] == 0 else 0) - (1 if st and s0[ot] == 0 else 0)
                    team[t]["g"][i] += 0 if st else 1
                    team[t]["b_csc"][i] += r["csd"][side]          # runners this team's catchers threw out (the side that fielded)
                if unset:                        # lineups not set: remember who actually played, so a chance can be read "if he plays"
                    for pid, d in r["bat"].items():
                        if d.get("pa"):
                            bat[pid]["_u"][i] = 1
                    for pid, d in r["pit"].items():
                        if d.get("bf"):
                            pit[pid]["_u"][i] = 1
                for pid, d in r["bat"].items():
                    t = self.hit_team.get(pid)
                    for k, v in d.items():
                        bat[pid][k][i] += v
                        if t:
                            team[t]["b_" + k][i] += v
                for pid, d in r["pit"].items():
                    t = self.pit_team.get(pid)
                    for k, v in d.items():
                        pit[pid][k][i] += v
                        if t:
                            team[t]["p_" + k][i] += v
        return bat, pit, team
