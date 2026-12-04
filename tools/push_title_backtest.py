"""Backtest of the alert titles (tools/push_format.title) over every key moment in docs/data: the title mix now against the old
tag-only titles, what changed, and the plays that still get a generic title. Read-only.

  python tools/push_title_backtest.py            # the summary
  python tools/push_title_backtest.py HIGH       # also list sample plays whose new title contains HIGH (any text)
"""
from __future__ import annotations

import collections
import glob
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import push_format as pf  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OLD_ORDER = ["walk_off", "game_winning", "triple_play", "noble_tiger", "zero_diff", "five_hundred_diff", "lead_change", "bases_loaded", "double_play",
             "steal", "high_leverage", "wpa"]
OLD_TEXT = {"walk_off": "WALK-OFF", "game_winning": "GAME-WINNING", "triple_play": "TRIPLE PLAY", "noble_tiger": "NOBLETIGER", "zero_diff": "0 DIFF",
            "five_hundred_diff": "500 DIFF", "lead_change": "LEAD CHANGE", "bases_loaded": "BASES LOADED", "double_play": "DOUBLE PLAY", "steal": "STEAL",
            "high_leverage": "HIGH LEVERAGE", "wpa": "BIG WPA"}


def old_title(m: dict, labels: dict) -> str:
    """The titles before the rewrite: the first tag in a fixed order, with the steal, tie and home run special cases."""
    tags = [OLD_TEXT[t] for t in OLD_ORDER if t in (m.get("tags") or [])][:1]
    if not tags and m.get("result") == "HR" and "run_scored" in (m.get("tags") or []):
        tags = ["HOME RUN"]
    if tags == ["STEAL"] and str(m.get("result"))[:2] in ("SB", "CS"):
        tags = [str(labels.get(m["result"]) or "STEAL").upper()]
    elif tags == ["LEAD CHANGE"] and m.get("home_score") == m.get("away_score"):
        tags = ["TIED UP"]
    return tags[0] if tags else ""


def main() -> int:
    meta = json.load(open(os.path.join(ROOT, "docs", "data", "meta.json"), encoding="utf-8"))
    labels = meta["result_labels"]
    rows: list[dict] = []
    for f in sorted(glob.glob(os.path.join(ROOT, "docs", "data", "s*", "plays_*.json"))):
        rows += [m for m in json.load(open(f, encoding="utf-8")) if m.get("result") is not None]
    seen = set()
    for m in sorted(rows, key=lambda r: (str(r.get("game_code")), r.get("play_num") or 0)):   # rows built before is_half_inning_start existed
        k = (m.get("game_code"), m.get("inning"), m.get("half"))
        m.setdefault("is_half_inning_start", k not in seen)
        seen.add(k)
    by_game = collections.defaultdict(list)
    for m in sorted(rows, key=lambda r: (str(r.get("game_code")), r.get("play_num") or 0)):
        by_game[m.get("game_code")].append(m)
    for g in by_game.values():
        pf.mark_situation_repeats(g)   # rows built before situation_repeat existed
    km = [m for m in rows if m.get("is_key_moment")]
    old = collections.Counter(old_title(m, labels) or "(blank)" for m in km)
    new = collections.Counter(pf.title(m) or "(blank)" for m in km)
    print(f"{len(km)} key moments of {len(rows)} plays; {sum(old_title(m, labels) != pf.title(m) for m in km)} titles change\n")
    print("NEW TITLES (old count in brackets for titles that existed)")
    for t, n in new.most_common():
        print(f"{n:6}  {t}" + (f"   [{old[t]}]" if t in old else ""))
    print("\nOLD TITLES NOW GONE:", {t: n for t, n in old.items() if t not in new})
    generic = [m for m in km if pf.title(m) in ("HIGH LEVERAGE", "BIG WPA")]
    print(f"\nstill generic: {len(generic)} ({collections.Counter(pf.title(m) for m in generic)})")
    print("  by result:", collections.Counter(labels.get(m["result"], m["result"]) for m in generic).most_common(8))
    says = lambda m: pf.title_says_result(pf.title(m), labels.get(m["result"], m["result"]))   # noqa: E731
    print(f"\nthe title already says the result on {sum(says(m) for m in km)} of {len(km)} key moments (a layout showing the title leaves the result out)")
    related = ("SINGLE", "DOUBLE", "TRIPLE", "HOME", "HOMER", "SLAM", "STOL", "CAUGHT", "GROUNDOUT", "FLYOUT", "STRIKEOUT", "WALK", "SAC", "PLAY", "STEAL")
    kept = collections.Counter((pf.title(m), labels.get(m["result"], m["result"])) for m in km if not says(m) and any(w in pf.title(m) for w in related))
    print("  title and result that look related but both stay:", kept.most_common(8))
    print("\nlongest titles:", sorted({pf.title(m) for m in km}, key=len, reverse=True)[:6])
    unnamed = collections.Counter(m["result"] for m in km if (m.get("runs") or 0) > 0 and m["result"] not in pf.SCORE_PHRASE and m["result"] != "HR")
    print("scoring results with no phrase (they read RUN SCORES / GO-AHEAD RUN):", dict(unnamed))
    pf.set_teams(meta["teams"])
    short = meta.get("result_short") or {}
    called = [m for m in km if pf.call_title(m)]
    games, seasons = len(by_game), len({str(c)[:2] for c in by_game})
    print(f"\nCUSTOM CALLS: {len(called)} of {len(km)} key moments, {len(called) / seasons:.1f} a season, {len(called) / games:.2f} a game")
    kind = lambda m: ("first run of the game" if not pf._play_call(m) else "HR dagger" if pf.call_title(m) == pf.DAGGER_CALL else "HR walk-off" if "walk_off" in m["tags"] else "HR grand slam" if pf.call_title(m) == pf.GRAND_SLAM_CALL   # noqa: E731
                      else "HR " + ("late / high leverage" if ("lead_change" in m["tags"] and (m.get("inning") or 0) >= 5) or (m.get("leverage") or 0) >= 1.5 else "other")
                      if m["result"] == "HR" else "strikeout" if m["result"] == "K" else "double play")
    for k, n in collections.Counter(kind(m) for m in called).most_common():
        print(f"  {k:24} {n:4}  {n / seasons:5.1f} a season")
    print("  by call:", collections.Counter(pf.call_title(m) for m in called).most_common())
    widest = sorted(called, key=lambda m: max(len(x) for x in (pf.render(m, pf.SPOTLIGHT, labels, short) or ("", ""))[1].split("\n")), reverse=True)[:3]
    for m in widest:
        r = pf.render(m, pf.SPOTLIGHT, labels, short)
        print(f"  widest body line {max(len(x) for x in r[1].split(chr(10)))}: {r[0]} | {r[1].replace(chr(10), ' / ')}")
    if len(sys.argv) > 1:
        random.seed(1)
        hits = [m for m in km if sys.argv[1] in pf.title(m)]
        print(f"\n{len(hits)} plays contain {sys.argv[1]!r}; samples:")
        for m in random.sample(hits, min(12, len(hits))):
            print(f"  {pf.title(m):28} {m['result']:6} runs={m.get('runs')} obc={m.get('obc_before')} outs_after={m.get('outs_after')} {m['tags']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
