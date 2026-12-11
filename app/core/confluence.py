# app/core/confluence.py -- KONFLUENSI tiga layer yang tidak saling tumpang tindih
#
# Aturan kepemilikan indikator (setiap indikator hanya boleh masuk SATU layer):
#   FUNDAMENTAL : ROE, PER, PBV, DER, dividen, margin laba, pertumbuhan laba      (tidak memakai harga/volume historis)
#   TEKNIKAL    : MA/EMA, RSI, MACD, pola candlestick, support/resistance, struktur SMC (BOS/CHoCH)   (HARGA saja, tanpa volume)
#   ALIRAN DANA : volume (CMF, OBV, MFI), broker summary, orderbook                (tekanan beli/jual)
import math

from app.core.horizon import META, longterm_signal, scalping_signal, swing_signal
from app.core.radar import flow
from app.core.smc import SMCConfig, compute_smc

LAYERS = {
    "FUNDAMENTAL": {"name": "Fundamental", "owns": "ROE, PER, PBV, DER, dividen, margin laba, pertumbuhan laba", "pos": "KUAT", "neg": "LEMAH"},
    "TECHNICAL": {"name": "Teknikal", "owns": "MA/EMA, RSI, MACD, candlestick, support/resistance, struktur harga SMC (BOS/CHoCH). Tanpa volume.", "pos": "BULLISH", "neg": "BEARISH"},
    "FLOW": {"name": "Aliran dana", "owns": "Volume (CMF, OBV, MFI), broker summary, orderbook", "pos": "AKUMULASI", "neg": "DISTRIBUSI"},
}
WEIGHTS = {"SCALPING": {"TECHNICAL": .40, "FLOW": .60, "FUNDAMENTAL": 0.0},
           "SWING": {"TECHNICAL": .45, "FLOW": .40, "FUNDAMENTAL": .15},
           "LONGTERM": {"TECHNICAL": .20, "FLOW": .30, "FUNDAMENTAL": .50}}
FLOW_W = {"SCALPING": {"vol": 1.0, "ob": 0.8, "broker": 0.3}, "SWING": {"vol": 1.0, "ob": 0.2, "broker": 1.0},
          "LONGTERM": {"vol": 1.0, "ob": 0.0, "broker": 0.5}}
TECH_SCALE = {"SCALPING": 5, "SWING": 8, "LONGTERM": 4}
SMC_LEN = {"SCALPING": 10, "SWING": 30, "LONGTERM": 60}


def _clip(x, lo=-1.0, hi=1.0):
    return float(max(lo, min(hi, x)))


def _label(layer, score):
    L = LAYERS[layer]
    if layer == "FUNDAMENTAL":
        return "KUAT" if score >= 40 else "CUKUP BAIK" if score >= 15 else "LEMAH" if score <= -40 else "KURANG" if score <= -15 else "NETRAL"
    return (L["pos"] + " KUAT") if score >= 50 else L["pos"] if score >= 25 else (L["neg"] + " KUAT") if score <= -50 else L["neg"] if score <= -25 else "NETRAL"


def _layer(key, ok, score=0, notes=None, parts=None, msg=""):
    return {"layer": key, "name": LAYERS[key]["name"], "ok": ok, "score": int(score), "label": _label(key, score) if ok else "DATA KURANG",
            "notes": notes or ([msg] if msg else []), "parts": parts or []}


def _has(v):
    return v is not None and not (isinstance(v, float) and math.isnan(v))


# ---------------------------------------------------------------- FUNDAMENTAL
def fm_from_info(info, price=None):
    """Normalisasi dict Yahoo `info` -> metrik fundamental (persen)."""
    info = info or {}
    pct = lambda v: v * 100 if _has(v) else None
    rate = info.get("dividendRate")
    p = price or info.get("regularMarketPrice") or info.get("currentPrice")
    return {"roe": pct(info.get("returnOnEquity")), "pe": info.get("trailingPE"), "pbv": info.get("priceToBook"),
            "der": info.get("debtToEquity"), "dy": (rate / p * 100) if _has(rate) and p else None,
            "margin": pct(info.get("profitMargins")), "growth": pct(info.get("earningsGrowth")), "sector": info.get("sector")}


def fm_from_row(r):
    """Normalisasi satu baris hasil fetcher.get_fundamental (roe, dividen sudah dalam persen)."""
    pct = lambda v: v * 100 if _has(v) else None
    nz = lambda v: v if _has(v) and v != 0 else None
    return {"roe": nz(r.get("return_on_equity")), "pe": nz(r.get("pe_ratio")), "pbv": nz(r.get("price_to_book")),
            "der": r.get("debt_to_equity") if _has(r.get("debt_to_equity")) else None,
            "dy": r.get("dividend_yield") if _has(r.get("dividend_yield")) else None,
            "margin": pct(r.get("profit_margin")), "growth": pct(r.get("earnings_growth")), "sector": r.get("sector")}


