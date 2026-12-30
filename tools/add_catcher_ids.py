"""One-off: put the catcher the play row names onto each archive caught-stealing play in docs/data/sNN/plays_*.json.

key_moments_build now writes "catcher_id" on those plays itself; the archive seasons are committed (not rebuilt by CI), so this patches
them in place from the archive sheet instead of re-running the whole archive build. Touches only moments that are caught stealing and
lack the field, and writes each file back in the build's own compact format.

    python tools/add_catcher_ids.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import key_moments_build as kmb  # noqa: E402
import utils  # noqa: E402

DATA = os.path.join("docs", "data")


def main() -> None:
    plays = utils.read_mln_plays_from_sheet(kmb.ARCHIVE_SHEET_ID, tab="Plays", gid=kmb.ARCHIVE_PLAYS_GID)
    cat = {}
    for p in plays:
        if p.get("result") in kmb.CAUGHT_STEALING_CODES and p.get("catcher_id"):
            cat[(str(p["game_code"]), int(p["play_num"]))] = int(p["catcher_id"])
    print(f"{len(cat)} caught-stealing plays with a catcher in the archive sheet")
    done = miss = 0
    for sd in sorted(os.listdir(DATA)):
        d = os.path.join(DATA, sd)
        if not (sd.startswith("s") and sd[1:].isdigit() and os.path.isdir(d)):
            continue
        for name in sorted(os.listdir(d)):
            if not (name.startswith("plays_") and name.endswith(".json")):
                continue
            path = os.path.join(d, name)
            with open(path, encoding="utf-8") as fh:
                rows = json.load(fh)
            n = 0
            for m in rows:
                if m.get("result") in kmb.CAUGHT_STEALING_CODES and "catcher_id" not in m:
                    cid = cat.get((str(m["game_code"]), int(m["play_num"])))
                    if cid:
                        m["catcher_id"] = cid
                        n += 1
                    else:
                        miss += 1
            if n:
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(rows, fh, separators=(",", ":"), ensure_ascii=False)
                done += n
    print(f"patched {done} plays, {miss} without a catcher on the row")


if __name__ == "__main__":
    main()
