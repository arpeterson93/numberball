"""Plotly figure builders for the Discord bot's scouting commands.

Thin wrappers around utils.* chart functions, matching the parameters and
defaults used in the Pitcher/Batter/Catcher tabs of pages/2_Scouting.py, so
the bot renders the same charts as the Streamlit app.

The app's "Context Filters" panel lets a user combine a previous-value
bucket, a previous-result category, a leverage bucket, and first-pitch
toggles, narrowing a Pitches/Deltas/Delta2 (or Throws/Deltas) radial
independently of one another. apply_prior_context() mirrors that filter for
ONE value family at a time (bucket_kind="pitch"/"delta"/"delta2") rather than
all three simultaneously, which keeps each slash command to one value+width
pair instead of three. The combined radial command narrows its pitches/delta
groups by the same shared context, but (unlike the app) doesn't accept a
separate bucket per group.
"""
from __future__ import annotations

import io
import os
import pathlib
import sys
import threading

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from PIL import Image, ImageOps

import game_summary
import glance
import scouting_data
import utils

_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))

# tools/ holds standalone CLI scripts, not an installed package - add it to
# sys.path the same way pages/2_Scouting.py does, so the pitch-likelihood
# model (fit once, offline, by tools/pitch_likelihood_calibrate.py) stays a
# single source of truth instead of being re-implemented here.
_TOOLS_DIR = str(pathlib.Path(_REPO_ROOT) / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from pitch_likelihood_backtest import (
    Config, SIGNAL_BUILDERS, DEFAULT_WEIGHTS, _prepare_step, combine_signals, predict_combined, recent_pitch_densities, default_tables,
)

# Same model settings pages/2_Scouting.py's own live prediction uses - keep
# these in sync with that page's _pitch_likelihood_prediction call sites if
# those ever get re-tuned.
_PL_SIGMA = 75.0
_PL_PITCH_WIDTH = 100
_PL_COOLDOWN_RADIUS = 50.0
_PL_LEVERAGE_WIDTH = 0.5
_PL_MIN_EFFECTIVE_N = 20.0

HOT_ZONE_BUCKET_CHOICES = [50, 100, 125, 200, 250, 500]
HOT_ZONE_DEFAULT_BUCKET = 200

VALUE_BUCKET_CHOICES = [50, 100, 125, 200, 250, 500]
VALUE_DEFAULT_BUCKET = 200
DELTA_BUCKET_CHOICES = [25, 50, 100, 125, 250, 500]
DELTA_DEFAULT_BUCKET = 100

RADIAL_DEFAULT_N = 50

# Streamlit's default dark theme (.streamlit/config.toml: base = "dark", no
# color overrides besides primaryColor) - matched here so charts sent to
# Discord look like the app instead of kaleido's plain white default.
DARK_BG = "#0e1117"
DARK_SECONDARY_BG = "#262730"
DARK_TEXT = "#fafafa"
DARK_GRID = "#3b3d45"


def apply_dark_theme(fig: go.Figure) -> go.Figure:
    """Restyle a figure to Streamlit's dark theme before sending it to
    Discord. Safe to call on any figure - only touches layout-level colors
    (background, default font, axis/grid lines), not trace-level colors a
    chart set on purpose (a heatmap's colorscale, the strategy table's own
    palette, etc.)."""
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=DARK_BG,
        plot_bgcolor=DARK_BG,
        font_color=DARK_TEXT,
        legend=dict(font_color=DARK_TEXT),
    )
    fig.update_xaxes(gridcolor=DARK_GRID, zerolinecolor=DARK_GRID, linecolor=DARK_GRID, color=DARK_TEXT)
    fig.update_yaxes(gridcolor=DARK_GRID, zerolinecolor=DARK_GRID, linecolor=DARK_GRID, color=DARK_TEXT)
    # Polar subplots (radial/zone charts) keep their own bgcolor independent of
    # paper/plot_bgcolor - left alone they render Plotly's white default,
    # which clashes with everything else going dark. Streamlit's own theming
    # handles this for the app, but kaleido's static PNG export (what the bot
    # sends to Discord) never passes through that, so it needs doing here.
    fig.update_polars(bgcolor=DARK_SECONDARY_BG)
    _match_app_slice_backdrop(fig)
    return fig


# The Streamlit app draws the radials' per-slice frequency backdrop as 22%-alpha blue/white/red wedges over a WHITE
# polar disc, which reads as light pastel wedges. Left as translucent fills in the bot they blend with whatever polar
# background happens to be underneath (the dark one above), so they came out dark - and moving that background around
# is what "fixed" it (and re-broke it) each time. Instead: the wedges are flattened to the solid colour they have in
# the app (alpha blended over white once, here), and the disc under them is white, so the bot's look no longer
# depends on the polar background or on the plotly / kaleido version. Only figures that contain these wedges are
# touched (utils._slice_background_trace tags them); every other chart keeps the dark polar background.
APP_DISC = (255, 255, 255)


def _flatten_over(color: str, bg: tuple[int, int, int]) -> str:
    import re
    m = re.match(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+)\s*)?\)", str(color))
    if not m:
        return color
    r, g, b = (int(m.group(i)) for i in (1, 2, 3))
    a = float(m.group(4)) if m.group(4) is not None else 1.0
    return "rgb({},{},{})".format(*(round(a * c + (1 - a) * k) for c, k in zip((r, g, b), bg)))


def _match_app_slice_backdrop(fig: go.Figure) -> None:
    wedges = [t for t in fig.data if t.type == "barpolar" and getattr(t, "meta", None) == "slice_backdrop"]
    if not wedges:
        return
    for t in wedges:
        t.marker.color = [_flatten_over(c, APP_DISC) for c in t.marker.color]
    fig.update_polars(bgcolor="rgb({},{},{})".format(*APP_DISC))
    # Plotly always draws polar grid lines BENEATH the traces. In the app the translucent wedges let the faint rings and
    # spokes show through; opaque wedges hide them. So draw them as thin line traces just above the wedges (below the
    # dots), at the radii/angles the axes would have used - for every polar subplot in the figure.
    sweep = np.linspace(0, 360, 181)
    grid = dict(color="rgba(100,100,100,0.30)", width=1)
    lines = []
    for name in dict.fromkeys(t.subplot or "polar" for t in wedges):
        axes = fig.layout[name]
        rng = axes.radialaxis.range
        r_max = float(rng[1]) if rng else float(max(max(t.r) for t in wedges if (t.subplot or "polar") == name))
        ring_r = [r for r in np.arange(10.0, r_max, 10.0)] or [r_max / 2]
        lines += [go.Scatterpolar(r=[r] * len(sweep), theta=sweep, mode="lines", line=grid, hoverinfo="skip",
                                  showlegend=False, subplot=name) for r in ring_r]
        lines += [go.Scatterpolar(r=[0, r_max], theta=[a, a], mode="lines", line=grid, hoverinfo="skip",
                                  showlegend=False, subplot=name) for a in list(axes.angularaxis.tickvals or [])]
    rest = [t for t in fig.data if all(t is not w for w in wedges)]
    fig.add_traces(lines)
    added = list(fig.data[-len(lines):])
    fig.data = tuple(wedges) + tuple(added) + tuple(rest)      # draw order: wedges, rings/spokes, then the original traces


def _last_value(df: pd.DataFrame, col: str) -> int | None:
    if df.empty or col not in df.columns:
        return None
    s = df.sort_values("id")[col].dropna()
    return int(s.iloc[-1]) if not s.empty else None


def apply_prior_context(
    df: pd.DataFrame, *, bucket_kind: str,
    prev_value: int | None = None, value_width: int | None = None,
    result_cat: str | None = None,
    leverage: str | None = None, leverage_threshold: float = 1.5,
    base_out: str | None = None, base_out_threshold: float = 1.5,
    first_pitch_appearance: bool = False, first_pitch_inning: bool = False,
    pitch_col: str = "pitch", delta_col: str = "pitch_circ_delta",
    delta2_col: str = "pitch_circ_delta2_signed",
    shadow_delta_col: str = "pitch_shadow_delta_signed",
    fp_app_col: str = "is_fp_app", fp_inn_col: str = "is_fp_inn",
    result_category_fn=None,
) -> pd.DataFrame:
    """Narrow df to rows whose prior play matches the given context."""
    active = any([prev_value is not None, result_cat, leverage, base_out,
                  first_pitch_appearance, first_pitch_inning])
    if not active or df.empty:
        return df
    df = df.copy()
    if leverage is not None:
        df["_leverage"] = utils.compute_play_leverage(df)
    if base_out is not None:
        df["_leverage_bo"] = utils.compute_play_base_out_leverage(df)
    bucket_kwargs = {}
    if prev_value is not None:
        domain_hi, domain_lo = (1000, 1) if bucket_kind == "pitch" else (500, -500)
        bucket_kwargs[f"prev_{bucket_kind}_bucket"] = utils._centered_match_interval(
            prev_value, value_width, domain_hi=domain_hi, domain_lo=domain_lo)
    return utils.filter_by_prior_context(
        df, prev_result_cat=result_cat, leverage_bucket=leverage,
        leverage_threshold=leverage_threshold,
        base_out_bucket=base_out, base_out_threshold=base_out_threshold,
        first_pitch_appearance=first_pitch_appearance or None,
        first_pitch_inning=first_pitch_inning or None,
        pitch_col=pitch_col, delta_col=delta_col, delta2_col=delta2_col,
        shadow_delta_col=shadow_delta_col,
        fp_app_col=fp_app_col, fp_inn_col=fp_inn_col,
        result_category_fn=result_category_fn,
        **bucket_kwargs,
    )


# ── pitch likelihood model ───────────────────────────────────────────────────

def _pitch_likelihood_prediction(
    df_hist: pd.DataFrame, live_inning: int | None = None, live_half: str | None = None,
    live_outs: int | None = None, live_obc: str | None = None,
    live_away_score: int | None = None, live_home_score: int | None = None,
) -> dict | None:
    """Combined pitch-likelihood prediction as of the end of df_hist - plain
    (uncached) counterpart to pages/2_Scouting.py's own
    _pitch_likelihood_prediction, since this module has no Streamlit
    st.cache_data to lean on. live_inning/live_half/... (from
    scouting_data.resolve_game_state via _live_ctx_from_game_code below)
    activate the leverage signal the same way that page's live view does;
    left as None, leverage just sits out. Returns None if there's not
    enough history yet (<2 pitches)."""
    cfg = Config(sigma=_PL_SIGMA, min_effective_n=_PL_MIN_EFFECTIVE_N, pitch_width=_PL_PITCH_WIDTH,
                 cooldown_radius=_PL_COOLDOWN_RADIUS, leverage_width=_PL_LEVERAGE_WIDTH,
                 weights=DEFAULT_WEIGHTS)
    builders = list(SIGNAL_BUILDERS.values())
    target_row = None
    if live_inning is not None and live_half is not None:
        target_row = pd.Series({
            "inning": live_inning, "half": live_half, "outs": live_outs or 0,
            "obc": live_obc or "000", "away_score": live_away_score or 0,
            "home_score": live_home_score or 0,
        })
    state, baseline, signals = _prepare_step(df_hist, builders, cfg, target_row=target_row)
    if state is None or not signals:
        return None
    combined = predict_combined(df_hist, baseline, signals, state, cfg, target_row=target_row)
    return {
        "state": state, "baseline": baseline,
        "signals": [{"name": s.name, "n_eff": s.n_eff, "density": s.density} for s in signals],
        "combined": combined,
    }


