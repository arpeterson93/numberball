"""Fielding lines for the player modal's Fielding view (Baseball Reference style, minus errors).

The game never records who fielded a ball, so the credit comes from the Gameday animation itself: the same
KMFlight.fieldingChainDetail the scorecard notation (6-4-3, F8, 3U) is drawn from runs in headless Chromium over
every out in play. The last fielder in a chain gets the putout, everyone before gets an assist, and a base leg
that is itself an out (a double play pivot) gives its receiver a putout too. Strikeouts are a putout for the
catcher; a caught stealing is an assist for the catcher and a putout for whoever covers the bag (SS at 2nd, 3B at
3rd, the catcher at home - the animation's own STEAL_COVER_POSITION). Stolen bases and caught stealings are
charged to the catcher in the defensive lineup. Games, starts and innings come from the defensive lineup that
every play carries from S11 on (earlier seasons name only the pitcher, so they are skipped) (outs recorded while a player stands at a position, so an inning is thirds).

Runs AFTER career_build.py (same inputs: every season's plays_*.json, meta.json and players.json). Needs
Playwright + Chromium. Writes under docs/data/career/:

    f/<player_id>.json     {"s": {"13": {"C": [g, gs, outs, po, a, dp, sb, cs], ..., "DH": [g, gs, outs, 0...], "TOT": [...]}, "12p": {...}}}
                           (DH: games, starts and innings only; TOT adds the DH's games, starts and innings to the fielding positions)
    fielding_lg.json       {"13": {"C": [g, outs, po, a, sb, cs], ...}, "12p": {...}}  league sums per season and position

Run from the repo root:  python -u fielding_build.py [--season 12]
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import time
from collections import Counter, defaultdict

import career_build as cb
import key_moments_build as kmb

POSITIONS = ("P", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF")
STEAL_COVER = {"1B": "1B", "2B": "SS", "3B": "3B", "HOME": "C"}   # app.js STEAL_COVER_POSITION, plus the two it leaves out
STRIKEOUT_OUTS = kmb.STRIKEOUT_CODES | {"AutoK", "bAuto"} if hasattr(kmb, "STRIKEOUT_CODES") else {"K", "AutoK", "bAuto"}
STEAL_OK = set(kmb.STEAL_SUCCESS_CODES) | set(kmb.STEAL_SUCCESS_MULTI_CODES)   # AutoSB has no throw, so no catcher is charged
STEAL_CS = set(kmb.CAUGHT_STEALING_CODES)

# [g, gs, outs, po, a, dp, sb, cs]
G, GS, OUTS, PO, A, DP, SB, CS = range(8)

CHAIN_JS = """(a) => {
    KMFlight.setProbeFlightTables(a.tables);
    var out = [], errs = [];
    a.plays.forEach(function (m, i) {
        try {
            var r = KMFlight.resolvePlayFlightReconciled(m);
            var d = KMFlight.fieldingChainDetail(m, r && r.flight);
            out.push(d ? { c: d.map(function (e) { return [e.pos, e.base]; }), air: !!(r.flight && ["fly_ball", "pop_up", "line_drive"].indexOf(r.flight.archetype) >= 0) } : null);
        } catch (e) { out.push(null); errs.push((m.moment_id || "?") + ": " + e.message); }
    });
    return { chains: out, errs: errs };
}"""


def resolve_ids(roster: list[dict]) -> tuple[dict, set[str]]:
    """name -> id for names held by one player; a name several players share (the banned players are all "BANNED PLAYER") is also
    keyed (name, spd, eye), the two ratings every defense entry carries, when that pair picks one of them out."""
    seen: dict[str, set] = defaultdict(set)
    rate: dict[tuple, set] = defaultdict(set)
    for p in roster:
        if p.get("id") and p.get("name"):
            seen[p["name"]].add(p["id"])
            b = p.get("bld") or {}
            rate[(p["name"], b.get("spd"), b.get("eye"))].add(p["id"])
    unique: dict = {n: next(iter(ids)) for n, ids in seen.items() if len(ids) == 1}
    dups = {n for n, ids in seen.items() if len(ids) > 1}
    for k, ids in rate.items():
        if k[0] in dups and len(ids) == 1:
            unique[k] = next(iter(ids))
    return unique, {n for n in dups if not any(isinstance(k, tuple) and k[0] == n for k in unique)}


def pid_of(entry, by_name: dict):
    """The player id for a defense entry [name, last, spd, eye]."""
    name = entry[0] if entry else None
    if name in by_name:
        return by_name[name]
    if entry and len(entry) > 3 and (name, entry[2], entry[3]) in by_name:
        return by_name[(name, entry[2], entry[3])]
    m = re.fullmatch(r"Player (\d+)", name or "")
    return int(m.group(1)) if m else None


def credits(play: dict, chain, air: bool):
    """[(position, 'po'|'a'|'dp', n)] for one play, or None when the play has no out to account for."""
    outs = (play.get("outs_after") or 0) - (play.get("outs_before") or 0)
    res = play.get("result") or ""
    if outs <= 0:
        return [], 0
    out = []
    if res in STRIKEOUT_OUTS:
        out.append(("C", "po", outs))
        return out, outs
    if res in STEAL_CS:
        base = next((mv.get("assist") for mv in (play.get("runner_moves") or []) if mv.get("to") == "OUT"), None)
        cover = STEAL_COVER.get(base)
        if cover is None:
            return None, outs
        if cover != "C":
            out.append(("C", "a", 1))
        out.append((cover, "po", 1))
        return out, 1
    if not chain:
        return None, outs
    pos = [c[0] for c in chain]
    n_po = 0
    if len(chain) == 1:
        out.append((pos[0], "po", outs))
        n_po = outs
    else:
        if air:                                   # the catch itself is the first out, whoever then throws
            out.append((pos[0], "po", 1))
            n_po += 1
        for i, (p, base) in enumerate(chain):
            if i < len(chain) - 1:
                out.append((p, "a", 1))
            if i >= 1 and base is not None:
                out.append((p, "po", 1))
                n_po += 1
        if n_po < outs:                           # the fielder stepped on a bag himself before throwing (the chain collapses him into one touch)
            out.append((pos[0], "po", outs - n_po))
            n_po = outs
    return out, n_po


# ---------------------------------------------------------------- per-game store
# A game's fielding credits never change once it is final, so each final game is worked out once (this is the only part that needs the
# browser: the chain of fielders comes from the Gameday animation code) and kept in fielding/sNN.json, committed like the lineup snapshots.
# Later builds only add the stored games up. Games still in progress are left out until they finish. If the animation's fielding logic
# changes, run with --refresh (the workflow has a "refresh_fielding" input) or bump STORE_VERSION to work every game out again.
STORE_DIR = "fielding"
STORE_VERSION = 4   # 4: who covers second chosen by a race (not the spray side), so some infield assists/putouts moved between 2B and SS
# 3: fly-ball catcher chosen with each fielder's own speed, and air-ball spray pulled in before the physics (who catches a fly ball changed)
# (2: first baseman flips to the covering pitcher only once the ball reaching him is counted (3-1 plays now exist))


def store_path(season: int) -> str:
    return os.path.join(STORE_DIR, f"s{season:02d}.json")


def load_store(season: int) -> dict:
    p = store_path(season)
    if not os.path.exists(p):
        return {}
    d = cb._load(p)
    return d.get("games", {}) if d.get("v") == STORE_VERSION else {}


def save_store(season: int, games: dict) -> None:
    os.makedirs(STORE_DIR, exist_ok=True)
    with open(store_path(season), "w", encoding="utf-8") as fh:
        json.dump({"v": STORE_VERSION, "games": dict(sorted(games.items()))}, fh, separators=(",", ":"))


class Acc:
    """The running totals (one game's, or everything's)."""

    def __init__(self):
        self.games: dict[tuple, set] = defaultdict(set)      # (pid, key, pos or None) -> games played
        self.starts: dict[tuple, set] = defaultdict(set)
        self.stat: dict[tuple, list] = defaultdict(lambda: [0] * 8)   # (pid, key, pos) -> counting columns (g/gs filled at the end)
        self.lg: dict[tuple, list] = defaultdict(lambda: [0] * 6)     # (key, pos) -> g, outs, po, a, sb, cs
        self.lg_games: dict[tuple, set] = defaultdict(set)
        self.audit: Counter = Counter()
        self.unresolved: Counter = Counter()


def pack(acc: Acc, key: str) -> dict:
    """One game's totals as JSON (every set holds just that game)."""
    return {"k": key,
            "st": [[pid, pos, row] for (pid, _k, pos), row in acc.stat.items()],
            "g": [[pid, pos or ""] for (pid, _k, pos) in acc.games],
            "gs": [[pid, pos or ""] for (pid, _k, pos) in acc.starts],
            "lg": [[pos, row] for (_k, pos), row in acc.lg.items()],
            "lgg": [[pos, team] for (_k, pos), sset in acc.lg_games.items() for (_c, team) in sset],
            "au": dict(acc.audit)}


