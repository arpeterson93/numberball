"""All-Franchise teams (docs/data/all_franchise.json), read by /franchise.

For each of the 16 franchises: the players with the most WAR accumulated for that franchise (all seasons, regular season,
WAR from docs/data/war.json / MLN Reference), grouped by the position they played most for it. A player traded mid-season
has that season's WAR split between his teams by plate appearances (hitters) or outs (pitchers), from the per-session lines
in career/psessions.json. A franchise's rebrands count as the same franchise (FRANCHISES below, same list as career_build).

Position: the roster's primary position (pos1) in each season, the one with the most franchise WAR wins; pitchers (pos1 P)
carry pitcher WAR, everyone else hitter WAR. One slot per position (P, C, 1B, 2B, 3B, SS, LF, CF, RF) and a DH: the best
bat left once the position players are placed. Career stat lines are the regular-season lines with that franchise only.

An extra "MLN" entry is the same view without regard to franchise.
Output: {"updated", "franchises": [{id, name, codes, logo, p, s}], "fr": {id: {"lists": {pos: [row...]}, "max": {pos: [row...]}}}}
  lists = career WAR with the franchise; max = each player's best single season for it (ss is that one season, st its line)
  row = {id, n, l, pos, war, side ("b"|"p"), ss ([seasons]), st ({raw counts}), t (1 = the pick at that position / DH)}
The lists keep the top rows per position (leaderboard behind each card). Run after war_build.py and career_build.py.
"""
import json
import os
import sys

