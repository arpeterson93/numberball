"""Checks tools/flight_summary.py against the real flightParams in docs/js/app.js, run in quickjs, over every play on disk.

  pip install quickjs
  python tools/flight_parity_test.py [meta.json]      # default: docs/data/meta.json
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys

import quickjs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flight_summary as fs  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = open(os.path.join(ROOT, "docs", "js", "app.js"), encoding="utf-8").read()
FUNCS = ["signedCirc", "lastDigit", "clamp", "effectiveHand", "fenceAt", "clampToFence", "tableVal", "tableLookup", "binomialKernel", "edgeSmooth",
         "buildSmoothedSamples", "smoothedLookup", "boundaryRFt", "scaleSamples", "clampFairTerritory", "distanceCap", "stationsLookup", "launchAngleFor",
         "classifySprayBucket", "flightParams"]
VARS = ["FENCE_DEPTH_FT", "SPRAY_BUCKETS", "BOUNDARY_SAMPLE_STEP_DEG", "BOUNDARY_TABLE", "BOUNDARY_SMOOTH_HALF", "FAIR_OFFSET_MAX_DEG",
        "FIELD_BOUNDARY_MARGIN_FT", "CAUGHT_IN_AIR"]


def func(name: str) -> str:
    m = re.search(r"\n  function " + name + r"\(", SRC)
    assert m, name
    i = m.start() + 1
    depth, j = 0, SRC.index("{", i)
    while True:
        c = SRC[j]
        depth += (c == "{") - (c == "}")
        j += 1
        if depth == 0:
            return SRC[i:j]


def var(name: str) -> str:
    m = re.search(r"\n  var " + name + r" = ", SRC)
    assert m, name
    i, depth, j = m.start() + 1, 0, m.end()
    while True:
        c = SRC[j]
        depth += (c in "[{(") - (c in "]})")
        j += 1
        if depth == 0 and c == ";":
            return SRC[i:j]
        if depth == 0 and SRC[j:j + 1] == "\n" and c in "]}":
            continue


def main() -> int:
    ctx = quickjs.Context()
    ctx.eval("var window = {};")
    ctx.eval(open(os.path.join(ROOT, "docs", "js", "trajectory.js"), encoding="utf-8").read())
    ctx.eval("var KMTraj = window.KMTraj;")
    code = "\n".join(var(v) for v in VARS[:7] + VARS[7:]) + "\n" + "\n".join(func(f) for f in FUNCS)
    code += ("\nfor (var h = 0; h <= BOUNDARY_SMOOTH_HALF; h++) BOUNDARY_SMOOTH_KERNELS.push(binomialKernel(h));"
             "\nvar SMOOTHED_BOUNDARY_R = buildSmoothedSamples(BOUNDARY_TABLE, 45);"
             "\nfunction nearestFielder() { return null; }")
    code = code.replace("var BOUNDARY_SAMPLE_STEP_DEG", "var BOUNDARY_SMOOTH_KERNELS = [];\nvar BOUNDARY_SAMPLE_STEP_DEG", 1)
    ctx.eval(code)
    meta_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs", "data", "meta.json")
    tables = json.load(open(meta_path, encoding="utf-8"))["flight"]
    ctx.eval("var TABLES = " + json.dumps(tables) + ";")
    ctx.eval("function run(p) { var f = flightParams(p, TABLES); return f ? JSON.stringify({la: f.la, ev: f.ev, d: f.distance, ang: f.angle, over: f.clearedFence}) : 'null'; }")
    n = bad = nones = 0
    worst = 0.0
    files = sorted(glob.glob(os.path.join(ROOT, "docs", "data", "s*", "plays_*.json")) + glob.glob(os.path.join(ROOT, "docs", "data", "plays_*.json")))
    for f in files:
        for p in json.load(open(f, encoding="utf-8")):
            keys = {k: p.get(k) for k in ("result", "pitch", "swing", "diff", "batter_hand", "obc_before")}
            js = json.loads(ctx.eval("run(" + json.dumps(keys) + ")"))
            py = fs.flight_summary(keys, tables)
            if js is None or py is None:
                if (js is None) != (py is None):
                    bad += 1
                    print("presence differs:", keys, js, py)
                nones += js is None
                continue
            n += 1
            ex = py["_exact"]
            dev = max(abs(js["la"] - ex["la"]), abs(js["ev"] - ex["ev"]), abs(js["d"] - ex["dist"]), abs(js["ang"] - ex["angle"]))
            worst = max(worst, dev)
            if dev > 1e-6 or js["over"] != py["over"]:
                bad += 1
                if bad <= 8:
                    print("MISMATCH", keys, js, {k: v for k, v in py.items() if k != "_exact"}, ex)
    print(f"{n} batted balls compared ({nones} plays with none), worst deviation {worst:.2e}, {bad} mismatches")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