def pitch_likelihood_breakdown_fig(df: pd.DataFrame, pitch_value: int | None = None,
                                    live_ctx: dict | None = None) -> go.Figure | None:
    """Defaults pitch_value to the model's own top-predicted value (same
    fallback pages/2_Scouting.py's "Inspect pitch value" input uses) when not
    given."""
    pl = _pitch_likelihood_prediction(df, **(live_ctx or {}))
    if pl is None:
        return None
    pv = pitch_value or (int(np.argmax(pl["combined"])) + 1)
    return utils.pitch_likelihood_breakdown_chart(
        pl["baseline"], pl["signals"], DEFAULT_WEIGHTS, _PL_MIN_EFFECTIVE_N, pv, dark_mode=True,
        combined=pl["combined"])


def expected_swing_score_fig(df: pd.DataFrame, result_ranges: list | None = None, metric: str = "obp",
                              live_ctx: dict | None = None, indication: str = "pair") -> go.Figure | None:
    """indication: "pair" (pitch + delta sequence), "all", or one of "baseline" / "combined" / a signal name."""
    pl = _pitch_likelihood_prediction(df, **(live_ctx or {}))
    if pl is None:
        return None
    ranges = result_ranges or utils.RESULT_RANGES
    base_scores = utils.expected_swing_scores(pl["baseline"], ranges, metric)
    comb_scores = utils.expected_swing_scores(pl["combined"], ranges, metric)
    signal_scores = [
        {"name": s["name"], "scores": utils.expected_swing_scores(s["density"], ranges, metric)}
        for s in pl["signals"]
    ]
    have = ["baseline", *(s["name"] for s in signal_scores), "combined"]
    shown = (list(utils._PL_SWING_DEFAULT_SHOWN) if indication == "pair"
             else have if indication == "all" else [indication])
    if not set(shown) & set(have):                       # that signal has no history yet
        return None
    # The confidence lines describe the model's swing, so they only ride along when the model is drawn.
    confidence_text = ""
    if "combined" in shown:
        # Pitcher-relative percentile needs the same last-N replay the backtest uses (one extra walk, a few
        # seconds); the league lookup alone is instant, so a failed/short replay just drops the pitcher clause.
        try:
            history = _recent_pitch_pts(df, 100)
        except Exception:
            history = None
        conf = utils.swing_confidence_summary(
            pl["baseline"], pl["combined"], metric, result_ranges=ranges, history_points=history)
        confidence_text = utils.swing_confidence_text(conf, metric.upper())
    return utils.expected_swing_score_radial_chart(
        base_scores, signal_scores, comb_scores, metric.upper(), dark_mode=True,
        confidence_text=confidence_text, shown=shown)


def _recent_pitch_pts(df_hist: pd.DataFrame, n: int) -> list[dict]:
    cfg = Config(sigma=_PL_SIGMA, min_effective_n=_PL_MIN_EFFECTIVE_N, pitch_width=_PL_PITCH_WIDTH,
                 cooldown_radius=_PL_COOLDOWN_RADIUS, leverage_width=_PL_LEVERAGE_WIDTH,
                 weights=DEFAULT_WEIGHTS)
    return recent_pitch_densities(df_hist, cfg, n)


def _model_swing_overlay(df_hist: pd.DataFrame, n: int, result_ranges: list, metric: str) -> dict[int, int] | None:
    """{pitch id: combined-model best swing} for last_n_combined_chart's own
    model_swing_overlay - same "Model (FFT-optimal)" definition the
    Suggested-Swing Backtest's combined row uses on the Streamlit page
    (utils.suggest_swing_from_density on each historical point's own combined
    density), without building the rest of that backtest's grid/table/rolling
    chart here."""
    pts = _recent_pitch_pts(df_hist, n)
    if not pts:
        return None
    by_id = {}
    for pt in pts:
        swing, _ = utils.suggest_swing_from_density(pt["combined"], result_ranges, metric)
        by_id[int(pt["id"])] = swing
    return by_id or None


# ── suggested-swing backtest ─────────────────────────────────────────────────

def _suggested_swing_backtest_rows(df_hist: pd.DataFrame, n: int, result_ranges: list,
                                    metric: str) -> list[dict] | None:
    """Per-indication (Baseline, each of the 7 raw signals, Model (peak),
    Model (FFT-optimal)) per-pitch result list for the last n pitches - same
    computation pages/2_Scouting.py's own Suggested-Swing Backtest fragment
    does, minus that page's own table/chart assembly. "results" entries are
    already resolved via utils._diff_to_result, same shape
    suggested_swing_backtest_chart/suggested_swing_rolling_chart expect."""
    pts = _recent_pitch_pts(df_hist, n)
    if not pts:
        return None
    keys = ["baseline"] + list(utils._PL_SIGNAL_ORDER) + ["model_peak", "combined"]
    labels = {"baseline": "Baseline", "model_peak": "Model (peak)",
              "combined": "Model (FFT-optimal)", **utils._PL_SIGNAL_SHORT_LABELS}
    results_by_key: dict[str, list[str | None]] = {k: [] for k in keys}
    for pt in pts:
        sig_density_by_name = {s["name"]: s["density"] for s in pt["signals"]}
        for key in keys:
            if key == "model_peak":
                swing = int(np.argmax(pt["combined"])) + 1
            else:
                density = (pt["baseline"] if key == "baseline"
                           else pt["combined"] if key == "combined"
                           else sig_density_by_name.get(key))
                if density is None:
                    results_by_key[key].append(None)
                    continue
                swing, _ = utils.suggest_swing_from_density(density, result_ranges, metric)
            diff = utils.circular_diff(pt["actual"], swing)
            results_by_key[key].append(utils._diff_to_result(diff, result_ranges))
    return [{"key": k, "label": labels[k], "results": results_by_key[k]} for k in keys]


def _upcoming_swing_by_key(pl: dict | None, result_ranges: list, metric: str) -> dict[str, int]:
    """{indication key: suggested swing for the UPCOMING pitch} - same
    definitions the backtest rows use (suggest_swing_from_density per
    baseline/signal/combined density, plain argmax for "model_peak"), taken
    from the current live prediction rather than a past point. Empty when
    there's no prediction yet; a signal that had too little context just has
    no key."""
    if not pl:
        return {}
    out: dict[str, int] = {}
    densities = {"baseline": pl["baseline"], "combined": pl["combined"],
                 **{s["name"]: s["density"] for s in pl["signals"]}}
    for key, density in densities.items():
        out[key], _ = utils.suggest_swing_from_density(density, result_ranges, metric)
    out["model_peak"] = int(np.argmax(pl["combined"])) + 1
    return out


def _suggested_swing_avg_table(rows: list[dict], result_ranges: list, metric: str,
                                metric_label: str,
                                upcoming_swing: dict[str, int] | None = None) -> tuple[list[dict], list[str]]:
    upcoming_swing = upcoming_swing or {}
    seen = {res for r in rows for res in r["results"] if res is not None}
    result_cols = [res for res, _lo, _hi in result_ranges if res in seen]
    table_rows = []
    for r in rows:
        avail = [res for res in r["results"] if res is not None]
        row = {
            "Indication": r["label"], "Swing": upcoming_swing.get(r["key"]), "N": len(avail),
            metric_label: (sum(utils.result_metric_value(res, metric) for res in avail)
                           / len(avail)) if avail else None,
        }
        counts = pd.Series(avail).value_counts() if avail else pd.Series(dtype=int)
        for col in result_cols:
            row[col] = int(counts.get(col, 0))
        table_rows.append(row)
    return table_rows, result_cols


def suggested_swing_backtest_table_fig(table_rows: list[dict], metric_label: str,
                                        result_cols: list[str]) -> go.Figure:
    """Suggested-Swing Backtest's avg table (Indication/Swing/N/OBP-or-SLG/
    per-result counts - Swing is each indication's suggested swing for the
    UPCOMING pitch) as a styled image - go.Table, same convention
    strategy_table_fig uses for the Manager strategy table."""
    header_vals = ["Indication", "Swing", "N", metric_label] + result_cols
    cell_vals = [
        [r["Indication"] for r in table_rows],
        [r["Swing"] if r.get("Swing") is not None else "-" for r in table_rows],
        [r["N"] for r in table_rows],
        [f"{r[metric_label]:.3f}" if r[metric_label] is not None else "-" for r in table_rows],
    ] + [[r[col] for r in table_rows] for col in result_cols]
    col_widths = [150, 55, 45, 60] + [42] * len(result_cols)
    align = ["left", "center", "center", "center"] + ["center"] * len(result_cols)
    n = len(table_rows)
    row_colors = [DARK_SECONDARY_BG if i % 2 == 0 else DARK_BG for i in range(n)]

    fig = go.Figure(data=[go.Table(
        columnwidth=col_widths,
        header=dict(values=header_vals, fill_color="#085d05", font=dict(color=DARK_TEXT, size=13),
                    align=align, height=30, line_color="#085d05"),
        cells=dict(values=cell_vals, fill_color=[row_colors] * len(cell_vals), align=align,
                   font=dict(size=12, color=DARK_TEXT), height=28, line_color=DARK_GRID),
    )])
    fig.update_layout(
        title=dict(text="Suggested-Swing Backtest - averages", x=0.5, xanchor="center",
                    font=dict(color=DARK_TEXT)),
        margin=dict(l=10, r=10, t=40, b=10), paper_bgcolor=DARK_BG,
        width=sum(col_widths) + 40, height=max(220, 32 * n + 70),
    )
    return fig


def suggested_swing_backtest_figs(df: pd.DataFrame, n: int = 100, result_ranges: list | None = None,
                                   metric: str = "obp", window: int = 30,
                                   live_ctx: dict | None = None) -> dict[str, go.Figure]:
    """{filename: fig} for /pitcher-likelihood backtest - the grid, the avg
    table, and the rolling-performance chart, built off one shared pass over
    the last n pitches (recent_pitch_densities is the expensive part, same as
    the Streamlit page's own fragment) rather than three independent ones."""
    ranges = result_ranges or utils.RESULT_RANGES
    rows = _suggested_swing_backtest_rows(df, n, ranges, metric)
    if rows is None:
        return {}
    metric_label = metric.upper()
    upcoming = _upcoming_swing_by_key(
        _pitch_likelihood_prediction(df, **(live_ctx or {})), ranges, metric)
    table_rows, result_cols = _suggested_swing_avg_table(rows, ranges, metric, metric_label, upcoming)
    window = max(3, min(window, len(rows[0]["results"])))
    rolling_rows = [
        {"key": r["key"], "label": r["label"],
         "values": [utils.result_metric_value(res, metric) if res is not None else float("nan")
                    for res in r["results"]]}
        for r in rows
    ]
    # Neither chart sets an explicit layout width (Streamlit's own
    # st.plotly_chart(width="stretch") handles that responsively there) - a
    # heatmap grid with up to 100 columns reads far too cramped at kaleido's
    # fixed default canvas, so give both figures here a width that scales
    # with the actual number of backtested pitches instead.
    n_cols = len(rows[0]["results"])
    chart_width = min(2000, max(700, 12 * n_cols + 200))
    grid_fig = utils.suggested_swing_backtest_chart(rows, dark_mode=True)
    grid_fig.update_layout(width=chart_width)
    rolling_fig = utils.suggested_swing_rolling_chart(rolling_rows, window, metric_label, dark_mode=True)
    rolling_fig.update_layout(width=chart_width)
    return {
        "swing_backtest_grid.png": grid_fig,
        "swing_backtest_table.png": suggested_swing_backtest_table_fig(table_rows, metric_label, result_cols),
        "swing_backtest_rolling.png": rolling_fig,
    }


