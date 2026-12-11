# app/core/smc.py
# Port Python dari indikator "Smart Money Concepts [LuxAlgo]" (Pine Script v5).
# Sumber asli: (c) LuxAlgo, lisensi CC BY-NC-SA 4.0 -> https://creativecommons.org/licenses/by-nc-sa/4.0/
# Karya turunan ini WAJIB mencantumkan atribusi, hanya untuk penggunaan NON-KOMERSIAL,
# dan harus dibagikan dengan lisensi yang sama (ShareAlike).
#
# Perbedaan dari versi TradingView (disengaja):
#  - ATR(200) memakai rata-rata berjalan saat data < 200 bar, supaya EQH/EQL dan filter OB tetap bekerja pada data pendek.
#  - Level MTF (D/W/M) selalu memakai high/low PERIODE SEBELUMNYA, juga saat timeframe grafik sama dengan levelnya.
#  - Fair Value Gap hanya pada timeframe grafik (opsi timeframe lain dan alert TradingView tidak dibawa).
import math
from dataclasses import dataclass

import numpy as np

BULLISH, BEARISH = 1, -1
NAN = float("nan")
ALL, BOS, CHOCH = "All", "BOS", "CHoCH"


@dataclass
class SMCConfig:
    mode: str = "Historical"          # Historical | Present
    style: str = "Colored"            # Colored | Monochrome
    color_candles: bool = False
    show_internal: bool = True
    internal_bull: str = ALL
    internal_bear: str = ALL
    confluence: bool = False
    show_structure: bool = True
    swing_bull: str = ALL
    swing_bear: str = ALL
    show_swing_points: bool = False
    swings_length: int = 50
    show_hl: bool = True              # Strong/Weak High/Low
    show_internal_ob: bool = True
    internal_ob_n: int = 5
    show_swing_ob: bool = False
    swing_ob_n: int = 5
    ob_filter: str = "Atr"            # Atr | Cumulative Mean Range
    ob_mitigation: str = "High/Low"   # Close | High/Low
    show_eq: bool = True
    eq_len: int = 3
    eq_thr: float = 0.1
    show_fvg: bool = False
    fvg_auto: bool = True
    fvg_extend: int = 1
    show_daily: bool = False
    show_weekly: bool = False
    show_monthly: bool = False
    show_zones: bool = False


def _round(x):
    return int(math.floor(x + 0.5))


def _true_range(H, L, C):
    tr = np.empty(len(H))
    tr[0] = H[0] - L[0]
    pc = C[:-1]
    tr[1:] = np.maximum.reduce([H[1:] - L[1:], np.abs(H[1:] - pc), np.abs(L[1:] - pc)])
    return tr


def _atr(tr, length=200):
    out, csum = np.empty(len(tr)), np.cumsum(tr)
    for i in range(len(tr)):
        if i < length - 1:
            out[i] = csum[i] / (i + 1)
        elif i == length - 1:
            out[i] = csum[i] / length
        else:
            out[i] = (tr[i] + (length - 1) * out[i - 1]) / length
    return out


