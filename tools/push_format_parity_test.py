"""Checks that the Python renderer (tools/push_format.py, used by the sender) and the JS one (docs/js/push_format.js, used by the
live preview) produce identical text, over every preset, every style and the real plays in docs/data.

  pip install quickjs
  python tools/push_format_parity_test.py
"""
from __future__ import annotations

import glob
import json
import os
import random
import sys

import quickjs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import push_format as pf  # noqa: E402
import flight_summary as fs  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    meta = json.load(open(os.path.join(ROOT, "docs", "data", "meta.json"), encoding="utf-8"))
    labels, short = meta["result_labels"], meta["result_short"]
    ctx = quickjs.Context()
    ctx.eval("var window = {};")
    ctx.eval(open(os.path.join(ROOT, "docs", "js", "push_format.js"), encoding="utf-8").read())
    ctx.eval(f"var LABELS = {json.dumps(labels)}, SHORT = {json.dumps(short)};")
    ctx.eval("function run(m, fmt) { var r = window.MLNPushFmt.render(m, fmt, LABELS, SHORT); return JSON.stringify(r ? [r.title, r.body.join('\\n')] : null); }")
    presets = json.loads(ctx.eval("JSON.stringify(window.MLNPushFmt.PRESETS)"))
    samples = json.loads(ctx.eval("JSON.stringify(window.MLNPushFmt.SAMPLES.map(function (s) { return s.m; }))"))
    plays = []
    for f in sorted(glob.glob(os.path.join(ROOT, "docs", "data", "s*", "plays_*.json"))):
        plays += [m for m in json.load(open(f, encoding="utf-8")) if m.get("result") is not None]
    for m in plays:   # the batted ball each play gets in the site build (rows on disk from before the build added it)
        fl = fs.flight_for_play(m, meta["flight"])
        if fl:
            m["flight"] = fl
    games, seen = {}, set()
    for m in sorted(plays, key=lambda r: (str(r.get("game_code")), r.get("play_num") or 0)):   # rows from before these flags existed
        k = (m.get("game_code"), m.get("inning"), m.get("half"))
        m.setdefault("is_half_inning_start", k not in seen)
        seen.add(k)
        games.setdefault(m.get("game_code"), []).append(m)
    for g in games.values():
        pf.mark_situation_repeats(g)
    pf.set_teams(meta["teams"])
    ctx.eval(f"window.MLNPushFmt.setTeams({json.dumps(meta['teams'])});")
    # the custom call of every play that can have one (homers, strikeouts, double plays), Python against JS
    keys = ["result", "tags", "play_num", "leverage", "home_score", "away_score", "batting_is_home", "obc_before", "obc_after", "inning", "half", "batter_name",
            "batter_last", "featured_name", "featured_last", "def_team_abbr", "runs", "hr_streak", "is_key_moment", "is_half_inning_start", "situation_repeat", "outs_after", "off_team_abbr"]
    cand = [m for m in plays if m["result"] in ("HR", "K") or "double_play" in (m.get("tags") or []) or (m.get("runs") or 0) > 0]   # runs: the first run of a game
    ctx.eval(f"var CAND = {json.dumps([{k: m.get(k) for k in keys} for m in cand])};")
    js_calls = json.loads(ctx.eval("JSON.stringify(CAND.map(function (m) { return window.MLNPushFmt.callTitle(m); }))"))
    call_bad = sum(pf.call_title(m) != j for m, j in zip(cand, js_calls))
    called = [m for m in plays if pf.call_title(m)]
    print(f"{len(cand)} plays that can have a call: {len(called)} have one, {call_bad} mismatches")
    hits = [m for m in plays if m.get("flight") and m["result"] in ("1B", "2B", "2BWH", "3B", "HR")]
    ctx.eval(f"var HITS = {json.dumps([{**{k: m.get(k) for k in keys}, 'flight': m['flight']} for m in hits])};")
    js_heads = json.loads(ctx.eval("JSON.stringify(HITS.map(function (m) { return window.MLNPushFmt.headline(m); }))"))
    head_bad = sum(pf.headline(m) != j for m, j in zip(hits, js_heads))
    changed = [(pf.title(m), pf.headline(m)) for m in hits if pf.headline(m) != (pf.call_title(m) or pf.title(m))]
    print(f"{len(hits)} hits and homers with a batted ball: {len(changed)} reworded by the flight, {head_bad} headline mismatches; e.g. {changed[:3]}")
    random.seed(7)
    plays = samples + random.sample(plays, min(1500, len(plays))) + random.sample(called, min(300, len(called)))
    for m in plays:   # rows from a build before leverage_after existed: borrow the old field so the component is exercised
        m.setdefault("leverage_after", m.get("leverage"))
    rng = random.Random(3)
    layouts = [p[1] for p in presets]
    for key, choices in pf.CHOICES.items():   # every preset under every value of every option
        layouts += [dict(p[1], **{key: v}) for p in presets for v in choices]
    legacy = {"bs": ("glyph", "words", "bad"), "nb": ("full", "last", "bad"), "np": ("full", "last", "bad"), "wm": ("after", "change", "bad")}
    for key, choices in legacy.items():   # saves from before those options became components
        layouts += [dict(p[1], **{key: v}) for p in presets for v in choices]
    layouts += [dict(p[1], bs="words", nb="last", np="last", wm="change") for p in presets]
    layouts += [{"l": [["score", "result", "pitcher"], ["result"]], "b": "emoji", "r": r} for r in ("code", "label", "bad")]   # old saves
    layouts += [{"l": [["score", "inning"], ["bases", "outs"]], "b": b} for b in ("glyph", "emoji", "words", "bad")]
    for _ in range(80):   # random component orders, repeats, blanks and option values
        f = {"l": [[rng.choice(pf.COMPONENTS) for _ in range(rng.randint(0, 5))] for _ in range(rng.randint(1, 5))]}
        for key, choices in {**pf.CHOICES, **legacy}.items():
            if rng.random() < 0.8:
                f[key] = rng.choice(choices)
        layouts.append(f)
    layouts.append({"l": [["nope", "score"], "junk", []], "bs": "bad", "tg": 9, "ns": "full", "pv": None})
    bad = n = 0
    for m in plays:
        mj = json.dumps(m)
        for fmt in layouts:
            py = pf.render(m, fmt, labels, short)
            js = json.loads(ctx.eval(f"run({mj}, {json.dumps(fmt)})"))
            n += 1
            if (list(py) if py else None) != js:
                bad += 1
                if bad <= 5:
                    print("MISMATCH", fmt, "\n  py:", py, "\n  js:", js)
    print(f"{n} renders compared, {bad} mismatches")
    return 1 if bad or call_bad or head_bad else 0


if __name__ == "__main__":
    sys.exit(main())