# ── pitcher ──────────────────────────────────────────────────────────────────

def hot_zone_fig(df: pd.DataFrame, init_bucket: int = HOT_ZONE_DEFAULT_BUCKET,
                  follow_bucket: int = HOT_ZONE_DEFAULT_BUCKET) -> go.Figure:
    return utils.hot_zone_matrix(
        df, value_col="pitch", group_cols=["game_id", "pitcher_name"],
        init_bucket_size=init_bucket, follow_bucket_size=follow_bucket,
    )


def pitch_barcode_fig(df: pd.DataFrame, bands: int = 5, sort: str = "chrono", first: int | None = None,
                      second: int | None = None, highlight: bool = True, min_pitches: int = 1):
    fig, note = utils.pitch_barcode_chart(df, bands=bands, sort=sort, first=first, second=second,
                                          highlight=highlight, row_h=12, min_pitches=min_pitches)
    if fig is None:
        return None
    fig.update_layout(width=1100)
    return fig, note


def delta_barcode_fig(df: pd.DataFrame, sort: str = "chrono", first: int | None = None, second: int | None = None,
                      highlight: bool = True, min_pitches: int = 1):
    fig, note = utils.pitch_barcode_chart(df, kind="delta", sort=sort, first=first, second=second,
                                          highlight=highlight, row_h=12, min_pitches=min_pitches)
    if fig is None:
        return None
    fig.update_layout(width=1100)
    return fig, note


def zone_polar_fig(df: pd.DataFrame) -> go.Figure:
    zone_counts = df["pitch_zone"].value_counts().to_dict()
    return utils.zone_polar(zone_counts, title="Pitch Zone Frequency")


def shadow_delta_fig(df: pd.DataFrame) -> go.Figure:
    return utils.shadow_delta_vs_prior_diff_heatmap(df, title="Shadow |Δ| vs Prior Diff")


def shadow_delta_result_fig(df: pd.DataFrame) -> go.Figure:
    return utils.shadow_delta_vs_prior_result_heatmap(df, title="Shadow |Δ| vs Prior Result")


def last_n_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, swing_offset: bool = False,
               est_delta_overlay: bool = False, show_swings: bool = False,
               model_swings: bool = False, metric: str = "obp",
               result_ranges: list | None = None) -> go.Figure:
    overlay = None
    if model_swings:
        overlay = _model_swing_overlay(df, n, result_ranges or utils.RESULT_RANGES, metric)
    return utils.last_n_combined_chart(df, n=n, delta_col="pitch", title=f"Last {n} Pitches",
                                        swing_offset=swing_offset, segment_games=True, pannable=False,
                                        est_delta_overlay=est_delta_overlay,
                                        show_value=True, show_opp=show_swings,
                                        model_swing_overlay=overlay)


def delta_heatmap_fig(df: pd.DataFrame, bucket: int = DELTA_DEFAULT_BUCKET) -> go.Figure:
    return utils.next_delta_vs_prior_delta_heatmap(df, title="Next Pitch Δ vs Prior Pitch Δ",
                                                    value_col="pitch", bucket_size=bucket)


def delta2_heatmap_fig(df: pd.DataFrame, bucket: int = DELTA_DEFAULT_BUCKET) -> go.Figure:
    return utils.next_delta2_vs_prior_delta2_heatmap(df, title="Next Pitch Δ² vs Prior Pitch Δ²",
                                                      value_col="pitch", bucket_size=bucket)


def diff_delta_heatmap_fig(df: pd.DataFrame) -> go.Figure:
    return utils.diff_vs_next_pitch_delta_heatmap(df, title="Next Pitch Δ vs Prior Diff", value_col="pitch")


def result_delta_heatmap_fig(df: pd.DataFrame) -> go.Figure:
    return utils.next_pitch_delta_vs_prior_result_heatmap(df, title="Next Pitch Δ vs Prior Result",
                                                           value_col="pitch")


def result_sequence_fig(df: pd.DataFrame, older_cat: str, newer_cat: str) -> go.Figure | None:
    return utils.result_seq_delta_dist(df, "pitch", older_cat, newer_cat)


def obr_gauge_fig(df: pd.DataFrame, obr_lo: int, obr_hi: int, swing_val: int,
                   bucket: int = 10, padding: int = 100) -> go.Figure:
    vals = df[df["pitch"].notna()]["pitch"].astype(int).tolist()
    return utils.obr_gauge_donut(vals, obr_lo, obr_hi, swing_val, padding=padding, bucket_width=bucket)


def first_pitch_figs(df: pd.DataFrame) -> dict[str, go.Figure]:
    fpa = df[df["is_fp_app"] == True]
    fpi = df[df["is_fp_inn"] == True]
    return {
        "first_pitch_appearance.png": utils.zone_polar(
            fpa["pitch_zone"].value_counts().to_dict() if not fpa.empty else {}, title="First Pitch of Appearance"),
        "first_pitch_inning.png": utils.zone_polar(
            fpi["pitch_zone"].value_counts().to_dict() if not fpi.empty else {}, title="First Pitch of Inning"),
    }


def zone_by_outs_figs(df: pd.DataFrame, zone_col: str = "pitch_zone") -> dict[str, go.Figure]:
    figs = {}
    for oc in (0, 1, 2):
        dfo = df[df["outs"] == oc]
        counts = dfo[zone_col].value_counts().to_dict() if not dfo.empty else {}
        figs[f"{oc}_outs.png"] = utils.zone_polar(counts, title=f"{oc} Outs", compact=True)
    return figs


_BASE_STATE_GROUPS = [("Empty", ["000"]),
                       ("Runners On", ["001", "010", "100", "011", "101", "110", "111"])]


def zone_by_base_figs(df: pd.DataFrame, zone_col: str = "pitch_zone") -> dict[str, go.Figure]:
    figs = {}
    for label, obc_vals in _BASE_STATE_GROUPS:
        dfo = df[df["obc"].isin(obc_vals)]
        counts = dfo[zone_col].value_counts().to_dict() if not dfo.empty else {}
        figs[f"{label.lower().replace(' ', '_')}.png"] = utils.zone_polar(counts, title=label)
    return figs


def delta_distributions_figs(df: pd.DataFrame, signed: bool = True) -> dict[str, go.Figure]:
    figs = {}
    inn = utils.between_inning_deltas(df, value_col="pitch")
    if not inn.empty:
        figs["between_inning.png"] = utils.delta_histogram(inn, title="Between-Inning", signed=signed)
    game = utils.between_game_deltas(df, value_col="pitch")
    if not game.empty:
        figs["between_game.png"] = utils.delta_histogram(game, title="Between-Game", signed=signed)
    ab = df["pitch_circ_delta"].dropna() if "pitch_circ_delta" in df.columns else pd.Series(dtype=float)
    if not ab.empty:
        figs["previous_ab.png"] = utils.delta_histogram(ab, title="Previous AB", signed=signed)
    shadow = (df["pitch_shadow_delta_signed"].dropna() if "pitch_shadow_delta_signed" in df.columns
              else pd.Series(dtype=float))
    if not shadow.empty:
        figs["shadow.png"] = utils.delta_histogram(shadow, title="Shadow Δ (Prior Swing)", signed=signed)
    return figs


def strategy_table_fig(result: dict) -> go.Figure:
    """Render the Manager strategy table (manager_calc.build_strategy_table's
    output) as a styled image, matching every other chart this bot sends -
    nicer and more reliable across Discord themes than a monospace text table.
    """
    rows = result["rows"]
    n = len(rows)

    exp_wp_vals = [r["exp_wp"] for r in rows]
    decisions = [r["decision"] for r in rows]
    exp_wp = [f"{v * 100:.1f}%" if v is not None else "-" for v in exp_wp_vals]
    exp_runs = [f"{r['exp_runs']:.2f}" for r in rows]
    p1r = [f"{r['p1r'] * 100:.1f}%" for r in rows]
    p2r = [f"{r['p2r'] * 100:.1f}%" for r in rows]
    p3pr = [f"{r['p3pr'] * 100:.1f}%" for r in rows]

    # Highlight the best option: highest Exp WP when the WP table is loaded, else highest Exp Runs.
    if any(v is not None for v in exp_wp_vals):
        best_idx = max(range(n), key=lambda i: exp_wp_vals[i] if exp_wp_vals[i] is not None else -1.0)
    else:
        best_idx = max(range(n), key=lambda i: rows[i]["exp_runs"])

    sandbox_diffs = result.get("sandbox_diffs") or []

    row_colors = [("#1f3d2a" if i == best_idx else (DARK_SECONDARY_BG if i % 2 == 0 else DARK_BG))
                  for i in range(n)]
    decision_text = []
    for i, d in enumerate(decisions):
        label = f"{d} *" if d == "Sandbox" and sandbox_diffs else d
        decision_text.append(f"<b>{label} ★</b>" if i == best_idx else label)

    header_vals = ["Decision", "Exp WP", "Exp Runs", "P(1R)", "P(2R)", "P(3+R)"]
    cell_vals = [decision_text, exp_wp, exp_runs, p1r, p2r, p3pr]
    col_widths = [150, 70, 80, 60, 60, 65]
    align = ["left"] + ["center"] * 5

    fig = go.Figure(data=[go.Table(
        columnwidth=col_widths,
        header=dict(values=header_vals, fill_color="#085d05", font=dict(color=DARK_TEXT, size=13), align=align,
                    height=32, line_color="#085d05"),
        cells=dict(values=cell_vals, fill_color=[row_colors] * len(cell_vals), align=align,
                   font=dict(size=13, color=DARK_TEXT), height=30, line_color=DARK_GRID),
    )])

    pitcher = result.get("pitcher") or "?"
    batter = result.get("batter") or "?"
    subtitle = [f"Outs: {result['outs']}", f"OBC: {utils.obc_display(result['obc'])}"]
    if result.get("current_wp") is not None:
        subtitle.append(f"WP: {result['current_wp'] * 100:.1f}%")
    if result.get("leverage") is not None:
        subtitle.append(f"Leverage: {result['leverage']:.2f}")
    subtitle.append(f"Baseline ER: {result['baseline_er']:.2f}")

    footnote_height = 0
    if sandbox_diffs:
        footnote_height = 26
        fig.add_annotation(
            text=f"* Sandbox differs from Normal Swing: {', '.join(sandbox_diffs)}",
            xref="paper", yref="paper", x=0.01, y=0, xanchor="left", yanchor="top",
            showarrow=False, font=dict(size=11, color="#9aa0a6"),
        )

    fig.update_layout(
        title=dict(text=f"{pitcher} vs {batter}<br>"
                        f"<span style='font-size:12px;color:#9aa0a6'>{'  ·  '.join(subtitle)}</span>",
                   x=0.03, xanchor="left"),
        margin=dict(l=10, r=10, t=64, b=10 + footnote_height),
        width=sum(col_widths) + 40,
        height=100 + 30 * (n + 1) + footnote_height,
    )
    return fig


def _wrap_pitch(v: int) -> int:
    """Fold any integer onto the 1-1000 pitch wheel."""
    return ((int(v) - 1) % 1000) + 1


