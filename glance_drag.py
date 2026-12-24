"""At a Glance with a draggable swing: every radial in one browser component, sharing one swing.

The figures are glance.panels' own. The OBR / SacF traces in them are a fixed width around the swing, so moving the
swing only rotates them - by the same angle on every wheel, delta wheels included - and the browser needs no range math.
"""
from __future__ import annotations

import json
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components
from plotly.offline import get_plotlyjs_version

_component = components.declare_component("glance_drag", path=str(Path(__file__).parent / "components" / "glance_drag"))

_GOLD = "#f5c518"


def _spec(fig: go.Figure, anchor: int | None, swing: int, dark: bool) -> dict:
    """One panel: the figure plus `home`, the angle the current swing sits at on this wheel (None = not a wheel to
    drag on). anchor is what the wheel's zero stands for: 0 on a 1-1000 wheel, the last pitch / swing on a delta one."""
    fig = go.Figure(fig)
    fig.update_layout(template="plotly_dark" if dark else "plotly_white", paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", dragmode=False)
    home = None
    if anchor is not None and any(t.type == "scatterpolar" for t in fig.data):
        fig.update_polars(bgcolor="white")     # the 22%-alpha slice wedges are made to sit on a white disc
        home = ((swing - anchor) * 0.36) % 360.0
        for t in fig.data:
            if t.meta == "obr":
                t.theta = [float(v) for v in t.theta]
        r_max = float(fig.layout.polar.radialaxis.range[1])
        fig.add_trace(go.Scatterpolar(r=[0, r_max], theta=[home, home], mode="lines", meta="obr",
                                      line=dict(color=_GOLD, width=2), hoverinfo="skip", showlegend=False))
    return {"fig": json.loads(fig.to_json()), "home": home}


def render(figs: dict, ctx: dict, *, swing: int, implied: bool, dark: bool,
           can_apply: bool = True, key: str, ranges: dict | None = None) -> int | None:
    """Draws glance.panels' figures. Returns the dragged swing once, when "Use as Proposed Swing" is pressed.
    ranges: {"obr": half-width, "sacf": half-width or None, "obr_color", "sacf_color"} - the page then lists the OBR / SacF edges
    beside the swing, following it as it is dragged."""
    def anchor(kind: str) -> int | None:
        if kind in ("pitch", "pswing") or implied:
            return 0
        return ctx["last_pitch"] if kind == "delta" else ctx["last_swing"]

    def panel(k: tuple) -> dict:
        kind = k[1] if k[0] in ("zoom", "fp") else k[0]
        if kind == "trace":
            return {"fig": _spec(figs[k], None, swing, dark)["fig"], "home": None, "trace": True}
        return _spec(figs[k], anchor(kind), swing, dark)

    rows = [[panel((kind, r)) for r in ("all", "similar", "result", "leverage")] + [panel(extra)]
            for kind, extra in (("pitch", ("shadow", "all")), ("delta", ("pswing", "all")))]
    zoom = [panel(("zoom", "pitch")), panel(("zoom", "delta")), panel(("trace", "all"))]
    zoom += [panel(k) for k in (("fp", "pitch"), ("fp", "delta")) if k in figs]     # first-pitch radials, when they apply
    picked = _component(rows=rows, zoom=zoom, swing=swing, dark=dark, ranges=ranges,
                        can_apply=can_apply, plotly_version=get_plotlyjs_version(), key=key, default=None)
    # The component's value sticks across reruns, so each press carries a stamp and is acted on once.
    if not picked or picked["at"] == st.session_state.get(f"_{key}_at"):
        return None
    st.session_state[f"_{key}_at"] = picked["at"]
    return int(picked["swing"])