def fundamental_layer(fm):
    items = []

    def add(name, val, pts, mx, note):
        items.append({"name": name, "value": val, "points": pts, "max": mx, "note": note})

    roe, pe, pbv, der, dy = (fm.get(k) for k in ("roe", "pe", "pbv", "der", "dy"))
    margin, growth, sector = fm.get("margin"), fm.get("growth"), str(fm.get("sector") or "")
    if _has(roe):
        add("ROE", f"{roe:.1f}%", 2 if roe >= 15 else 1 if roe >= 8 else 0 if roe >= 5 else -1 if roe >= 0 else -2, 2, "profitabilitas")
    if _has(pe) and pe != 0:
        add("PER", f"{pe:.1f}x", -2 if pe < 0 else 2 if pe < 12 else 1 if pe < 20 else 0 if pe <= 35 else -1, 2, "valuasi laba (negatif = rugi)")
    if _has(pbv) and pbv > 0:
        add("PBV", f"{pbv:.2f}x", 1 if pbv < 1 else 0 if pbv <= 5 else -1, 1, "valuasi aset")
    if _has(der) and "financ" not in sector.lower():          # DER tidak bermakna untuk bank/keuangan
        add("DER", f"{der:.0f}%", 1 if der < 100 else -1 if der > 200 else 0, 1, "beban utang")
    if _has(dy):
        add("Dividen", f"{dy:.1f}%", 2 if dy >= 4 else 1 if dy >= 2 else 0, 2, "imbal hasil dividen")
    if _has(margin):
        add("Margin laba", f"{margin:.1f}%", 1 if margin >= 15 else -2 if margin < 0 else 0, 1, "efisiensi")
    if _has(growth):
        add("Pertumbuhan laba", f"{growth:+.0f}%", 1 if growth > 10 else -1 if growth < -10 else 0, 1, "momentum laba")
    if len(items) < 3:
        out = _layer("FUNDAMENTAL", False, msg="Data fundamental dari Yahoo kurang lengkap")
        out["items"] = items
        return out
    score = round(_clip(sum(i["points"] for i in items) / sum(i["max"] for i in items)) * 100)
    out = _layer("FUNDAMENTAL", True, score, notes=[f"{i['name']} {i['value']} ({i['points']:+d}/{i['max']})" for i in items])
    out["items"] = items
    return out


# ---------------------------------------------------------------- TEKNIKAL
def technical_layer(sig, smc, horizon):
    if sig is None or sig["recommendation"] == "DATA KURANG":
        return _layer("TECHNICAL", False, msg=(sig or {}).get("reasons", ["Data harga belum cukup"])[0])
    base = _clip(sig["score"] / TECH_SCALE[horizon]) * 70
    struct, notes = 0.0, list(sig["reasons"][:4])
    if smc:
        sw, it = smc["swing_trend"], smc["internal_trend"]
        struct = sw * 20 + it * 10
        notes.append({1: "Struktur swing bullish (higher high / BOS ke atas)", -1: "Struktur swing bearish (lower low / BOS ke bawah)", 0: "Struktur swing belum terbentuk"}[sw])
        t = smc["trail"]
        if _has(t["top"]) and _has(t["bottom"]) and t["top"] > t["bottom"]:
            pos = (sig["entry"] - t["bottom"]) / (t["top"] - t["bottom"])
            notes.append(f"Harga di {'zona discount' if pos < 0.475 else 'zona premium' if pos > 0.525 else 'equilibrium'} rentang swing ({pos:.0%})")
    return _layer("TECHNICAL", True, round(_clip((base + struct) / 100) * 100), notes=notes)


# ---------------------------------------------------------------- ALIRAN DANA
def flow_layer(radar, horizon, broker=None, orderbook=None):
    w, parts = FLOW_W[horizon], []
    if radar and radar["ok"]:
        parts.append(("Volume (CMF, OBV, MFI)", radar["score"], w["vol"]))
    if broker and w["broker"] > 0:
        parts.append(("Broker summary (CSV)", broker["score"], w["broker"]))
    if orderbook and w["ob"] > 0:
        parts.append(("Orderbook (CSV)", orderbook["score"], w["ob"]))
    if not parts:
        return _layer("FLOW", False, msg=(radar or {}).get("notes", ["Data volume belum cukup"])[0])
    score = round(sum(s * x for _, s, x in parts) / sum(x for _, _, x in parts))
    notes = [f"{n}: {s:+d} (bobot {x:g})" for n, s, x in parts]
    if radar and radar["ok"]:
        notes += radar["notes"]
    if broker:
        notes += broker["notes"] if w["broker"] > 0 else []
    if orderbook:
        notes += orderbook["notes"] if w["ob"] > 0 else []
    return _layer("FLOW", True, score, notes=notes, parts=parts)


