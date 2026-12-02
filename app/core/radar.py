# app/core/radar.py -- deteksi AKUMULASI / DISTRIBUSI dari harga dan volume per gaya trading
# Memakai CMF (tekanan beli/jual), OBV (volume bertanda), MFI (aliran uang), dan lonjakan volume.
# BUKAN data broker bursa: ini estimasi tekanan beli/jual dari pola harga-volume.
import numpy as np
import pandas as pd
import ta

PROFILE = {
    "SCALPING": {"title": "Scalping", "span": "Beberapa jam sampai 3 hari", "tf": "Per jam", "n": 20, "mfi": 14, "rv": (5, 25), "min": 40, "div_pc": 1.0},
    "SWING": {"title": "Swing", "span": "Sekitar 1 bulan", "tf": "Harian", "n": 20, "mfi": 14, "rv": (5, 25), "min": 40, "div_pc": 2.0},
    "LONGTERM": {"title": "Longterm", "span": "Sekitar 4 bulan", "tf": "Harian", "n": 90, "mfi": 30, "rv": (20, 120), "min": 150, "div_pc": 5.0},
}


def _clip(x, lo=-1.0, hi=1.0):
    return float(max(lo, min(hi, x)))


def _empty(horizon, msg):
    p = PROFILE[horizon]
    return {"horizon": horizon, "title": p["title"], "span": p["span"], "tf": p["tf"], "ok": False, "direction": "NONE",
            "label": "DATA KURANG", "score": 0, "cmf": None, "obv_pct": None, "mfi": None, "relvol": None,
            "price_change": None, "divergence": False, "div_dir": None, "headline": "", "notes": [msg]}


def flow(df, horizon):
    """Skor aliran dana -100 (distribusi kuat) sampai +100 (akumulasi kuat)."""
    p = PROFILE[horizon]
    if df is None or len(df) < p["min"] or "Volume" not in df.columns:
        return _empty(horizon, "Data belum cukup untuk gaya ini")
    d = df.dropna(subset=["High", "Low", "Close"])
    n = p["n"]
    if len(d) < p["min"]:
        return _empty(horizon, "Data belum cukup untuk gaya ini")
    h, l, c = d["High"], d["Low"], d["Close"]
    v = d["Volume"].fillna(0).astype(float)
    if v.tail(n).sum() <= 0:
        return _empty(horizon, "Volume tidak tersedia untuk kode ini")

    cmf = ta.volume.ChaikinMoneyFlowIndicator(h, l, c, v, window=n).chaikin_money_flow().iloc[-1]
    if pd.isna(cmf):
        return _empty(horizon, "Data belum cukup untuk gaya ini")
    obv = ta.volume.OnBalanceVolumeIndicator(c, v).on_balance_volume()
    obv_ratio = float((obv.iloc[-1] - obv.iloc[-n - 1]) / v.tail(n).sum())
    mfi = ta.volume.MFIIndicator(h, l, c, v, window=p["mfi"]).money_flow_index().iloc[-1]
    mfi = 50.0 if pd.isna(mfi) else float(mfi)
    short, long_ = p["rv"]
    lv = v.tail(long_).mean()
    relvol = float(v.tail(short).mean() / lv) if lv > 0 else 1.0
    pc = float((c.iloc[-1] / c.iloc[-n - 1] - 1) * 100)

    base = _clip(cmf / 0.25) * 40 + _clip(obv_ratio / 0.30) * 30 + _clip((mfi - 50) / 30) * 15
    boost = 15 * np.sign(base) * _clip((relvol - 1.3) / 0.7, 0, 1) if relvol > 1.3 else 0.0
    score = int(round(max(-100, min(100, base + boost))))

    # Syarat: tekanan di dalam candle (CMF) harus searah. Tanpa itu, OBV/MFI hanya mengikuti arah harga.
    if abs(cmf) < 0.05 or np.sign(score) != np.sign(cmf):
        score = max(-24, min(24, score))
    if score >= 50: label, dirn = "AKUMULASI KUAT", "ACC"
    elif score >= 25: label, dirn = "AKUMULASI", "ACC"
    elif score <= -50: label, dirn = "DISTRIBUSI KUAT", "DIST"
    elif score <= -25: label, dirn = "DISTRIBUSI", "DIST"
    else: label, dirn = "NETRAL", "NEUTRAL"

    notes = [f"CMF {cmf:+.2f}: " + ("tekanan beli dominan" if cmf > 0.05 else "tekanan jual dominan" if cmf < -0.05 else "beli dan jual seimbang"),
             f"OBV {obv_ratio * 100:+.0f}% dari total volume periode ({n} candle)",
             f"MFI {mfi:.0f}" + (" (jenuh beli)" if mfi > 80 else " (jenuh jual)" if mfi < 20 else "")]
    headline, divergence, div_dir = "", False, None
    if pc <= -p["div_pc"] and cmf >= 0.10:
        divergence, div_dir, headline = True, "ACC", "Harga turun tetapi uang masuk (akumulasi tersembunyi)"
    elif pc >= p["div_pc"] and cmf <= -0.10:
        divergence, div_dir, headline = True, "DIST", "Harga naik tetapi uang keluar (distribusi terselubung)"
    elif relvol > 1.5 and dirn != "NEUTRAL":
        headline = f"Volume {relvol:.1f}x di atas normal"
    if divergence:
        notes.append(headline)
    if relvol > 1.5:
        notes.append(f"Volume {relvol:.1f}x di atas rata-rata")
    notes.append(f"Harga {pc:+.1f}% dalam {n} candle terakhir")
    return {"horizon": horizon, "title": p["title"], "span": p["span"], "tf": p["tf"], "ok": True, "direction": dirn,
            "label": label, "score": score, "cmf": float(cmf), "obv_pct": obv_ratio * 100, "mfi": mfi, "relvol": relvol,
            "price_change": pc, "divergence": divergence, "div_dir": div_dir, "headline": headline, "notes": notes}


def summarize(flows):
    ok = [f for f in flows if f["ok"]]
    if not ok:
        return "Data belum cukup untuk radar."
    acc = [f["title"] for f in ok if f["direction"] == "ACC"]
    dist = [f["title"] for f in ok if f["direction"] == "DIST"]
    if acc and dist:
        return f"<b>Arah berbeda:</b> akumulasi di {', '.join(acc)}, distribusi di {', '.join(dist)}. Pilih sesuai jangka waktu Anda."
    if acc:
        txt = "semua gaya" if len(acc) == len(ok) and len(ok) > 1 else ", ".join(acc)
        return f"<b>Sedang diakumulasi di {txt}.</b>" + (" Tekanan beli konsisten dari jangka pendek sampai panjang." if len(acc) == len(ok) and len(ok) > 1 else "")
    if dist:
        txt = "semua gaya" if len(dist) == len(ok) and len(ok) > 1 else ", ".join(dist)
        return f"<b>Sedang didistribusi di {txt}.</b>" + (" Tekanan jual konsisten dari jangka pendek sampai panjang." if len(dist) == len(ok) and len(ok) > 1 else "")
    return "<b>Belum ada akumulasi atau distribusi yang jelas.</b> Tekanan beli dan jual relatif seimbang."
