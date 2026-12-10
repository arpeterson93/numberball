"""Does a pitcher's pitch follow the BATTER's previous swing (whoever it was against, whatever game)?

For every PA: d = circular signed distance from the batter's previous swing to this pitch. If a pitcher keys off what a
batter last swung, their d values bunch up somewhere more than they would with swings picked at random. The null shuffles
the previous swings among the same pitcher's PAs of the same season, which keeps both the pitch and the swing habits and
breaks only the link.

  1. per pitcher: chi-square of d over 10 bins against the shuffled distribution (share significant at p < .05; chance 5%)
  2. pooled: how often the pitch lands near the previous swing, or opposite it, against shuffled
  3. walk-forward log-loss: does blending (previous swing + the pitcher's past d's) into the pitcher's past-pitch density
     beat that density alone, and beat the same blend built on shuffled swings?
  4. do pitchers who look patterned in the first half of their history stay that way in the second?

Run (uses the local plays copy, see tools/local_plays.py):  python tools/pitch_batter_prev_swing.py [--other-pitcher]
--other-pitcher keeps only PAs whose previous swing was against a different pitcher (the pitcher is less likely to have seen it).

Findings (2026-12-10, plays copy 44 days old, 203 pitchers, 69,163 pairs): not worth a chart. Pooled, pitches sit a touch
farther from the batter's previous swing than chance (within 100 of it x0.982, within 100 of its opposite x1.023), and that
mostly goes away with --other-pitcher. Per pitcher, 9% are significant at p < .05 (5.8% other-pitcher; chance 5%), none of the
first-half hits repeat in the second half, and walk-forward log-loss is no better than with shuffled swings (+0.0001, se 0.0001).
"""
from __future__ import annotations

import argparse
import pathlib
import pickle

import numpy as np
import pandas as pd

PATH = pathlib.Path(__file__).resolve().parent / "probe_output" / "plays_raw.pkl"
MIN_PAIRS, BINS, PERMS, SIGMA, WARMUP = 100, 10, 1000, 75.0, 50
RNG = np.random.default_rng(0)