def centered_range_windows(swing: int, lo: int, hi: int) -> list[tuple[int, int]]:
    """Pitch windows (start, end; start > end means it wraps past 1000) that land in a result whose diff band is
    lo..hi from a swing at `swing`: one window on each side of the swing, or a single one straddling it when the
    band starts at 0."""
    if lo <= 0:
        return [(_wrap_pitch(swing - hi), _wrap_pitch(swing + hi))]
    return [(_wrap_pitch(swing - hi), _wrap_pitch(swing - lo)), (_wrap_pitch(swing + lo), _wrap_pitch(swing + hi))]


def _window_text(w: tuple[int, int]) -> str:
    return str(w[0]) if w[0] == w[1] else f"{w[0]}-{w[1]}"


def _result_text_color(hex_bg: str) -> str:
    h = hex_bg.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return "#111111" if (0.299 * r + 0.587 * g + 0.114 * b) > 150 else "#fafafa"


def ranges_table_fig(ranges: list, title: str, subtitle: str = "", swing: int | None = None) -> go.Figure:
    """Result ranges as a styled table image. ranges: [(result, lo, hi)] diff bands (circular distance between
    pitch and swing). Without a swing: result, diff band, size, chance on a random pitch. With a swing: the same
    bands as the pitch values on each side of it, so the cutoffs read as actual numbers."""
    rows = [(str(r), int(lo), int(hi)) for r, lo, hi in ranges]
    n = len(rows)
    colors = [utils._RESULT_ZONE_COLORS.get(r, "#555555") for r, _lo, _hi in rows]
    text_colors = [_result_text_color(c) for c in colors]
    names = [r for r, _lo, _hi in rows]
    diffs = [f"{lo}" if lo == hi else f"{lo}-{hi}" for _r, lo, hi in rows]
    # Each diff d in 1..499 is two pitches (one per side); 0 and 500 are one each.
    chance = [(2 * (hi - lo + 1) - (1 if lo == 0 else 0) - (1 if hi >= 500 else 0)) / 10.0 for _r, lo, hi in rows]
    chance_txt = [f"{c:.1f}%" for c in chance]
    stripe = [DARK_SECONDARY_BG if i % 2 == 0 else DARK_BG for i in range(n)]

    if swing is None:
        header_vals = ["Result", "Diff from swing", "Pitches", "Chance"]
        cell_vals = [names, diffs, [str(2 * (hi - lo + 1) - (1 if lo == 0 else 0) - (1 if hi >= 500 else 0))
                                   for _r, lo, hi in rows], chance_txt]
        col_widths = [90, 130, 80, 80]
    else:
        below, above = [], []
        for _r, lo, hi in rows:
            wins = centered_range_windows(swing, lo, hi)
            if len(wins) == 1:
                below.append(str(wins[0][0]))
                above.append(str(wins[0][1]))
            else:
                below.append(_window_text(wins[0]))
                above.append(_window_text(wins[1]))
        header_vals = ["Result", "Diff", "Range Low", "Range High", "Chance"]
        cell_vals = [names, diffs, below, above, chance_txt]
        col_widths = [80, 90, 210, 160, 70]
    align = ["left"] + ["center"] * (len(cell_vals) - 1)
    fill = [colors] + [stripe] * (len(cell_vals) - 1)
    font_colors = [text_colors] + [DARK_TEXT] * (len(cell_vals) - 1)

    fig = go.Figure(data=[go.Table(
        columnwidth=col_widths,
        header=dict(values=header_vals, fill_color="#085d05", font=dict(color=DARK_TEXT, size=13), align=align,
                    height=32, line_color="#085d05"),
        cells=dict(values=cell_vals, fill_color=fill, align=align, font=dict(size=13, color=font_colors),
                   height=28, line_color=DARK_GRID),
    )])
    sub = subtitle
    full_title = title + (f"<br><span style='font-size:12px;color:#9aa0a6'>{sub}</span>" if sub else "")
    fig.update_layout(
        title=dict(text=full_title, x=0.03, xanchor="left"),
        margin=dict(l=10, r=10, t=70, b=10),
        width=sum(col_widths) + 40,
        height=70 + 34 + 30 * n + 10 + 14,
    )
    return fig


def substitution_table_fig(result: dict) -> go.Figure:
    """Render substitutions.analyze_substitutions' output as one styled image: the current matchup's best strategy, then
    the best hitting / pitching / catching subs (green = beats the current matchup for the sub's own team)."""
    import substitutions
    base = result["baseline"]
    teams = result["teams"]
    sections = [(f"Hitting - {teams['batting']} batting", "hitting"),
                (f"Pitching - {teams['fielding']}", "pitching"),
                (f"Catching - {teams['fielding']}", "catching")]
    cols = ["Sub", "Best strategy", "Exp WP", "WP vs now (pp)", "Exp Runs", "Runs vs now"]
    cells: list[list[str]] = [[] for _ in cols]
    colors: list[str] = []

    def add(vals, color):
        for c, v in zip(cells, vals):
            c.append(v)
        colors.append(color)

    for title, key in sections:
        rows = substitutions.sub_rows(result, key)
        if key == "catching" and not base["runners"]:
            add([f"<b>{title}</b> - no runners on (EYE only matters for steals / H&R)", "", "", "", "", ""],
                DARK_SECONDARY_BG)
            continue
        add([f"<b>{title}</b>", "", "", "", "", ""], DARK_SECONDARY_BG)
        if not rows:
            add(["(no eligible bench options)", "", "", "", "", ""], DARK_BG)
        for r in rows:
            add([r["Sub"], r["Best strategy"], r["Exp WP"], r["WP vs now (pp)"], r["Exp Runs"], r["Runs vs now"]],
                "#1f3d2a" if r["helps"] else DARK_BG)
        if rows and not any(r["helps"] for r in rows):
            add(["(none beats the current matchup - closest shown)", "", "", "", "", ""], DARK_BG)

    col_widths = [330, 110, 70, 100, 80, 90]
    verified = result.get("verified") or {}
    foot = []
    if verified.get("detail"):
        foot.append(verified["detail"])
    if not result.get("uses_wp"):
        foot.append("No win-probability table loaded - ranked by expected runs")
    foot.append("One sub at a time, single plate-appearance view (later at-bats and defense not valued); "
                "replaced players can't return. + = helps the sub's own team.")
    fig = go.Figure(data=[go.Table(
        columnwidth=col_widths,
        header=dict(values=cols, fill_color="#085d05", font=dict(color=DARK_TEXT, size=13),
                    align=["left"] + ["center"] * 5, height=32, line_color="#085d05"),
        cells=dict(values=cells, fill_color=[colors] * len(cols), align=["left"] + ["center"] * 5,
                   font=dict(size=12, color=DARK_TEXT), height=28, line_color=DARK_GRID),
    )])
    runners = ", ".join(f"{b}: {n}" for b, n in base["runners"].items()) or "bases empty"
    wp = f"{base['exp_wp'] * 100:.1f}%" if base["exp_wp"] is not None else "-"
    fig.add_annotation(text="<br>".join(foot), xref="paper", yref="paper", x=0.01, y=0, xanchor="left", yanchor="top",
                       showarrow=False, font=dict(size=11, color="#9aa0a6"))
    fig.update_layout(
        title=dict(text=f"Substitutions: {base['pitcher']} vs {base['batter']} (C {base['catcher']}, EYE {base['catcher_eye']})<br>"
                        f"<span style='font-size:12px;color:#9aa0a6'>Now: {base['best']} - Exp WP {wp}, "
                        f"Exp Runs {base['exp_runs']:.2f}  ·  {runners}</span>", x=0.03, xanchor="left"),
        margin=dict(l=10, r=10, t=70, b=10 + 16 * len(foot)),
        width=sum(col_widths) + 40, height=110 + 28 * (len(colors) + 1) + 16 * len(foot),
    )
    return fig


def cooldown_figs(df: pd.DataFrame, bucket: int = HOT_ZONE_DEFAULT_BUCKET,
                   by_category: bool = False) -> dict[str, go.Figure]:
    radius = bucket / 2
    events = utils.cooldown_events(df, value_col="pitch", radius=radius)
    if events.empty:
        return {}
    figs = {
        "cooldown_overlay.png": utils.cooldown_cdf_overlay_chart(events),
        "cooldown_radial.png": utils.cooldown_radial_chart(
            events, radius=radius,
            league_hazard=(default_tables()["cooldown_hazard"] if radius == 50 else None)),
    }
    if by_category:
        for cat in utils.SEQ_RESULT_CATEGORIES:
            cat_events = events[events["category"] == cat]
            resolved = cat_events.loc[cat_events["resolved"], "pitches"]
            live = cat_events.loc[~cat_events["resolved"]]
            if not resolved.empty or not live.empty:
                figs[f"cooldown_{cat}.png"] = utils.cooldown_cdf_chart(resolved, title=cat, live=live)
    return figs


SHEET_CELL_W, SHEET_CELL_H, SHEET_HEAD = 400, 400, 58       # cell = title line + spoke labels + a 348px wheel


def tile_sheet(figs: dict, title: str, grid: list[list], pitcher: str, state: str, key: str) -> go.Figure:
    """Tiles the compact radial panels (glance._compact styling; one ("trace", ...) x/y panel allowed) into ONE figure with
    many polar subplots, so a whole sheet costs one image export. Header = pitcher + title + state, then the color key."""
    cell_w, cell_h, head = SHEET_CELL_W, SHEET_CELL_H, SHEET_HEAD
    width, height = cell_w * max(len(r) for r in grid), head + cell_h * len(grid)
    fig, notes, n_polar = go.Figure(), [], 0
    shapes: list[dict] = []
    def note(text, x_px, y_px, size, anchor="left"):
        notes.append(dict(text=text, x=x_px / width, y=1 - y_px / height, xref="paper", yref="paper",
                          xanchor=anchor, yanchor="top", showarrow=False, font=dict(size=size)))
    note(f"<b>{pitcher}</b> - {title}      {state}", 10, 6, 15)
    note(key, 10, 32, 13)
    for r, row in enumerate(grid):
        for c, panel_key in enumerate(row):
            if panel_key is None:
                continue
            panel = figs[panel_key]
            left, top = c * cell_w, head + r * cell_h
            note(panel.layout.title.text, left + cell_w / 2, top + 4, 14, "center")
            if not panel.data:
                note("No matching pitches", left + cell_w / 2, top + cell_h / 2, 14, "center")
                continue
            if panel_key[0] == "trace":          # the one x/y panel on the sheet
                for tr in panel.data:
                    fig.add_trace(go.Scatter(tr.to_plotly_json()))
                x_dom = [(left + 44) / width, (left + cell_w - 12) / width]
                y_dom = [1 - (top + cell_h - 30) / height, 1 - (top + 36) / height]
                fig.update_layout(xaxis=dict(domain=x_dom, anchor="y", showgrid=False, zeroline=False, dtick=5),
                                  yaxis=dict(domain=y_dom, anchor="x", range=[0, 1000], dtick=250))
                for sh in panel.layout.shapes:
                    d = sh.to_plotly_json()
                    if d.get("yref") == "y domain":      # game divider: spans the panel
                        d.update(yref="paper", y0=y_dom[0], y1=y_dom[1], xref="x")
                    else:                                # threshold line
                        d.update(xref="paper", x0=x_dom[0], x1=x_dom[1], yref="y")
                    shapes.append(d)
                continue
            n_polar += 1
            name = "polar" if n_polar == 1 else f"polar{n_polar}"
            for tr in panel.data:
                fig.add_trace(go.Scatterpolar(tr.to_plotly_json()) if tr.type == "scatterpolar"
                              else go.Barpolar(tr.to_plotly_json()))
                fig.data[-1].subplot = name
            polar = panel.layout.polar.to_plotly_json()
            polar["domain"] = dict(x=[(left + 26) / width, (left + cell_w - 26) / width],
                                   y=[1 - (top + cell_h - 16) / height, 1 - (top + 36) / height])
            fig.update_layout({name: polar})
    fig.update_layout(width=width, height=height, margin=dict(l=0, r=0, t=0, b=0), showlegend=False,
                      annotations=notes, shapes=shapes)
    return fig