D = os.path.join("docs", "data")
OUT = os.path.join(D, "all_franchise.json")
FRANCHISES = [
    ["ACP"], ["GHG"], ["MAL", "OGO", "RLY"], ["POR"], ["CIN", "ASS"], ["HMH"], ["OO", "REK"], ["SMD"],
    ["LPJ", "BBG", "BBEG"], ["VAN", "HFX"], ["SUN"], ["GRZ"], ["KYM", "CAR"], ["OAK", "SHH", "BUF", "KC"],
    ["BFB", "MIA"], ["NO", "RC"],
]
POS = ["P", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF"]
KEEP = 10
BAT_KEYS = ["pa", "ab", "h", "2b", "3b", "hr", "rbi", "bb", "sf", "sb", "r", "k"]
PIT_KEYS = ["outs", "er", "h", "bb", "k", "w", "l", "sv", "dp", "hd"]


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    war = load(os.path.join(D, "war.json"))
    tot = load(os.path.join(D, "career", "totals.json"))["players"]
    ps = load(os.path.join(D, "career", "psessions.json"))
    live_meta = load(os.path.join(D, "meta.json"))
    live = int(live_meta["season"])
    fr_of = {ab: gi for gi, grp in enumerate(FRANCHISES) for ab in grp}

    # regular-season lines per (side, pid, season, franchise): the stat counts and the weight for splitting a traded season's WAR
    lines = {}
    for side, sd in (("bat", "b"), ("pit", "p")):
        keys = ps["keys"][side]
        for r in ps[side]:
            if r[3] or r[4] not in fr_of:                 # postseason / unknown team
                continue
            a = lines.setdefault((sd, r[0], r[1], fr_of[r[4]]), {})
            for k, v in zip(keys, r[6:6 + len(keys)]):
                a[k] = a.get(k, 0) + v
    # who is listed where each season
    pos1, last = {}, {}
    for s in range(1, live + 1):
        path = os.path.join(D if s == live else os.path.join(D, "s%02d" % s), "players.json")
        if not os.path.exists(path):
            continue
        for p in load(path):
            pos1[(p["id"], s)] = p.get("pos1") or ""
            last[p["id"]] = p.get("last_name") or p.get("name") or ""

    # WAR per (pid, franchise, season, side) with the season's WAR split by weight across the franchises he played for
    entries = {}   # (pid, fr) -> {"war": by position, "seasons": set, "side": side}
    seas = {}      # (pid, fr) -> {season: (WAR for that franchise, listed position, side)}
    for sn, w in war["seasons"].items():
        s = int(sn)
        for sd, rows, tmi in (("b", w["h"], 2), ("p", w["p"], 3)):
            for spid, row in rows.items():
                pid = int(spid)
                pos = pos1.get((pid, s), "")
                if (sd == "p") != (pos == "P"):          # pitchers carry pitcher WAR, everyone else hitter WAR
                    continue
                wt = {fr: (lines.get((sd, pid, s, fr)) or {}).get("pa" if sd == "b" else "outs", 0) for fr in range(len(FRANCHISES))}
                wt = {fr: v for fr, v in wt.items() if v}
                if not wt:                                # no session lines: use the team on the WAR row
                    codes = [c for c in (row[tmi] or "").split("/") if c in fr_of]
                    wt = {fr_of[c]: 1 for c in codes[:1]}
                tot_w = sum(wt.values())
                for fr, v in wt.items():
                    e = entries.setdefault((pid, fr), {"pos": {}, "ss": set(), "side": sd, "war": 0.0})
                    share = row[0] * v / tot_w
                    e["war"] += share
                    e["pos"][pos or "?"] = e["pos"].get(pos or "?", 0) + share
                    e["ss"].add(s)
                    seas.setdefault((pid, fr), {})[s] = (share, pos or "?", sd)

    def pick(rows):
        """rows: [(row, side, position)] -> {pos: [row...]} ranked by WAR, with t = 1 on each position's pick and on the DH."""
        cands = {p: [] for p in POS}
        bats = []
        for row, sd, ppos in rows:
            if sd == "p":
                cands["P"].append(row)
            elif ppos in cands:
                cands[ppos].append(row)
                bats.append(row)
            else:
                bats.append(row)
        placed = set()
        for p in POS:
            cands[p].sort(key=lambda r: -r["war"])
            if cands[p]:
                cands[p][0]["t"] = 1
                placed.add(cands[p][0]["id"])
        bats.sort(key=lambda r: -r["war"])
        dh = [r for r in bats if r["id"] not in placed]
        if dh:
            dh[0]["t"] = 1
        cands["DH"] = dh
        return {p: rows[:KEEP] for p, rows in cands.items()}

    all_lines = {}   # (side, pid, season) -> counts across every franchise, for the All MLN team
    for (sd_, pid_, s_, _fr), a_ in lines.items():
        b_ = all_lines.setdefault((sd_, pid_, s_), {})
        for k_, v_ in a_.items():
            b_[k_] = b_.get(k_, 0) + v_

    def stat_line(sd, pid, gi, seasons):
        acc = {}
        for s_ in seasons:
            for k, v in ((all_lines.get((sd, pid, s_)) if gi is None else lines.get((sd, pid, s_, gi))) or {}).items():
                acc[k] = acc.get(k, 0) + v
        return {k: acc[k] for k in (BAT_KEYS if sd == "b" else PIT_KEYS) if acc.get(k)}

    out_fr = {}
    for gi, grp in enumerate(FRANCHISES):
        career, best = [], []
        for (pid, fr), e in entries.items():
            if fr != gi:
                continue
            name = tot.get(str(pid), {}).get("n") or str(pid)
            ln = last.get(pid) or name
            ppos = max(e["pos"], key=lambda k: e["pos"][k])
            career.append(({"id": pid, "n": name, "l": ln, "pos": ppos, "war": round(e["war"], 3), "side": e["side"], "ss": sorted(e["ss"]),
                            "st": stat_line(e["side"], pid, gi, e["ss"])}, e["side"], ppos))
            # Max: the player's best single season for the franchise, at the position he was listed that season
            bs = max(seas[(pid, fr)], key=lambda k: seas[(pid, fr)][k][0])
            bw, bpos, bsd = seas[(pid, fr)][bs]
            best.append(({"id": pid, "n": name, "l": ln, "pos": bpos, "war": round(bw, 3), "side": bsd, "ss": [bs],
                          "st": stat_line(bsd, pid, gi, [bs])}, bsd, bpos))
        out_fr[grp[-1]] = {"lists": pick(career), "max": pick(best)}
    # All MLN: the same picks without regard to franchise (career = every season in MLN, max = best single season anywhere)
    agg = {}   # (pid, side) -> {season: [WAR across franchises, position]}
    for (pid, fr_), d in seas.items():
        for s_, (share, pos, sd) in d.items():
            a = agg.setdefault((pid, sd), {}).setdefault(s_, [0.0, pos, {}])
            a[0] += share
            a[2][fr_] = a[2].get(fr_, 0) + share
    m_career, m_best = [], []
    for (pid, sd), d in agg.items():
        name = tot.get(str(pid), {}).get("n") or str(pid)
        ln = last.get(pid) or name
        pw, fw = {}, {}
        for s_, (w_, pos, fs_) in d.items():
            pw[pos] = pw.get(pos, 0) + w_
            for f_, v_ in fs_.items():
                fw[f_] = fw.get(f_, 0) + v_
        ppos = max(pw, key=lambda k: pw[k])
        ss = sorted(d)
        m_career.append(({"id": pid, "n": name, "l": ln, "pos": ppos, "war": round(sum(v[0] for v in d.values()), 3), "side": sd, "ss": ss,
                          "fr": FRANCHISES[max(fw, key=lambda k: fw[k])][-1], "st": stat_line(sd, pid, None, ss)}, sd, ppos))
        bs = max(d, key=lambda k: d[k][0])
        m_best.append(({"id": pid, "n": name, "l": ln, "pos": d[bs][1], "war": round(d[bs][0], 3), "side": sd, "ss": [bs],
                        "fr": FRANCHISES[max(d[bs][2], key=lambda k: d[bs][2][k])][-1], "st": stat_line(sd, pid, None, [bs])}, sd, d[bs][1]))
    out_fr["MLN"] = {"lists": pick(m_career), "max": pick(m_best)}
    teams = live_meta.get("teams") or {}
    franchises = [{"id": "MLN", "name": "All-MLN", "codes": [], "logo": "", "p": "", "s": ""}]
    for grp in FRANCHISES:
        cur = grp[-1]
        t = teams.get(cur, {})
        franchises.append({"id": cur, "name": t.get("name") or cur, "codes": grp, "logo": t.get("logo_url") or "", "p": t.get("primary_hex") or "", "s": t.get("secondary_hex") or ""})
    franchises.sort(key=lambda f: (f["id"] != "MLN", f["name"]))
    out = {"updated": war.get("updated", ""), "franchises": franchises, "fr": out_fr}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"), ensure_ascii=False)
    print("all_franchise.json:", os.path.getsize(OUT), "bytes")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # keep CI green; the page shows a message if the file is missing
        print("all_franchise_build failed:", e, file=sys.stderr)