def merge(total: Acc, code: str, c: dict) -> None:
    key = c["k"]
    for pid, pos, row in c["st"]:
        t = total.stat[(pid, key, pos)]
        for i, v in enumerate(row):
            t[i] += v
    for pid, pos in c["g"]:
        total.games[(pid, key, pos or None)].add(code)
    for pid, pos in c["gs"]:
        total.starts[(pid, key, pos or None)].add(code)
    for pos, row in c["lg"]:
        t = total.lg[(key, pos)]
        for i, v in enumerate(row):
            t[i] += v
    for pos, team in c["lgg"]:
        total.lg_games[(key, pos)].add((code, team))
    for k, v in c["au"].items():
        total.audit[k] += v


def play_game(plays: list[dict], chain_at: dict, by_name: dict, key: str, acc: Acc) -> None:
    """Credit one game's plays (sorted) into acc; chain_at maps a play's index in `plays` to its fielder chain."""
    seen_game_side: set = set()
    for i, m in enumerate(plays):
        defense = m.get("defense") or {}
        ids: dict[str, int] = {}
        for pos in POSITIONS:
            d = defense.get(pos)
            if not d:
                continue
            pid = pid_of(d, by_name)
            if pid is None:
                acc.unresolved[d[0]] += 1
                continue
            ids[pos] = pid
        code = m["game_code"]
        side = (code, m.get("def_team_abbr"))
        starter = side not in seen_game_side
        seen_game_side.add(side)
        outs = max((m.get("outs_after") or 0) - (m.get("outs_before") or 0), 0)
        # the DH sits while his team is in the field: a game, a start and the innings it plays, but no chances, and no
        # part in the league rates, and only games, starts and innings in the Total line (the play's `dh` entry comes from key_moments_build)
        dh = m.get("dh")
        dh_pid = pid_of(dh, by_name) if dh else None
        if dh_pid is not None:
            acc.games[(dh_pid, key, "DH")].add(code)
            acc.games[(dh_pid, key, None)].add(code)
            if starter:
                acc.starts[(dh_pid, key, "DH")].add(code)
                acc.starts[(dh_pid, key, None)].add(code)
            acc.stat[(dh_pid, key, "DH")][OUTS] += outs
        for pos, pid in ids.items():
            acc.games[(pid, key, pos)].add(code)
            acc.games[(pid, key, None)].add(code)
            acc.lg_games[(key, pos)].add((code, m.get("def_team_abbr")))
            if starter:
                acc.starts[(pid, key, pos)].add(code)
                acc.starts[(pid, key, None)].add(code)
            acc.stat[(pid, key, pos)][OUTS] += outs
            acc.lg[(key, pos)][1] += outs
        res_code = m["result"]
        ch = chain_at.get(i)
        cr, n_po = credits(m, ch["c"] if ch else None, bool(ch and ch["air"]))
        if outs:
            acc.audit["out_plays"] += 1
            if cr is None:
                acc.audit["no_credit"] += 1
                acc.audit[f"no_credit:{res_code}"] += 1
                continue
            if n_po != outs:
                acc.audit["po_mismatch"] += 1
                acc.audit[f"po_mismatch:{res_code}"] += 1
            involved = set()
            for pos, kind, n in cr:
                pid = ids.get(pos)
                if pid is None:
                    acc.audit["credit_no_player"] += 1
                    continue
                acc.stat[(pid, key, pos)][PO if kind == "po" else A] += n
                acc.lg[(key, pos)][2 if kind == "po" else 3] += n
                involved.add((pid, pos))
            if outs >= 2:
                for pid, pos in involved:
                    acc.stat[(pid, key, pos)][DP] += 1
        if res_code in STEAL_OK or res_code in STEAL_CS:
            cpid = ids.get("C")
            if cpid is not None:
                col = SB if res_code in STEAL_OK else CS
                acc.stat[(cpid, key, "C")][col] += 1
                acc.lg[(key, "C")][4 if col == SB else 5] += 1