# ---------------------------------------------------------------- GABUNGAN
def _story(layers):
    f, t, fu = (layers[k]["score"] if layers[k]["ok"] else None for k in ("FLOW", "TECHNICAL", "FUNDAMENTAL"))
    out = []
    if f is not None and t is not None:
        if f >= 25 and t <= -25:
            out.append("Uang masuk saat tren harga masih turun: kemungkinan akumulasi dini. Tunggu CHoCH bullish sebelum masuk.")
        elif f <= -25 and t >= 25:
            out.append("Harga masih naik tetapi uang keluar: waspada distribusi terselubung.")
        elif f >= 25 and t >= 25:
            out.append("Tren naik didukung uang masuk.")
        elif f <= -25 and t <= -25:
            out.append("Tren turun didukung tekanan jual.")
    if fu is not None and f is not None:
        if fu >= 25 and f <= -25:
            out.append("Fundamental baik tetapi sedang didistribusi: tahan dulu penambahan posisi.")
        elif fu <= -25 and f >= 25:
            out.append("Akumulasi pada saham berfundamental lemah: bersifat spekulatif.")
        elif fu >= 25 and f >= 25 and (t is None or t > -25):
            out.append("Fundamental, aliran dana, dan harga searah: konfluensi terkuat.")
    return out


def combine(horizon, fund, tech, flw):
    layers = {"FUNDAMENTAL": fund, "TECHNICAL": tech, "FLOW": flw}
    w = WEIGHTS[horizon]
    used = [k for k, l in layers.items() if l["ok"] and w[k] > 0]
    base = {"horizon": horizon, **META[horizon], "layers": layers, "weights": w, "used": used}
    if not used:
        return {**base, "ok": False, "total": 0, "label": "DATA KURANG", "action": "WAIT", "agree": 0, "of": 0, "notes": ["Belum ada layer yang bisa dinilai"]}
    total = round(sum(w[k] * layers[k]["score"] for k in used) / sum(w[k] for k in used))
    strong = [k for k in used if abs(layers[k]["score"]) >= 15]
    agree = sum(1 for k in strong if (layers[k]["score"] > 0) == (total > 0))
    label, action = (("KONFLUENSI BELI KUAT", "BUY") if total >= 50 else ("CENDERUNG BELI", "BUY") if total >= 20 else
                     ("KONFLUENSI JUAL KUAT", "SELL") if total <= -50 else ("CENDERUNG JUAL / HINDARI", "SELL") if total <= -20 else
                     ("TIDAK SEARAH, TUNGGU", "WAIT"))
    notes = _story(layers)
    if len(used) == 1:   # satu layer bukan konfluensi
        k = used[0]
        label, action = f"BELUM TERKONFIRMASI (hanya {layers[k]['name']}: {layers[k]['label'].lower()})", "WAIT"
        notes.append(f"Hanya layer {layers[k]['name']} yang tersedia, belum ada layer lain yang mengonfirmasi.")
    return {**base, "ok": True, "total": total, "label": label, "action": action, "agree": agree, "of": len(used), "notes": notes}


def _smc(df, horizon):
    try:
        return compute_smc(df, SMCConfig(show_internal=True, show_structure=True, show_hl=True, show_internal_ob=False,
                                         show_swing_ob=False, show_eq=False, swings_length=SMC_LEN[horizon]))
    except Exception:
        return None


def build_confluence(symbol, df_daily, intraday, info=None, broker=None, orderbook=None):
    """Return list [Scalping, Swing, Longterm] hasil konfluensi."""
    price = float(df_daily["Close"].iloc[-1])
    fund = fundamental_layer(fm_from_info(info, price)) if info else _layer("FUNDAMENTAL", False, msg="Data fundamental tidak tersedia dari Yahoo")
    sigs = {"SCALPING": scalping_signal(intraday), "SWING": swing_signal(df_daily, symbol), "LONGTERM": longterm_signal(df_daily)}
    frames = {"SCALPING": intraday, "SWING": df_daily, "LONGTERM": df_daily}
    out = []
    for h in ("SCALPING", "SWING", "LONGTERM"):
        tech = technical_layer(sigs[h], _smc(frames[h], h) if frames[h] is not None and len(frames[h]) >= 40 else None, h)
        out.append(combine(h, fund, tech, flow_layer(flow(frames[h], h), h, broker, orderbook)))
    return out