def glance_images(df: pd.DataFrame, implied: bool = False, leverage: float | None = None, level: str | None = None,
                  value_width: int | None = None, delta_width: int | None = None,
                  layout: str = "phone", live: dict | None = None) -> dict[str, go.Figure]:
    """/pitcher glance: {filename: figure} of glance.panels tiled into sheets. layout "phone" = a pitches image (2x2) and
    a deltas image (2x3 with shadow) and a zoom image (the last few pitches / deltas joined in order), each readable at phone
    width; "sheet" = everything on one landscape image (5x2 plus the zoom pair).
    Each sheet is ONE figure with many polar subplots, so it costs one image export rather than one per radial.
    live: {"game_id", "inning", "half", "pitcher"} of the live game - when the coming pitch is this pitcher's first of the
    appearance (or of a new half-inning), his history on that kind of pitch fills the two empty spots of the last row."""
    first = None
    names = df["pitcher_name"].dropna() if "pitcher_name" in df.columns else []
    if live and (not live.get("pitcher") or not len(names) or str(names.iloc[-1]) == str(live["pitcher"])):
        first = glance.upcoming_first(df, live.get("game_id"), live.get("inning"), live.get("half"))
    ctx, figs = glance.panels(df, n=RADIAL_DEFAULT_N, implied=implied, leverage=leverage, level=level,
                              value_width=value_width or glance.VALUE_WIDTH,
                              delta_width=delta_width or DELTA_DEFAULT_BUCKET, first=first)
    pitcher = str(df["pitcher_name"].dropna().iloc[-1]) if "pitcher_name" in df.columns else "Pitcher"
    delta = "-" if ctx["last_delta"] is None else f"{ctx['last_delta']:+d}"
    state = f"Last pitch <b>{ctx['last_pitch']}</b>   Last delta <b>{delta}</b>   Last result <b>{ctx['last_result'] or '-'}</b>"
    key = "   ".join(f"<span style='color:{c}'>●</span> {label}" for label, c in glance.color_key())
    key = f"Dot = previous result:  {key}   (after-result chart: own result)"
    if level is None:
        key += "   |   No live game" if leverage is None else f"   |   Game leverage <b>{leverage:.2f}</b>"
    def sheet(title: str, grid: list[list]) -> go.Figure:
        return tile_sheet(figs, title, grid, pitcher, state, key)

    if layout == "sheet":
        grid = [[("pitch", k) for k in glance.ROW_KEYS] + [("shadow", "all")],
                [("delta", k) for k in glance.ROW_KEYS] + [("pswing", "all")],
                [("zoom", "pitch"), ("zoom", "delta"), ("trace", "all")] + [k for k in (("fp", "pitch"), ("fp", "delta")) if k in figs]]
        return {"glance.png": sheet("at a glance", grid)}
    return {
        "glance_pitches.png": sheet("pitches", [[("pitch", "all"), ("pitch", "similar")],
                                                [("pitch", "result"), ("pitch", "leverage")]]),
        "glance_deltas.png": sheet("deltas", [[("delta", "all"), ("delta", "similar")],
                                              [("delta", "result"), ("delta", "leverage")],
                                              [("shadow", "all"), ("pswing", "all")]]),
        "glance_zoom.png": sheet("last %d, in order" % glance.ZOOM_N, [[("zoom", "pitch"), ("zoom", "delta")], [("trace", "all")]]
                                                  + ([[("fp", "pitch"), ("fp", "delta")]] if ("fp", "pitch") in figs else [])),
    }


def game_summary_images(df: pd.DataFrame, game_code: int | None = None) -> dict[str, go.Figure | None]:
    """/pitcher game: one sheet of four radials for a single game of this pitcher - the pitches, our swings, the pitch deltas
    and our estimated deltas - dots colored by inning. game_code picks the game; default is the pitcher's most recent."""
    if game_code is not None:
        games = [g for g in game_summary.games(df[df["game_code"].astype(str) == str(game_code)])]
    else:
        games = game_summary.games(df)
    if not games:
        return {"game.png": None}
    game = games[0]
    ctx, panels = game_summary.panels(df, game["game_id"])
    figs = {("game", k): f for k, f in panels.items()}
    pitcher = str(df["pitcher_name"].dropna().iloc[-1]) if "pitcher_name" in df.columns else "Pitcher"
    key = "Dot = inning:  " + "   ".join(f"<span style='color:{c}'>●</span> {label}"
                                         for label, c in game_summary.inning_key(ctx["innings"]))
    return {"game.png": tile_sheet(figs, "game summary", [[("game", k) for k in ("pitch", "swing", "delta", "est")],
                                                          [("game", "pair"), ("game", "pair_delta")]],
                                   pitcher, game["label"], key)}


def obr_bounds(swing_val: int, result_ranges: list, obr_extra: frozenset = frozenset()) -> tuple[int, int] | None:
    """(obr_lo, obr_hi) pitch-domain bounds of the On-Base Range for a swing
    value - the OBR radius is the largest hi-distance among XBH/BB-1B (plus
    obr_extra, e.g. SacF/DSacF/GORA) categories, applied symmetrically around
    swing_val on the 1-1000 wheel. Mirrors the Swing Suggestions panel."""
    obr_cats = utils._OBR | obr_extra
    radius = max((hi for r, _lo, hi in result_ranges if r in obr_cats), default=0)
    if radius <= 0:
        return None
    lo = ((swing_val - radius - 1) % 1000) + 1
    hi = ((swing_val + radius - 1) % 1000) + 1
    return lo, hi


def sacf_bounds(swing_val: int, result_ranges: list, obr_radius: int) -> tuple[int, int] | None:
    """(sacf_lo, sacf_hi) - the wider Sac Fly/DSacF range as a second ring
    outside OBR, independent of extend_sacf (which folds SacF into the core
    OBR band itself rather than showing it separately). Only returned when
    it actually extends further than obr_radius already does - redundant
    otherwise, whether because extend_sacf already folded it in or there's
    no SacF/DSacF entry in result_ranges at all. Mirrors the Streamlit page's
    own _sacf_max_p > _obr_max_p gate."""
    radius = max((hi for r, _lo, hi in result_ranges if r in ("SacF", "DSacF")), default=0)
    if radius <= obr_radius:
        return None
    lo = ((swing_val - radius - 1) % 1000) + 1
    hi = ((swing_val + radius - 1) % 1000) + 1
    return lo, hi


def _band_scores(df: pd.DataFrame, band: dict | None):
    """Expected swing score at every spot on the wheel (the radials' thin rim band), from the combined model's prediction as of
    the end of df. band = {"ranges", "metric", "live_ctx"}; None (or no prediction yet) = no rim band."""
    if not band:
        return None
    try:
        pl = _pitch_likelihood_prediction(df, **(band.get("live_ctx") or {}))
    except Exception:
        return None
    if pl is None:
        return None
    return utils.expected_swing_scores(pl["combined"], band["ranges"], band.get("metric", "obp"))


def pitches_radial_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, obr: tuple[int, int] | None = None,
                        sacf: tuple[int, int] | None = None, band: dict | None = None, **context_kwargs) -> go.Figure:
    df_f = apply_prior_context(df, bucket_kind="pitch", **context_kwargs)
    n_actual = min(n, int(df_f["pitch"].notna().sum())) if "pitch" in df_f.columns else 0
    obr_lo, obr_hi = obr if obr is not None else (None, None)
    sacf_lo, sacf_hi = sacf if sacf is not None else (None, None)
    return utils.radial_recent_pitches_chart(df_f, n=n, value_col="pitch", title=f"Last {n_actual} Pitches",
                                              obr_lo=obr_lo, obr_hi=obr_hi, sacf_lo=sacf_lo, sacf_hi=sacf_hi,
        score_band_scores=_band_scores(df, band))


def deltas_radial_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, center_on_prev: bool = False,
                       obr: tuple[int, int] | None = None, sacf: tuple[int, int] | None = None,
                       band: dict | None = None, **context_kwargs) -> go.Figure:
    df_f = apply_prior_context(df, bucket_kind="delta", **context_kwargs)
    n_actual = min(n, int(df_f["pitch_circ_delta"].notna().sum())) if "pitch_circ_delta" in df_f.columns else 0
    anchor = _last_value(df, "pitch")
    title = f"Last {n_actual} Implied Pitches" if center_on_prev else f"Last {n_actual} Deltas"
    obr_lo, obr_hi = obr if obr is not None else (None, None)
    sacf_lo, sacf_hi = sacf if sacf is not None else (None, None)
    return utils.radial_recent_deltas_chart(df_f, n=n, delta_col="pitch_circ_delta", value_col="pitch",
                                             title=title, center_on_prev=center_on_prev, anchor=anchor,
                                             obr_lo=obr_lo, obr_hi=obr_hi, sacf_lo=sacf_lo, sacf_hi=sacf_hi,
        score_band_scores=_band_scores(df, band))


def delta2_radial_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, center_on_prev: bool = False,
                       obr: tuple[int, int] | None = None, sacf: tuple[int, int] | None = None,
                       band: dict | None = None, **context_kwargs) -> go.Figure:
    df_f = apply_prior_context(df, bucket_kind="delta2", **context_kwargs)
    n_actual = (min(n, int(df_f["pitch_circ_delta2_signed"].notna().sum()))
                if "pitch_circ_delta2_signed" in df_f.columns else 0)
    anchor = _last_value(df, "pitch")
    anchor_delta = _last_value(df, "pitch_circ_delta")
    title = f"Last {n_actual} Implied Pitches (Δ²)" if center_on_prev else f"Last {n_actual} Delta²s"
    obr_lo, obr_hi = obr if obr is not None else (None, None)
    sacf_lo, sacf_hi = sacf if sacf is not None else (None, None)
    return utils.radial_recent_delta2_chart(df_f, n=n, delta2_col="pitch_circ_delta2_signed",
                                             delta_col="pitch_circ_delta", value_col="pitch",
                                             title=title, center_on_prev=center_on_prev,
                                             anchor=anchor, anchor_delta=anchor_delta,
                                             obr_lo=obr_lo, obr_hi=obr_hi, sacf_lo=sacf_lo, sacf_hi=sacf_hi,
        score_band_scores=_band_scores(df, band))