class Chains:
    """The headless browser that runs the animation's fielder logic; started only when a game has to be worked out."""

    def __init__(self):
        self.pw = self.browser = self.page = None

    def run(self, plays: list[dict], tables) -> dict:
        if self.page is None:
            from playwright.sync_api import sync_playwright
            self.pw = sync_playwright().start()
            self.browser = self.pw.chromium.launch()
            self.page = self.browser.new_page()
            self.page.goto(pathlib.Path("docs/index.html").resolve().as_uri())
            self.page.wait_for_function("window.KMFlight != null")
        return self.page.evaluate(CHAIN_JS, {"plays": plays, "tables": tables})

    def close(self):
        if self.browser:
            self.browser.close()
            self.pw.stop()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", type=int, help="only this season (debugging)")
    ap.add_argument("--out", default=os.path.join(cb.DATA, "career"))
    ap.add_argument("--refresh", action="store_true", help="work every final game out again, ignoring the store")
    ap.add_argument("--check", action="store_true", help="only report whether a final game is missing from the store (no browser, writes nothing)")
    args = ap.parse_args()

    t0 = time.time()
    total = Acc()
    chains = Chains()
    todo = skipped_live = reused = 0

    for season, sdir in cb.season_dirs():
        if args.season and season != args.season:
            continue
        meta = cb._load(os.path.join(sdir, "meta.json"))
        roster = cb._load(os.path.join(sdir, "players.json"))
        live_season = os.path.abspath(sdir) == os.path.abspath(cb.DATA)
        # lineups with every fielder are only on the plays from S11 on; before that a play names just the pitcher (and sometimes the
        # catcher), so no fielder could be credited without guessing - those seasons are left out
        probe = [m for sn in meta.get("sessions", []) if os.path.exists(os.path.join(sdir, f"plays_{sn:02d}.json"))
                 for m in cb._load(os.path.join(sdir, f"plays_{sn:02d}.json"))[:60]]
        if not probe or sum(len(m.get("defense") or {}) >= 8 for m in probe) < len(probe) / 2:
            print(f"  S{season}: no defensive lineups on the plays, skipped")
            continue
        by_name, dup_names = resolve_ids(roster)
        post = cb.post_sessions(meta)
        tables = meta["flight"]
        store = {} if args.refresh else load_store(season)
        new_games: dict[str, dict] = {}
        for session in meta.get("sessions", []):
            path = os.path.join(sdir, f"plays_{session:02d}.json")
            if not os.path.exists(path):
                continue
            key = f"{season}p" if session in post else str(season)
            plays = [m for m in cb._load(path) if m.get("result") is not None]
            plays.sort(key=lambda m: (m["game_code"], m["play_num"]))
            by_game: dict[str, list] = defaultdict(list)
            for m in plays:
                by_game[m["game_code"]].append(m)
            work: list[tuple[str, list]] = []
            for code, gp in by_game.items():
                final = (not live_season) or any(m.get("is_game_final") for m in gp)
                if not final:
                    skipped_live += 1
                    continue
                if code in store:
                    merge(total, code, store[code])
                    reused += 1
                else:
                    work.append((code, gp))
            todo += len(work)
            if args.check or not work:
                continue
            flat: list[dict] = []                     # the out plays of every game to work out, run through the browser in one go
            slots: list[tuple[str, int, int]] = []
            for code, gp in work:
                for i, m in enumerate(gp):
                    if (m.get("outs_after") or 0) > (m.get("outs_before") or 0) and m["result"] not in STRIKEOUT_OUTS and m["result"] not in STEAL_CS:
                        slots.append((code, i, len(flat)))
                        flat.append(m)
            res = chains.run(flat, tables)
            for e in res["errs"][:3]:
                print(f"  S{season} session {session}: {e}")
            chain_of = {(code, i): res["chains"][j] for code, i, j in slots}
            for code, gp in work:
                acc = Acc()
                acc.audit["js_errors"] = 0
                play_game(gp, {i: chain_of[(code, i)] for i in range(len(gp)) if (code, i) in chain_of}, by_name, key, acc)
                packed = pack(acc, key)
                store[code] = new_games[code] = packed
                merge(total, code, packed)
                total.unresolved.update(acc.unresolved)
            total.audit["js_errors"] += len(res["errs"])
            print(f"  S{season} session {session}: {len(work)} games worked out, {len(flat)} outs run  ({time.time() - t0:.0f}s)")
        if new_games:
            save_store(season, store)
        if dup_names:
            print(f"  S{season}: {len(dup_names)} duplicated roster names left unresolved")
    chains.close()
    if args.check:
        print(f"fielding: {todo} final games not in the store yet ({reused} stored, {skipped_live} still live)")
        gh = os.environ.get("GITHUB_OUTPUT")
        if gh:
            with open(gh, "a", encoding="utf-8") as fh:
                fh.write(f"work={'true' if todo else 'false'}\n")
        return
    games, starts, stat, lg, lg_games, audit, unresolved = total.games, total.starts, total.stat, total.lg, total.lg_games, total.audit, total.unresolved

    # per-player files; the TOT row's G/GS count each game once and its outs are the sum over positions
    per: dict[int, dict] = defaultdict(lambda: defaultdict(dict))
    for (pid, key, pos), row in stat.items():
        if pos is None:
            continue
        row = row[:]
        row[G] = len(games[(pid, key, pos)])
        row[GS] = len(starts.get((pid, key, pos), ()))
        per[pid][key][pos] = row
    for pid, keys in per.items():
        for key, rows in keys.items():
            tot = [0] * 8
            for p, r in rows.items():
                for c in range(2, 8):                 # a DH row holds innings only, so it adds just those
                    tot[c] += r[c]
            tot[G] = len(games[(pid, key, None)])
            tot[GS] = len(starts.get((pid, key, None), ()))
            rows["TOT"] = tot
    os.makedirs(os.path.join(args.out, "f"), exist_ok=True)
    for pid, keys in per.items():
        cb._write(os.path.join(args.out, "f", f"{pid}.json"), {"s": keys})
    lg_out: dict[str, dict] = defaultdict(dict)
    for (key, pos), v in lg.items():
        row = v[:]
        row[0] = len(lg_games[(key, pos)])
        lg_out[key][pos] = row
    cb._write(os.path.join(args.out, "fielding_lg.json"), lg_out)

    print(f"{len(per)} players, {sum(len(k) for k in per.values())} player-seasons in {time.time() - t0:.0f}s")
    for k, v in sorted(audit.items()):
        print(f"  audit {k}: {v}")
    if unresolved:
        print("  unresolved defender names:", unresolved.most_common(8))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
