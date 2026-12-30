"""Gate for the Build Record Chances workflow: has the sheet changed since the published chances were simulated?
(writes run=true|false and hash=<sheet hash> to $GITHUB_OUTPUT)

  python tools/records_odds_gate.py

The chances take several minutes to simulate, so they run on their own half-hourly schedule (records_odds.yml) and only when the
sheet tabs the build reads differ from the ones the published file was built from (its "src" field). A run with FORCE=true always builds.
Any problem reading either side means build. Standard library only.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import should_deploy  # noqa: E402

RAW = "https://raw.githubusercontent.com/{repo}/records-odds/records_odds.json"


def main() -> None:
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    try:
        h = should_deploy.inputs_hash()
    except Exception as e:  # noqa: BLE001
        print(f"sheet read failed ({e!r})")
        h = None
    go, why = True, "forced run"
    if os.environ.get("FORCE", "").lower() != "true":
        try:
            req = urllib.request.Request(RAW.format(repo=os.environ.get("GITHUB_REPOSITORY", "")) + f"?t={os.times()[4]}", headers={"User-Agent": "records-odds-gate"})
            with urllib.request.urlopen(req, timeout=60) as r:
                cur = json.loads(r.read()).get("src")
            go, why = (h is None or cur != h), "sheet unchanged since the published chances" if cur == h else "sheet changed"
        except Exception as e:  # noqa: BLE001
            go, why = True, f"no published chances to compare with ({e!r})"
    print(f"run={str(go).lower()} ({why})")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"run={str(go).lower()}\nhash={h or ''}\n")


if __name__ == "__main__":
    main()