def shadow_delta_radial_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, center_on_prev: bool = False,
                             obr: tuple[int, int] | None = None, sacf: tuple[int, int] | None = None,
                             band: dict | None = None, **context_kwargs) -> go.Figure:
    # center_on_prev anchors on the batter's last actual SWING, not the
    # pitcher's last pitch like deltas/delta2_radial_fig do - swing + shadow
    # delta is exactly how the upcoming pitch is estimated (see enrich_df's
    # pitch_shadow_delta_signed), so "map onto previous X" means a different
    # anchor column here than it does for those two.
    df_f = apply_prior_context(df, bucket_kind="shadow_delta", **context_kwargs)
    n_actual = (min(n, int(df_f["pitch_shadow_delta_signed"].notna().sum()))
                if "pitch_shadow_delta_signed" in df_f.columns else 0)
    anchor = _last_value(df, "swing")
    title = f"Last {n_actual} Implied Pitches (Shadow)" if center_on_prev else f"Last {n_actual} Shadow Δs"
    obr_lo, obr_hi = obr if obr is not None else (None, None)
    sacf_lo, sacf_hi = sacf if sacf is not None else (None, None)
    return utils.radial_recent_deltas_chart(df_f, n=n, delta_col="pitch_shadow_delta_signed", value_col="swing",
                                             title=title, center_on_prev=center_on_prev, anchor=anchor,
                                             obr_lo=obr_lo, obr_hi=obr_hi, sacf_lo=sacf_lo, sacf_hi=sacf_hi,
        score_band_scores=_band_scores(df, band))


def combined_radial_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, include_delta2: bool = False,
                         obr: tuple[int, int] | None = None, sacf: tuple[int, int] | None = None,
                         band: dict | None = None, **context_kwargs) -> go.Figure:
    df_pitches = apply_prior_context(df, bucket_kind="pitch", **context_kwargs)
    df_deltas = apply_prior_context(df, bucket_kind="delta", **context_kwargs)
    df_delta2 = apply_prior_context(df, bucket_kind="delta2", **context_kwargs) if include_delta2 else None
    anchor = _last_value(df, "pitch")
    anchor_delta = _last_value(df, "pitch_circ_delta")
    n_pitches = min(n, int(df_pitches["pitch"].notna().sum())) if "pitch" in df_pitches.columns else 0
    n_deltas = (min(n, int(df_deltas["pitch_circ_delta"].notna().sum()))
                if "pitch_circ_delta" in df_deltas.columns else 0)
    n_delta2 = (min(n, int(df_delta2["pitch_circ_delta2_signed"].notna().sum()))
                if include_delta2 and df_delta2 is not None and "pitch_circ_delta2_signed" in df_delta2.columns
                else 0)
    n_actual = max(n_pitches, n_deltas, n_delta2)
    obr_lo, obr_hi = obr if obr is not None else (None, None)
    sacf_lo, sacf_hi = sacf if sacf is not None else (None, None)
    return utils.radial_combined_chart(df_pitches, df_deltas, n=n, value_col="pitch",
                                        delta_col="pitch_circ_delta", title=f"Last {n_actual} Combined",
                                        anchor=anchor, df_delta2=df_delta2, delta2_col="pitch_circ_delta2_signed",
                                        anchor_delta=anchor_delta, include_delta2=include_delta2,
                                        obr_lo=obr_lo, obr_hi=obr_hi, sacf_lo=sacf_lo, sacf_hi=sacf_hi,
        score_band_scores=_band_scores(df, band))


# ── animated radials (GIF) ───────────────────────────────────────────────────

# kaleido (the image renderer) is a single shared browser process: the GIF path starts / stops a persistent one to render
# its ~40 frames in a second or two each, so every render in the bot takes this lock (discord_bot._write_png does too).
KALEIDO_LOCK = threading.RLock()
GIF_MAX_FRAMES = 60
GIF_PITCH_MS = 1000      # how long each pitch stays on screen in the GIF (the Streamlit replay defaults to 2 s)


def _animated_radial(df: pd.DataFrame, id_sources: list[tuple[str, str]], build, n: int, context_kwargs: dict) -> go.Figure:
    """utils.radial_animation over a raw (unfiltered) df: the context filter is applied INSIDE build for every frame, and
    the steps of the replay are the dots that survive that filter. id_sources: (bucket_kind, column carrying the dot)."""
    ids: set = set()
    for kind, col in id_sources:
        df_f = apply_prior_context(df, bucket_kind=kind, **context_kwargs)
        if col in df_f.columns:
            ids |= set(df_f.loc[df_f[col].notna(), "id"])
    return utils.radial_animation(lambda ds, cut: build(ds[0]), [df], sorted(ids), n,
                                  max_frames=GIF_MAX_FRAMES, pitch_ms=GIF_PITCH_MS, controls=False)


def pitches_radial_anim(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, obr: tuple[int, int] | None = None,
                         sacf: tuple[int, int] | None = None, band: dict | None = None, **context_kwargs) -> go.Figure:
    return _animated_radial(df, [("pitch", "pitch")],
                            lambda d: pitches_radial_fig(d, n=n, obr=obr, sacf=sacf, **context_kwargs), n, context_kwargs)


def deltas_radial_anim(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, center_on_prev: bool = False,
                        obr: tuple[int, int] | None = None, sacf: tuple[int, int] | None = None,
                        band: dict | None = None, **context_kwargs) -> go.Figure:
    return _animated_radial(df, [("delta", "pitch_circ_delta")],
                            lambda d: deltas_radial_fig(d, n=n, center_on_prev=center_on_prev, obr=obr, sacf=sacf,
                                                        **context_kwargs), n, context_kwargs)


def delta2_radial_anim(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, center_on_prev: bool = False,
                        obr: tuple[int, int] | None = None, sacf: tuple[int, int] | None = None,
                        band: dict | None = None, **context_kwargs) -> go.Figure:
    return _animated_radial(df, [("delta2", "pitch_circ_delta2_signed")],
                            lambda d: delta2_radial_fig(d, n=n, center_on_prev=center_on_prev, obr=obr, sacf=sacf,
                                                        **context_kwargs), n, context_kwargs)


def shadow_delta_radial_anim(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, center_on_prev: bool = False,
                              obr: tuple[int, int] | None = None, sacf: tuple[int, int] | None = None,
                              band: dict | None = None, **context_kwargs) -> go.Figure:
    return _animated_radial(df, [("shadow_delta", "pitch_shadow_delta_signed")],
                            lambda d: shadow_delta_radial_fig(d, n=n, center_on_prev=center_on_prev, obr=obr, sacf=sacf,
                                                              **context_kwargs), n, context_kwargs)


def combined_radial_anim(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, include_delta2: bool = False,
                          obr: tuple[int, int] | None = None, sacf: tuple[int, int] | None = None,
                          band: dict | None = None, **context_kwargs) -> go.Figure:
    sources = [("pitch", "pitch"), ("delta", "pitch_circ_delta")]
    if include_delta2:
        sources.append(("delta2", "pitch_circ_delta2_signed"))
    return _animated_radial(df, sources,
                            lambda d: combined_radial_fig(d, n=n, include_delta2=include_delta2, obr=obr, sacf=sacf,
                                                          **context_kwargs), n, context_kwargs)


def radial_gif_bytes(anim: go.Figure, width: int = 640, scale: float = 1.5, frame_ms: int = 1000,
                      hold_ms: int = 3000) -> bytes:
    """Render an animation figure (utils.radial_animation, controls=False) to an endlessly looping GIF: every frame is
    drawn through the same dark-theme pipeline as the static PNGs; each pitch stays on screen for GIF_PITCH_MS and the
    last frame holds for hold_ms. A persistent kaleido browser keeps each frame to a fraction of a second (about 17 s for 50 frames)."""
    import kaleido
    from PIL import Image

    meta = anim.layout.meta if isinstance(anim.layout.meta, dict) else {}
    gaps, pitch_ms = meta.get("frame_gaps"), meta.get("pitch_ms", frame_ms)
    n_frames = len(anim.frames)
    # pitches between each frame and the newest one (the last frame is the live chart): the gaps are pitches advanced to
    # reach each frame, so what is left after frame k is how many pitches old it is
    ago = [sum(gaps[k + 1:]) for k in range(n_frames)] if gaps and len(gaps) == n_frames else [None] * n_frames
    pad_b = 24                                    # room under the disc so the bottom "500" label is not clipped
    height = int(anim.layout.height or 390) + pad_b
    figs = []
    for k, f in enumerate(anim.frames):
        data = list(anim.data)
        for i, tr in zip(f.traces, f.data):
            data[i] = tr
        g = go.Figure(data=data, layout=anim.layout)
        apply_dark_theme(g)
        # the "Latest pitch" / model-dot legend sits on the dark page: give it a light backing so its dark ring reads
        g.update_layout(legend=dict(bgcolor="rgba(240,240,240,0.95)", font=dict(color="#1f1f1f"), borderwidth=0))
        m = anim.layout.margin
        g.update_layout(margin=dict(l=m.l if m.l is not None else 30, r=m.r if m.r is not None else 30,
                                    t=m.t if m.t is not None else 36, b=(m.b if m.b is not None else 10) + pad_b))
        if ago[k] is not None:
            # top-right tag: how stale this frame is, since a GIF cannot show the live chart's own "now"
            live = ago[k] == 0
            text = "Newest pitch" if live else f"{ago[k]} pitch{'es' if ago[k] != 1 else ''} ago"
            g.add_annotation(xref="paper", yref="paper", x=1.0, y=1.0, xanchor="right", yanchor="bottom", yshift=2,
                             text=f"<b>{text}</b>", showarrow=False, font=dict(size=15, color="#ffffff"),
                             bgcolor="#1f7a3a" if live else DARK_SECONDARY_BG, borderpad=6,
                             bordercolor="#2ca02c" if live else DARK_GRID, borderwidth=1.5)
        figs.append(g)
    with KALEIDO_LOCK:
        kaleido.start_sync_server(n=1)
        try:
            pngs = [g.to_image(format="png", width=width, height=height, scale=scale) for g in figs]
        finally:
            kaleido.stop_sync_server()
    rgb = [Image.open(io.BytesIO(b)).convert("RGB") for b in pngs]
    # One shared 256-colour palette for every frame (built from a montage of evenly spaced frames). Quantizing each frame
    # on its own gave every frame slightly different pastels / colorbar shades, which flickered and banded.
    sample = [rgb[round(i * (len(rgb) - 1) / 5)] for i in range(6)] if len(rgb) > 6 else rgb
    w0, h0 = rgb[0].size
    sheet = Image.new("RGB", (w0, h0 * len(sample)))
    for i, im in enumerate(sample):
        sheet.paste(im, (0, i * h0))
    palette = sheet.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    ims = [im.quantize(palette=palette, dither=Image.Dither.NONE) for im in rgb]
    out = io.BytesIO()
    if gaps and len(gaps) == len(ims):
        # each frame is held for as many pitches as it advances to the next one, so the pace is one pitch per pitch_ms
        durations = [int(gaps[k + 1] * pitch_ms) for k in range(len(ims) - 1)] + [hold_ms]
    else:
        durations = [frame_ms] * (len(ims) - 1) + [hold_ms]
    ims[0].save(out, format="GIF", save_all=True, append_images=ims[1:], duration=durations, loop=0, optimize=True,
                disposal=1)
    return out.getvalue()


# ── batter ───────────────────────────────────────────────────────────────────

def batter_hot_zone_fig(df: pd.DataFrame, init_bucket: int = HOT_ZONE_DEFAULT_BUCKET,
                         follow_bucket: int = HOT_ZONE_DEFAULT_BUCKET) -> go.Figure:
    return utils.hot_zone_matrix(
        df, value_col="swing", group_cols=["game_id", "batter_name"],
        init_bucket_size=init_bucket, follow_bucket_size=follow_bucket,
    )


def batter_zone_polar_fig(df: pd.DataFrame) -> go.Figure:
    zone_counts = df["swing_zone"].value_counts().to_dict()
    return utils.zone_polar(zone_counts, title="Swing Zone Frequency")