def load(other_pitcher: bool) -> pd.DataFrame:
    df = pd.DataFrame(pickle.load(open(PATH, "rb"))["plays"])
    for c in ("pitch", "swing"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df[(df["pitch"] > 0) & (df["swing"] > 0) & df["batter_id"].notna() & df["pitcher_name"].notna()]
    df = df[~df["result"].astype(str).str.contains("Steal|^SB|^CS|^MS", case=False, regex=True)]
    df = df.assign(ts=pd.to_datetime(df["timestamp"], errors="coerce", utc=True, format="mixed"))
    df = df.sort_values(["season", "ts", "id"])
    g = df.groupby("batter_name")
    df["prev_swing"], df["prev_vs"] = g["swing"].shift(1), g["pitcher_name"].shift(1)
    df = df.dropna(subset=["prev_swing"])
    if other_pitcher:
        df = df[df["prev_vs"] != df["pitcher_name"]]
    return df


def wrap(x: np.ndarray) -> np.ndarray:
    """Signed circular distance in [-500, 500)."""
    return (x + 500) % 1000 - 500


def shuffled(values: np.ndarray, groups: np.ndarray) -> np.ndarray:
    out = values.copy()
    for g in np.unique(groups):
        idx = np.flatnonzero(groups == g)
        out[idx] = values[RNG.permutation(idx)]
    return out


def hist(d: np.ndarray) -> np.ndarray:
    return np.bincount(((d + 500) // (1000 // BINS)).astype(int), minlength=BINS).astype(float)


def pattern_test(pitch, swing, season) -> float:
    """Permutation p-value of the chi-square of d's histogram against the mean shuffled histogram."""
    null = np.array([hist(wrap(pitch - shuffled(swing, season))) for _ in range(PERMS)])
    exp = null.mean(axis=0) + 1e-9
    stat = lambda h: ((h - exp) ** 2 / exp).sum()
    obs = stat(hist(wrap(pitch - swing)))
    return (1 + sum(stat(h) >= obs for h in null)) / (1 + PERMS)


def kde_at(past: np.ndarray, x: float) -> float:
    """Circular Gaussian KDE of past values (1000-wide wheel) at x, as a probability per number."""
    return float(np.exp(-0.5 * (wrap(past - x) / SIGMA) ** 2).mean() / (SIGMA * np.sqrt(2 * np.pi)))


def walk_forward(pitch, swing, fake, weights) -> dict[float, tuple[np.ndarray, np.ndarray]]:
    """Per weight: (log-loss gain over the pitcher's own past pitches, real swings; same with shuffled swings)."""
    real_d, fake_d = wrap(pitch - swing), wrap(pitch - fake)
    base, real, null = [], [], []
    for i in range(WARMUP, len(pitch)):
        base.append(0.98 * kde_at(pitch[:i], pitch[i]) + 0.00002)
        real.append(0.98 * kde_at(real_d[:i], wrap(pitch[i] - swing[i])) + 0.00002)
        null.append(0.98 * kde_at(fake_d[:i], wrap(pitch[i] - fake[i])) + 0.00002)
    base, real, null = map(np.array, (base, real, null))
    return {w: (np.log((1 - w) * base + w * real) - np.log(base), np.log((1 - w) * base + w * null) - np.log(base))
            for w in weights}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--other-pitcher", action="store_true")
    args = ap.parse_args()
    df = load(args.other_pitcher)

    pvals, halves, near, wf = [], [], {}, {w: ([], []) for w in (0.05, 0.1, 0.2, 0.4)}
    for name, g in df.groupby("pitcher_name"):
        if len(g) < MIN_PAIRS:
            continue
        pitch, swing, season = (g[c].to_numpy(float) for c in ("pitch", "prev_swing", "season"))
        pvals.append((pattern_test(pitch, swing, season), name, len(g)))
        fake = shuffled(swing, season)
        for w, (r, n) in walk_forward(pitch, swing, fake, wf).items():
            wf[w][0].append(r)
            wf[w][1].append(n)
        d = wrap(pitch - swing)
        nulls = [wrap(pitch - shuffled(swing, season)) for _ in range(200)]
        for label, centre, r in (("within 10 of it", 0, 10), ("within 50 of it", 0, 50), ("within 100 of it", 0, 100),
                                 ("within 50 of opposite", -500, 50), ("within 100 of opposite", -500, 100)):
            obs, exp = near.setdefault(label, [0, np.zeros(200)])
            near[label][0] = obs + int((np.abs(wrap(d - centre)) <= r).sum())
            exp += [int((np.abs(wrap(x - centre)) <= r).sum()) for x in nulls]
        if len(g) >= 2 * MIN_PAIRS:
            h = len(g) // 2
            halves.append((pattern_test(pitch[:h], swing[:h], season[:h]), pattern_test(pitch[h:], swing[h:], season[h:])))

    n_pairs = sum(n for _, _, n in pvals)
    sig = [p for p in pvals if p[0] < 0.05]
    print(f"\n{len(pvals)} pitchers with {MIN_PAIRS}+ pairs, {n_pairs} pairs"
          f"{' (previous swing vs another pitcher)' if args.other_pitcher else ''}")
    print(f"1. significant at p<.05: {len(sig)} ({len(sig) / len(pvals):.1%}; chance 5%), at p<.01: "
          f"{sum(p < 0.01 for p, _, _ in pvals)} (chance {len(pvals) * 0.01:.1f})")
    for p, name, n in sorted(pvals)[:8]:
        print(f"     {name:28s} n={n:5d} p={p:.3f}")
    print("2. pooled, pitch relative to the batter's previous swing: observed vs shuffled")
    for label, (obs, exp) in near.items():
        print(f"     {label:24s} {obs:6d} vs {exp.mean():8.1f}  x{obs / exp.mean():.3f}  z={(obs - exp.mean()) / exp.std():+.1f}")
    print("3. walk-forward log-loss gain over the pitcher's own pitch density (nats per pitch, positive = better)")
    for w, (r, n) in wf.items():
        r_all, n_all = np.concatenate(r), np.concatenate(n)
        diff = r_all - n_all
        print(f"     weight {w:.2f}: real swings {r_all.mean():+.5f}   shuffled {n_all.mean():+.5f}   real - shuffled "
              f"{diff.mean():+.5f} (se {diff.std() / np.sqrt(len(diff)):.5f})   pitchers better than shuffled "
              f"{sum(a.mean() > b.mean() for a, b in zip(r, n))}/{len(r)}")
    first = [b for a, b in halves if a < 0.05]
    print(f"4. {len(halves)} pitchers with {2 * MIN_PAIRS}+ pairs: {len(first)} significant in their first half; of those "
          f"{sum(b < 0.05 for b in first)} significant again in the second (all pitchers' second halves: "
          f"{sum(b < 0.05 for _, b in halves)})")


if __name__ == "__main__":
    main()