class _Engine:
    def __init__(self, df, cfg):
        self.cfg, self.df = cfg, df
        self.O, self.H, self.L, self.C = (df[c].to_numpy(float) for c in ("Open", "High", "Low", "Close"))
        n = self.n = len(df)
        tr = _true_range(self.H, self.L, self.C)
        self.atr = _atr(tr)
        if cfg.ob_filter == "Atr":
            vm = self.atr
        else:
            vm = np.full(n, np.nan)
            vm[1:] = np.cumsum(tr)[1:] / np.arange(1, n)
        with np.errstate(invalid="ignore"):
            hv = (self.H - self.L) >= 2 * vm
        self.pH = np.where(hv, self.L, self.H)
        self.pL = np.where(hv, self.H, self.L)
        self.piv = {k: {"cur": NAN, "last": NAN, "crossed": False, "idx": 0}
                    for k in ("swingHigh", "swingLow", "internalHigh", "internalLow", "equalHigh", "equalLow")}
        self.leg = {"swing": 0, "internal": 0, "equal": 0}
        self.trend = {"swing": 0, "internal": 0}
        self.bars = {"internal": (True, True), "swing": (True, True)}
        self.trail = {"top": NAN, "bottom": NAN, "idx": 0, "top_idx": 0, "bottom_idx": 0}
        self.obs = {"internal": [], "swing": []}
        self.structs, self.points, self.eqs, self.fvgs = [], [], [], []
        self.candle_trend = np.zeros(n, dtype=int)
        self.cum_delta = 0.0
        self.i = 0

    # ---------- pivot / leg ----------
    def _structure(self, size, kind):
        i, cfg = self.i, self.cfg
        if i < size:
            return
        H, L = self.H, self.L
        leg = self.leg[kind]
        if H[i - size] > H[i - size + 1:i + 1].max():
            leg = 0
        elif L[i - size] < L[i - size + 1:i + 1].min():
            leg = 1
        change, self.leg[kind] = leg - self.leg[kind], leg
        if change == 0:
            return
        k = i - size
        if change == 1:                                   # awal leg bullish = pivot LOW
            p = self.piv[{"equal": "equalLow", "internal": "internalLow", "swing": "swingLow"}[kind]]
            if kind == "equal" and abs(p["cur"] - L[k]) < cfg.eq_thr * self.atr[i]:
                self.eqs.append({"x0": p["idx"], "y0": p["cur"], "x1": k, "y1": float(L[k]), "text": "EQL",
                                 "bias": BULLISH, "mid": _round(0.5 * (p["idx"] + i - size))})
            p["last"], p["cur"], p["crossed"], p["idx"] = p["cur"], float(L[k]), False, k
            if kind == "swing":
                self.trail.update(bottom=p["cur"], idx=k, bottom_idx=k)
                if cfg.show_swing_points:
                    self.points.append({"idx": k, "price": p["cur"], "text": "LL" if p["cur"] < p["last"] else "HL", "bias": BULLISH})
        else:                                             # awal leg bearish = pivot HIGH
            p = self.piv[{"equal": "equalHigh", "internal": "internalHigh", "swing": "swingHigh"}[kind]]
            if kind == "equal" and abs(p["cur"] - H[k]) < cfg.eq_thr * self.atr[i]:
                self.eqs.append({"x0": p["idx"], "y0": p["cur"], "x1": k, "y1": float(H[k]), "text": "EQH",
                                 "bias": BEARISH, "mid": _round(0.5 * (p["idx"] + i - size))})
            p["last"], p["cur"], p["crossed"], p["idx"] = p["cur"], float(H[k]), False, k
            if kind == "swing":
                self.trail.update(top=p["cur"], idx=k, top_idx=k)
                if cfg.show_swing_points:
                    self.points.append({"idx": k, "price": p["cur"], "text": "HH" if p["cur"] > p["last"] else "LH", "bias": BEARISH})

    # ---------- BOS / CHoCH + order block ----------
    def _show(self, internal, bias, tag):
        c = self.cfg
        if internal:
            flt, on = (c.internal_bull if bias == BULLISH else c.internal_bear), c.show_internal
        else:
            flt, on = (c.swing_bull if bias == BULLISH else c.swing_bear), c.show_structure
        return on and (flt == ALL or (flt == BOS and tag != CHOCH) or (flt == CHOCH and tag == CHOCH))

    def _store_ob(self, piv, internal, bias):
        a, b = piv["idx"], self.i
        if b <= a:
            return
        if bias == BEARISH:
            k = a + int(np.argmax(self.pH[a:b]))
        else:
            k = a + int(np.argmin(self.pL[a:b]))
        lst = self.obs["internal" if internal else "swing"]
        if len(lst) >= 100:
            lst.pop()
        lst.insert(0, {"idx": k, "high": float(self.pH[k]), "low": float(self.pL[k]), "bias": bias})

    def _display(self, internal, prev):
        i, cfg, C = self.i, self.cfg, self.C
        key = "internal" if internal else "swing"
        if cfg.confluence:
            o, h, l, c = self.O[i], self.H[i], self.L[i], C[i]
            self.bars[key] = (h - max(c, o) > min(c, o - l), h - max(c, o) < min(c, o - l))
        bull_bar, bear_bar = self.bars[key]
        store = (internal and cfg.show_internal_ob) or (not internal and cfg.show_swing_ob)

        hi = self.piv[key + "High"]
        extra = (self.piv["internalHigh"]["cur"] != self.piv["swingHigh"]["cur"] and bull_bar) if internal else True
        if i > 0 and C[i] > hi["cur"] and C[i - 1] <= prev[key + "High"] and not hi["crossed"] and extra:
            tag = CHOCH if self.trend[key] == BEARISH else BOS
            hi["crossed"], self.trend[key] = True, BULLISH
            if self._show(internal, BULLISH, tag):
                self.structs.append({"internal": internal, "bias": BULLISH, "tag": tag, "x0": hi["idx"], "x1": i, "level": hi["cur"]})
            if store:
                self._store_ob(hi, internal, BULLISH)

        lo = self.piv[key + "Low"]
        extra = (self.piv["internalLow"]["cur"] != self.piv["swingLow"]["cur"] and bear_bar) if internal else True
        if i > 0 and C[i] < lo["cur"] and C[i - 1] >= prev[key + "Low"] and not lo["crossed"] and extra:
            tag = CHOCH if self.trend[key] == BULLISH else BOS
            lo["crossed"], self.trend[key] = True, BEARISH
            if self._show(internal, BEARISH, tag):
                self.structs.append({"internal": internal, "bias": BEARISH, "tag": tag, "x0": lo["idx"], "x1": i, "level": lo["cur"]})
            if store:
                self._store_ob(lo, internal, BEARISH)

    def _delete_obs(self, internal):
        i, cfg = self.i, self.cfg
        bear_src = self.C[i] if cfg.ob_mitigation == "Close" else self.H[i]
        bull_src = self.C[i] if cfg.ob_mitigation == "Close" else self.L[i]
        lst = self.obs["internal" if internal else "swing"]
        for ob in list(lst):
            if (ob["bias"] == BEARISH and bear_src > ob["high"]) or (ob["bias"] == BULLISH and bull_src < ob["low"]):
                lst.remove(ob)

    # ---------- Fair Value Gap ----------
    def _fvg(self):
        i, cfg = self.i, self.cfg
        H, L, C, O = self.H, self.L, self.C, self.O
        for g in list(self.fvgs):
            if (L[i] < g["bottom"] and g["bias"] == BULLISH) or (H[i] > g["top"] and g["bias"] == BEARISH):
                self.fvgs.remove(g)
        if i < 1:
            return
        delta = (C[i - 1] - O[i - 1]) / (O[i - 1] * 100)
        self.cum_delta += abs(delta)
        thr = self.cum_delta / i * 2 if cfg.fvg_auto else 0.0
        if i < 2:
            return
        if L[i] > H[i - 2] and C[i - 1] > H[i - 2] and delta > thr:
            self.fvgs.append({"x0": i - 1, "x1": i + cfg.fvg_extend, "top": float(L[i]), "bottom": float(H[i - 2]), "bias": BULLISH})
        if H[i] < L[i - 2] and C[i - 1] < L[i - 2] and -delta > thr:
            self.fvgs.append({"x0": i - 1, "x1": i + cfg.fvg_extend, "top": float(H[i]), "bottom": float(L[i - 2]), "bias": BEARISH})

    # ---------- loop utama ----------
    def run(self):
        cfg, t = self.cfg, self.trail
        for i in range(self.n):
            self.i = i
            prev = {k: p["cur"] for k, p in self.piv.items()}   # nilai akhir bar sebelumnya (untuk crossover)
            self.candle_trend[i] = self.trend["internal"]
            if cfg.show_hl or cfg.show_zones:
                if not math.isnan(t["top"]):
                    t["top"] = max(self.H[i], t["top"])
                    if t["top"] == self.H[i]:
                        t["top_idx"] = i
                if not math.isnan(t["bottom"]):
                    t["bottom"] = min(self.L[i], t["bottom"])
                    if t["bottom"] == self.L[i]:
                        t["bottom_idx"] = i
            if cfg.show_fvg:
                self._fvg()
            self._structure(cfg.swings_length, "swing")
            self._structure(5, "internal")
            if cfg.show_eq:
                self._structure(cfg.eq_len, "equal")
            if cfg.show_internal or cfg.show_internal_ob or cfg.color_candles:
                self._display(True, prev)
            if cfg.show_structure or cfg.show_swing_ob or cfg.show_hl:
                self._display(False, prev)
            if cfg.show_internal_ob:
                self._delete_obs(True)
            if cfg.show_swing_ob:
                self._delete_obs(False)
        return self._result()

    def _levels(self):
        cfg, idx, out = self.cfg, self.df.index, []
        naive = idx.tz_localize(None) if getattr(idx, "tz", None) is not None else idx
        chart_sec = float(np.median(np.diff(naive.values).astype("timedelta64[s]").astype(float))) if self.n > 1 else 86400.0
        for code, flag, sec in (("D", cfg.show_daily, 86400), ("W", cfg.show_weekly, 604800), ("M", cfg.show_monthly, 2592000)):
            if not flag or chart_sec > sec:                   # grafik lebih tinggi dari levelnya -> lewati (sama dgn Pine)
                continue
            keys = naive.to_period(code)
            last = keys[-1]
            earlier = keys[keys < last]
            if len(earlier) == 0:
                continue
            pos = np.where(keys == earlier.max())[0]
            hi_i, lo_i = pos[int(np.argmax(self.H[pos]))], pos[int(np.argmin(self.L[pos]))]
            out.append({"text": f"P{code}H", "y": float(self.H[hi_i]), "x0": int(hi_i)})
            out.append({"text": f"P{code}L", "y": float(self.L[lo_i]), "x0": int(lo_i)})
        return out

    def _result(self):
        cfg = self.cfg
        structs, points, eqs = self.structs, self.points, self.eqs
        if cfg.mode == "Present":                          # hanya yang terbaru per jenis (seperti mode Present di TradingView)
            def last_by(items, keyf):
                seen, keep = set(), []
                for it in reversed(items):
                    k = keyf(it)
                    if k not in seen:
                        seen.add(k); keep.append(it)
                return keep[::-1]
            structs = last_by(structs, lambda s: (s["internal"], s["bias"]))
            points = last_by(points, lambda p: p["bias"])
            eqs = last_by(eqs, lambda e: e["text"])
        return {"structs": structs, "points": points, "eqs": eqs,
                "obs": {"internal": self.obs["internal"][:cfg.internal_ob_n] if cfg.show_internal_ob else [],
                        "swing": self.obs["swing"][:cfg.swing_ob_n] if cfg.show_swing_ob else []},
                "fvgs": self.fvgs if cfg.show_fvg else [], "levels": self._levels(),
                "trail": dict(self.trail), "swing_trend": self.trend["swing"], "internal_trend": self.trend["internal"],
                "candle_trend": self.candle_trend}


def compute_smc(df, cfg=None):
    """df: OHLC (indeks waktu). Return dict elemen SMC (indeks bar = posisi baris di df)."""
    cfg = cfg or SMCConfig()
    d = df[["Open", "High", "Low", "Close"]].astype(float)
    if len(d) < 12 or d.isna().any().any():
        raise ValueError("Data OHLC belum cukup atau mengandung nilai kosong")
    return _Engine(d, cfg).run()