def batter_last_n_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, swing_offset: bool = False,
                       show_pitch: bool = False) -> go.Figure:
    return utils.last_n_combined_chart(df, n=n, delta_col="swing", title=f"Last {n} Swings",
                                        swing_offset=swing_offset, pannable=False,
                                        show_value=show_pitch, show_opp=True)


def batter_delta_heatmap_fig(df: pd.DataFrame, bucket: int = DELTA_DEFAULT_BUCKET) -> go.Figure:
    return utils.next_delta_vs_prior_delta_heatmap(df, title="Next Swing Δ vs Prior Swing Δ",
                                                    value_col="swing", bucket_size=bucket)


def batter_diff_delta_heatmap_fig(df: pd.DataFrame) -> go.Figure:
    return utils.diff_vs_next_pitch_delta_heatmap(df, title="Next Swing Δ vs Prior Diff", value_col="swing")


def batter_first_pitch_figs(df: pd.DataFrame) -> dict[str, go.Figure]:
    fpa = df[df["is_fp_app"] == True]
    fpi = df[df["is_fp_inn"] == True]
    return {
        "first_pitch_appearance.png": utils.zone_polar(
            fpa["swing_zone"].value_counts().to_dict() if not fpa.empty else {}, title="First Pitch of Appearance"),
        "first_pitch_inning.png": utils.zone_polar(
            fpi["swing_zone"].value_counts().to_dict() if not fpi.empty else {}, title="First Pitch of Inning"),
    }


def batter_delta_distributions_figs(df: pd.DataFrame, signed: bool = True) -> dict[str, go.Figure]:
    figs = {}
    inn = utils.between_inning_deltas(df, value_col="swing")
    if not inn.empty:
        figs["between_inning.png"] = utils.delta_histogram(inn, title="Between-Inning", signed=signed)
    game = utils.between_game_deltas(df, value_col="swing")
    if not game.empty:
        figs["between_game.png"] = utils.delta_histogram(game, title="Between-Game", signed=signed)
    ab = df["swing_circ_delta"].dropna() if "swing_circ_delta" in df.columns else pd.Series(dtype=float)
    if not ab.empty:
        figs["previous_ab.png"] = utils.delta_histogram(ab, title="Previous AB", signed=signed)
    return figs


# ── catcher ──────────────────────────────────────────────────────────────────

_CATCHER_CONTEXT_DEFAULTS = dict(
    fp_app_col="is_ft_app", fp_inn_col="is_ft_inn",
    result_category_fn=utils.steal_result_category,
)


def catcher_hot_zone_fig(df: pd.DataFrame, init_bucket: int = HOT_ZONE_DEFAULT_BUCKET,
                          follow_bucket: int = HOT_ZONE_DEFAULT_BUCKET) -> go.Figure:
    return utils.hot_zone_matrix(
        df, value_col="throw_num", group_cols=["catcher_name"], title="Hot Zone Throw Matrix",
        init_bucket_size=init_bucket, follow_bucket_size=follow_bucket,
    )


def catcher_zone_polar_fig(df: pd.DataFrame) -> go.Figure:
    zone_counts = df["throw_zone"].value_counts().to_dict()
    return utils.zone_polar(zone_counts, title="Throw Zone Frequency")


def throws_radial_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, **context_kwargs) -> go.Figure:
    ctx = {"pitch_col": "throw_num", **_CATCHER_CONTEXT_DEFAULTS, **context_kwargs}
    df_f = apply_prior_context(df, bucket_kind="pitch", **ctx)
    n_actual = min(n, int(df_f["throw_num"].notna().sum())) if "throw_num" in df_f.columns else 0
    return utils.radial_recent_pitches_chart(df_f, n=n, value_col="throw_num", title=f"Last {n_actual} Throws")


def throw_deltas_radial_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, center_on_prev: bool = False,
                             **context_kwargs) -> go.Figure:
    ctx = {"delta_col": "throw_num_circ_delta", **_CATCHER_CONTEXT_DEFAULTS, **context_kwargs}
    df_f = apply_prior_context(df, bucket_kind="delta", **ctx)
    n_actual = (min(n, int(df_f["throw_num_circ_delta"].notna().sum()))
                if "throw_num_circ_delta" in df_f.columns else 0)
    anchor = _last_value(df, "throw_num")
    title = f"Last {n_actual} Implied Throws" if center_on_prev else f"Last {n_actual} Deltas"
    return utils.radial_recent_deltas_chart(df_f, n=n, delta_col="throw_num_circ_delta", value_col="throw_num",
                                             title=title, center_on_prev=center_on_prev, anchor=anchor)


def throw_combined_radial_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, **context_kwargs) -> go.Figure:
    df_throws = apply_prior_context(df, bucket_kind="pitch",
                                     **{"pitch_col": "throw_num", **_CATCHER_CONTEXT_DEFAULTS, **context_kwargs})
    df_deltas = apply_prior_context(df, bucket_kind="delta",
                                     **{"delta_col": "throw_num_circ_delta", **_CATCHER_CONTEXT_DEFAULTS,
                                        **context_kwargs})
    anchor = _last_value(df, "throw_num")
    n_throws = min(n, int(df_throws["throw_num"].notna().sum())) if "throw_num" in df_throws.columns else 0
    n_deltas = (min(n, int(df_deltas["throw_num_circ_delta"].notna().sum()))
                if "throw_num_circ_delta" in df_deltas.columns else 0)
    n_actual = max(n_throws, n_deltas)
    return utils.radial_combined_chart(df_throws, df_deltas, n=n, value_col="throw_num",
                                        delta_col="throw_num_circ_delta", title=f"Last {n_actual} Combined",
                                        anchor=anchor)


def catcher_last_n_fig(df: pd.DataFrame, n: int = RADIAL_DEFAULT_N, swing_offset: bool = False,
                        est_delta_overlay: bool = False, show_steals: bool = False) -> go.Figure:
    return utils.last_n_combined_chart(df, n=n, value_col="throw_num", opp_col="steal_num",
                                        delta_col="throw_num", title=f"Last {n} Throws",
                                        swing_offset=swing_offset, segment_games=True, pannable=False,
                                        est_delta_overlay=est_delta_overlay,
                                        value_label="Throw", opp_label="Steal", pa_label="Attempt",
                                        show_value=True, show_opp=show_steals)


def catcher_delta_heatmap_fig(df: pd.DataFrame, bucket: int = DELTA_DEFAULT_BUCKET) -> go.Figure:
    return utils.next_delta_vs_prior_delta_heatmap(df, title="Next Throw Δ vs Prior Throw Δ",
                                                    value_col="throw_num", bucket_size=bucket,
                                                    delta_col="throw_num_circ_delta", group_cols=["catcher_name"])


def catcher_safe_range_gauge_fig(df: pd.DataFrame, safe_lo: int, safe_hi: int, steal_val: int,
                                  bucket: int = 10, padding: int = 100) -> go.Figure:
    vals = df[df["throw_num"].notna()]["throw_num"].astype(int).tolist()
    return utils.obr_gauge_donut(vals, safe_lo, safe_hi, steal_val, padding=padding, bucket_width=bucket,
                                  title="Safe Range Throw Frequency")


def catcher_delta_distribution_fig(df: pd.DataFrame, signed: bool = True) -> go.Figure | None:
    ab = df["throw_num_circ_delta"].dropna() if "throw_num_circ_delta" in df.columns else pd.Series(dtype=float)
    if ab.empty:
        return None
    return utils.delta_histogram(ab, title="Previous AB", signed=signed)


# ── pitcher: percentile card / tendencies over time / sequence viewer / swing analyzer ──

def percentile_card_fig(df: pd.DataFrame, pitcher_name: str, player_id: int | None,
                         stats_df: pd.DataFrame, ma_percentiles: dict, recent_n: int = 50) -> go.Figure | None:
    recent_df = df.sort_values("id").tail(recent_n)
    recent_stats = utils.compute_recent_pitcher_stats(recent_df)
    recent_n_actual = int(recent_df["swing"].notna().sum())
    return utils.pitcher_percentile_card(
        pitcher_name, stats_df,
        recent_vals=recent_stats if recent_stats else None,
        recent_n=recent_n_actual if recent_stats else None,
        player_id=player_id,
        ma_percentiles=ma_percentiles if ma_percentiles else None,
    )


MA_METRIC_CHOICES = list(utils._MA_METRICS.keys())
MA_METRIC_LABELS = {k: v["label"] for k, v in utils._MA_METRICS.items()}


def tendencies_over_time_fig(df: pd.DataFrame, metric: str = "avg_delta") -> go.Figure | None:
    return utils.pitcher_ma_figure(df, metric)


_SEQ_DOMAIN_SPECS = {
    "pitch": dict(col="pitch", hist_col="pitch", abs_val=False, y_range=(1, 1000), y_label="Pitch value",
                  domain="value", default_bucket=HOT_ZONE_DEFAULT_BUCKET),
    "delta": dict(col="pitch_circ_delta", hist_col="pitch_circ_delta", abs_val=True, y_range=(0, 500),
                  y_label="|Δ|", domain="delta", default_bucket=DELTA_DEFAULT_BUCKET),
    "delta2": dict(col="pitch_circ_delta2", hist_col="pitch_circ_delta2", abs_val=True, y_range=(0, 500),
                   y_label="|Δ²|", domain="delta2", default_bucket=DELTA_DEFAULT_BUCKET),
}


def sequence_viewer_fig(df: pd.DataFrame, domain: str = "pitch", match_last: int = 1,
                         bucket: int | None = None) -> go.Figure | None:
    """Pitcher Sequence Viewer: historical 4-point paths matching the pitcher's
    own most recent 1-2 values in the given domain (pitch value, |Δ|, or |Δ²|)."""
    spec = _SEQ_DOMAIN_SPECS[domain]
    bucket = bucket or spec["default_bucket"]
    if df.empty or spec["col"] not in df.columns:
        return None
    hist = df[df[spec["col"]].notna()].sort_values("id")[spec["col"]]
    hist = (hist.abs() if spec["abs_val"] else hist).astype(int).tolist()
    if not hist:
        return None
    prior_val = hist[-1]
    prior_val2 = hist[-2] if len(hist) >= 2 and match_last == 2 else None
    res = utils.sequence_matches(df, "pitch", bucket, prior_val, prior_val2=prior_val2, domain=spec["domain"])
    if not res:
        return None
    mode_note = "matched on last 2 values" if match_last == 2 else None
    return utils.sequence_viewer_figure(
        res["matches"], hist[-3:], spec["y_range"], spec["y_label"], bucket,
        selected_bin=None, mode_note=mode_note, mobile=False,
    )


def swing_analyzer_fig(df: pd.DataFrame, swing_value: int, n: int = 50,
                        result_ranges: list | None = None, obr_extra: frozenset = frozenset()) -> go.Figure:
    pa_df = df[df["pitch"].notna()].sort_values("id").tail(n)
    return utils.swing_predictor_chart(
        pa_df, swing=swing_value, n=n, result_ranges=result_ranges,
        tick_label=f"Last {n} pitches", obr_extra=obr_extra,
    )


_OPTIMAL_SWING_BASES = {"values", "delta", "delta2"}


