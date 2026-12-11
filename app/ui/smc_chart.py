# app/ui/smc_chart.py -- menggambar hasil app/core/smc.py ke grafik Plotly
# Smart Money Concepts (c) LuxAlgo, CC BY-NC-SA 4.0 (https://creativecommons.org/licenses/by-nc-sa/4.0/)
import math

import pandas as pd

GREEN, RED, BLUE, GRAY = "#089981", "#F23645", "#2157f3", "#878b94"
MONO_BULL, MONO_BEAR = "#b2b5be", "#5d606b"


def palette(style):
    mono = style == "Monochrome"
    return {"bull": MONO_BULL if mono else GREEN, "bear": MONO_BEAR if mono else RED, "mono": mono}


def _rgba(hex_, a):
    h = hex_.lstrip("#")
    return f"rgba({int(h[0:2], 16)},{int(h[2:4], 16)},{int(h[4:6], 16)},{a})"


class _X:
    """Indeks bar -> timestamp; indeks di luar data diekstrapolasi memakai lebar bar terakhir."""
    def __init__(self, index):
        self.index, self.n = index, len(index)
        self.step = (index[-1] - index[-2]) if self.n > 1 else pd.Timedelta(days=1)

    def __call__(self, i):
        i = int(i)
        return self.index[i] if i < self.n else self.index[-1] + self.step * (i - self.n + 1)


def apply_smc(fig, df, res, cfg, first):
    """Tambahkan shapes dan annotations SMC ke baris 1 (harga). first = indeks bar pertama yang terlihat."""
    pal, X, n = palette(cfg.style), _X(df.index), len(df)
    bull, bear = pal["bull"], pal["bear"]
    shapes, notes = [], []
    right = False

    def line(x0, x1, y0, y1, color, dash="solid", width=1):
        shapes.append({"type": "line", "xref": "x", "yref": "y", "x0": X(x0), "x1": X(x1), "y0": y0, "y1": y1,
                       "line": {"color": color, "width": width, "dash": dash}})

    def rect(x0, x1, y0, y1, fill, border=None):
        shapes.append({"type": "rect", "xref": "x", "yref": "y", "x0": X(x0), "x1": X(x1), "y0": y0, "y1": y1, "layer": "below",
                       "fillcolor": fill, "line": {"color": border or "rgba(0,0,0,0)", "width": 1 if border else 0}})

    def text(x, y, t, color, size=10, above=True, xanchor="center"):
        notes.append({"xref": "x", "yref": "y", "x": X(x), "y": y, "text": t, "showarrow": False, "xanchor": xanchor,
                      "yanchor": "bottom" if above else "top", "font": {"color": color, "size": size}})

    # Order block (kotak sampai bar terakhir)
    for internal in (True, False):
        for ob in res["obs"]["internal" if internal else "swing"]:
            if pal["mono"]:
                col = _rgba(MONO_BEAR if ob["bias"] == -1 else MONO_BULL, .25)
            elif internal:
                col = "rgba(247,124,128,.22)" if ob["bias"] == -1 else "rgba(49,121,245,.22)"
            else:
                col = "rgba(178,40,51,.25)" if ob["bias"] == -1 else "rgba(24,72,204,.25)"
            rect(max(ob["idx"], first), n - 1, ob["low"], ob["high"], col, None if internal else col)

    # Fair value gap
    for g in res["fvgs"]:
        if g["x1"] >= first:
            col = (_rgba(MONO_BULL, .3) if g["bias"] == 1 else _rgba(MONO_BEAR, .3)) if pal["mono"] else \
                  ("rgba(0,255,104,.3)" if g["bias"] == 1 else "rgba(255,0,8,.3)")
            rect(max(g["x0"], first), g["x1"], g["bottom"], g["top"], col)

    # Struktur BOS / CHoCH
    for s in res["structs"]:
        if s["x1"] < first:
            continue
        x0 = max(s["x0"], first)
        col = bull if s["bias"] == 1 else bear
        line(x0, s["x1"], s["level"], s["level"], col, "dash" if s["internal"] else "solid")
        text(_round_mid(x0, s["x1"]), s["level"], s["tag"], col, 9 if s["internal"] else 11, above=s["bias"] == 1)

    # Titik swing HH/HL/LH/LL
    for p in res["points"]:
        if p["idx"] >= first:
            text(p["idx"], p["price"], p["text"], bull if p["bias"] == 1 else bear, 10, above=p["bias"] == -1)

    # EQH / EQL
    for e in res["eqs"]:
        if e["x1"] >= first:
            col = bear if e["bias"] == -1 else bull
            line(max(e["x0"], first), e["x1"], e["y0"], e["y1"], col, "dot")
            text(max(e["mid"], first), e["y1"], e["text"], col, 9, above=e["bias"] == -1)

    # Strong / Weak High-Low
    t = res["trail"]
    if cfg.show_hl and not math.isnan(t["top"]) and not math.isnan(t["bottom"]):
        right = True
        line(max(t["top_idx"], first), n + 19, t["top"], t["top"], bear)
        text(n + 19, t["top"], "Strong High" if res["swing_trend"] == -1 else "Weak High", bear, 10, above=True, xanchor="right")
        line(max(t["bottom_idx"], first), n + 19, t["bottom"], t["bottom"], bull)
        text(n + 19, t["bottom"], "Strong Low" if res["swing_trend"] == 1 else "Weak Low", bull, 10, above=False, xanchor="right")

    # Premium / Equilibrium / Discount
    if cfg.show_zones and not math.isnan(t["top"]) and not math.isnan(t["bottom"]):
        hi, lo, x0 = t["top"], t["bottom"], max(t["idx"], first)
        rect(x0, n - 1, 0.95 * hi + 0.05 * lo, hi, _rgba(bear, .2))
        rect(x0, n - 1, 0.525 * lo + 0.475 * hi, 0.525 * hi + 0.475 * lo, _rgba(GRAY, .2))
        rect(x0, n - 1, lo, 0.95 * lo + 0.05 * hi, _rgba(bull, .2))
        mid_x = _round_mid(x0, n - 1)
        text(mid_x, hi, "Premium", bear, 10, above=True)
        text(mid_x, (hi + lo) / 2, "Equilibrium", GRAY, 10, above=True)
        text(mid_x, lo, "Discount", bull, 10, above=False)

    # Level MTF (high/low periode sebelumnya)
    for lv in res["levels"]:
        right = True
        line(max(lv["x0"], first), n + 19, lv["y"], lv["y"], MONO_BULL if pal["mono"] else BLUE)
        text(n + 19, lv["y"], lv["text"], MONO_BULL if pal["mono"] else BLUE, 10, above=lv["text"].endswith("H"), xanchor="right")

    fig.update_layout(shapes=list(fig.layout.shapes) + shapes, annotations=list(fig.layout.annotations) + notes)
    fig.update_xaxes(range=[X(first), X(n + 22 if right else n - 1 + 1)])


def _round_mid(a, b):
    return int(math.floor(0.5 * (a + b) + 0.5))