def optimal_swing_fig(df: pd.DataFrame, n: int = 50, metric: str = "obp", basis: str = "values",
                       result_ranges: list | None = None, obr_extra: frozenset = frozenset()) -> go.Figure | None:
    """Optimal Swing: expected-score curve over every possible swing value,
    built from the pitcher's recent pitches (basis="values"), or their
    implied-next-pitch projections from recent deltas/delta-squareds."""
    recent = df[df["pitch"].notna()].sort_values("id").tail(n)["pitch"].astype(int).tolist()
    if not recent:
        return None
    if basis == "delta":
        vals = utils.project_from_deltas(recent)
    elif basis == "delta2":
        vals = utils.project_from_delta2s(recent)
    else:
        vals = recent
    if not vals:
        return None
    ranges = result_ranges or utils.RESULT_RANGES
    return utils.optimal_swing_chart(vals, ranges, metric, True, obr_extra=obr_extra)


def tendencies_text(df: pd.DataFrame, value_col: str = "pitch", last2_col: str | None = "pitch_last2",
                     label: str = "Pitches") -> str:
    total = len(df)
    meme_counts = {str(n): int((df[value_col] == n).sum()) for n in utils.MEME_NUMBERS}
    meme_total = sum(meme_counts.values())
    lines = [f"**Meme {label}** ({meme_total}{f' - {meme_total/total*100:.1f}%' if total else ''} of all {label.lower()})"]
    for num, cnt in meme_counts.items():
        pct = f" ({cnt/total*100:.1f}%)" if total else ""
        lines.append(f"  **{num}**: {cnt}{pct}")
    lines.append("")
    lines.append("**Most Common Last 2 Digits**")
    if last2_col and last2_col in df.columns:
        last2 = df[last2_col].value_counts().head(5)
    elif value_col in df.columns:
        last2 = df[value_col].dropna().apply(lambda v: int(str(int(v)).zfill(2)[-2:])).value_counts().head(5)
    else:
        last2 = pd.Series(dtype=int)
    for dig, cnt in last2.items():
        pct = f" ({cnt/total*100:.1f}%)" if total else ""
        lines.append(f"  **{int(dig):02d}**: {cnt}{pct}")
    return "\n".join(lines)


def last2_digit_radial_fig(df: pd.DataFrame) -> go.Figure:
    baseline = scouting_data.load_last2_digit_baseline()["pitch"]
    reference = scouting_data.load_last2_digit_reference()["pitch"]
    # Discord's default UI (and most users') is dark, and there's no theme
    # signal to read like Streamlit's st.context.theme - light text reads
    # safely for the overwhelming majority of viewers.
    return utils.last2_digit_radial_chart(df, value_col="pitch", last2_col="pitch_last2",
                                           title="Last 2 Digits", count_label="Pitches",
                                           baseline_probs=baseline, reference=reference, dark_mode=True)


def batter_last2_digit_radial_fig(df: pd.DataFrame) -> go.Figure:
    baseline = scouting_data.load_last2_digit_baseline()["swing"]
    reference = scouting_data.load_last2_digit_reference()["swing"]
    return utils.last2_digit_radial_chart(df, value_col="swing", last2_col=None,
                                           title="Last 2 Digits", count_label="Swings",
                                           baseline_probs=baseline, reference=reference, dark_mode=True)


# ── league ───────────────────────────────────────────────────────────────────

# Column layout for draft_order_fig, exposed so discord_bot.py's logo-paste
# step can compute each row's pixel position from the same numbers the table
# itself was drawn with - column 3 ("") is left blank on purpose, reserved
# as a slot for the team logo pasted in after rendering (go.Table cells are
# text-only, no inline images).
DRAFT_ORDER_COL_WIDTHS = [46, 52, 62, 30, 190, 55, 330, 215, 62, 55, 55]
DRAFT_ORDER_LOGO_COL = 3
DRAFT_ORDER_ROW_HEIGHT = 20
DRAFT_ORDER_HEADER_HEIGHT = 30
DRAFT_ORDER_MARGIN = dict(l=8, r=8, t=52, b=8)
DRAFT_ORDER_SCALE = 1.5


def _fmt_run_diff(rs: int, ra: int) -> str:
    diff = rs - ra
    return f"+{diff}" if diff > 0 else str(diff)


def draft_order_fig(rows: list[dict], teams_by_abbrev: dict[str, dict], title: str = "Draft Order",
                    footnotes: list[str] | None = None) -> go.Figure:
    """Styled Round/Pick/Overall/Team/Notes/Record/Diff/Chg table for
    draft_order.compute_draft_order's output - one row per pick, matching
    every other table this bot sends (see strategy_table_fig). Team name text
    only; discord_bot.py pastes each row's logo into the blank column after
    this renders, using the layout constants above.

    Record/Diff are the ORIGINAL team's (the standing that earned the slot,
    not whoever the pick was traded to) - that's what explains the sort, and
    cycling through all 16 teams once per round means every team's record
    shows up somewhere in the table.
    """
    n = len(rows)
    team_name = lambda ab: (teams_by_abbrev.get(ab) or {}).get("full_team") or ab

    def _record(r: dict) -> str:
        t = teams_by_abbrev.get(r["original_team"]) or {}
        return f"{t.get('wins') or 0}-{t.get('losses') or 0}"

    def _diff(ab: str) -> str:
        t = teams_by_abbrev.get(ab) or {}
        return _fmt_run_diff(t.get("runs_scored") or 0, t.get("runs_allowed") or 0)

    def _move(m):
        return "" if m is None else "-" if m == 0 else f"{'▲' if m > 0 else '▼'}{abs(m)}"

    def _move_color(m):
        return DARK_TEXT if not m else "#3fb950" if m > 0 else "#f85149"

    header_vals = ["Rd", "Pick", "Overall", "", "Team", "Seed", "Tiebreak", "Notes", "Record", "Diff", "Chg"]
    cell_vals = [
        [str(r["round"]) for r in rows],
        [str(r["pick"]) for r in rows],
        [str(r["overall"]) for r in rows],
        [""] * n,
        [team_name(r["team"]) for r in rows],
        [r.get("seed") or "" for r in rows],
        [r.get("tiebreak") or "" for r in rows],
        [r["notes"] for r in rows],
        [_record(r) for r in rows],
        [_diff(r["original_team"]) for r in rows],
        [_move(r.get("move")) for r in rows],
    ]
    font_colors = [DARK_TEXT] * (len(cell_vals) - 1) + [[_move_color(r.get("move")) for r in rows]]
    font_colors[7] = ["#f2c94c" if r.get("conditional") else DARK_TEXT for r in rows]   # a conditional pick reads amber
    align = ["center", "center", "center", "center", "left", "center", "left", "left", "center", "center", "center"]
    row_colors = [DARK_SECONDARY_BG if i % 2 == 0 else DARK_BG for i in range(n)]
    widths = list(DRAFT_ORDER_COL_WIDTHS)
    # a cell that wraps makes its row taller than DRAFT_ORDER_ROW_HEIGHT, which pushes every later logo out of line and
    # grows the table past the figure (clipping the last rows) - so size the text columns to their longest string
    for col, key in ((6, "tiebreak"), (7, "notes")):
        longest = max((len(r.get(key) or "") for r in rows), default=0)
        widths[col] = max(widths[col], int(longest * 6.6) + 20)
    if any(r.get("finish") for r in rows):     # playoff games have been played: add where each team finished
        header_vals.insert(6, "Finish")
        cell_vals.insert(6, [r.get("finish") or "" for r in rows])
        font_colors.insert(6, [DARK_TEXT] * n)
        align.insert(6, "center")
        widths.insert(6, 80)

    fig = go.Figure(data=[go.Table(
        columnwidth=widths,
        header=dict(values=header_vals, fill_color="#061a2e", font=dict(color=DARK_TEXT, size=12), align=align,
                    height=DRAFT_ORDER_HEADER_HEIGHT, line_color="#061a2e"),
        cells=dict(values=cell_vals, fill_color=[row_colors] * len(cell_vals), align=align,
                   font=dict(size=11, color=font_colors), height=DRAFT_ORDER_ROW_HEIGHT, line_color=DARK_GRID),
    )])

    # tiebreak footnotes sit under the table, in the (taller) bottom margin
    foot_h = 14 * len(footnotes) + 10 if footnotes else 0
    margin = dict(DRAFT_ORDER_MARGIN, b=DRAFT_ORDER_MARGIN["b"] + foot_h)
    width = sum(widths) + margin["l"] + margin["r"]
    height = margin["t"] + DRAFT_ORDER_HEADER_HEIGHT + DRAFT_ORDER_ROW_HEIGHT * n + margin["b"]
    fig.update_layout(
        title=dict(text=title, x=0.5, xanchor="center", font=dict(size=14)),
        margin=margin,
        width=width, height=height,
    )
    if footnotes:
        fig.add_annotation(xref="paper", yref="paper", x=0, y=0, xanchor="left", yanchor="top", showarrow=False,
                           align="left", text="<br>".join(footnotes), font=dict(size=10, color="#9aa0a6"),
                           yshift=-6)
    return fig


def _local_logo_path(logo_url: str | None) -> str | None:
    """logo_url from the teams table is either a manifest-relative local path
    (docs/img/logos/<file> on disk - see utils._local_logo_url) or a raw
    external URL for a team the manifest doesn't cover yet. Only the former
    can be composited in without a network fetch - None skips that row's logo
    rather than guessing or blocking on a download."""
    if not logo_url or logo_url.startswith("http"):
        return None
    path = os.path.join(_REPO_ROOT, "docs", logo_url)
    return path if os.path.isfile(path) else None


def composite_draft_order_logos(png_bytes: bytes, rows: list[dict], teams_by_abbrev: dict[str, dict]) -> bytes:
    """Paste each row's team logo into draft_order_fig's blank logo column.
    Pixel math is derived from the same DRAFT_ORDER_* layout constants the
    table was drawn with, so it stays correct regardless of row count -
    verified against the actual kaleido render, not just the nominal layout
    (kaleido adds no extra cell padding beyond what go.Table was given)."""
    scale = DRAFT_ORDER_SCALE
    logo_x_logical = DRAFT_ORDER_MARGIN["l"] + sum(DRAFT_ORDER_COL_WIDTHS[:DRAFT_ORDER_LOGO_COL])
    logo_w_logical = DRAFT_ORDER_COL_WIDTHS[DRAFT_ORDER_LOGO_COL]
    col_px = logo_w_logical * scale
    row_px = DRAFT_ORDER_ROW_HEIGHT * scale
    x0 = logo_x_logical * scale
    box = int(min(col_px, row_px) * 0.82)

    im = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    logo_cache: dict[str, Image.Image | None] = {}
    for i, r in enumerate(rows):
        abbrev = r["team"]
        if abbrev not in logo_cache:
            path = _local_logo_path((teams_by_abbrev.get(abbrev) or {}).get("logo_url"))
            logo_cache[abbrev] = Image.open(path).convert("RGBA") if path else None
        logo = logo_cache[abbrev]
        if logo is None:
            continue
        thumb = ImageOps.contain(logo, (box, box), Image.LANCZOS)
        y0 = (DRAFT_ORDER_MARGIN["t"] + DRAFT_ORDER_HEADER_HEIGHT + i * DRAFT_ORDER_ROW_HEIGHT) * scale
        px = int(x0 + (col_px - thumb.width) / 2)
        py = int(y0 + (row_px - thumb.height) / 2)
        im.paste(thumb, (px, py), thumb)

    out = io.BytesIO()
    im.convert("RGB").save(out, format="PNG")
    return out.getvalue()
