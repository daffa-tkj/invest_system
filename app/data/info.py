# app/data/info.py -- profil/fundamental saham dengan cadangan bertingkat (tanpa Streamlit, tanpa cache)
import time

import pandas as pd
import yfinance as yf


def _try(fn):
    try:
        return fn()
    except Exception:
        return None


def _fi(fast, key):
    try:
        v = fast[key]
        return float(v) if v is not None else None
    except Exception:
        return None


def _row(df, *names):
    """Nilai terbaru dari baris laporan keuangan (yfinance: baris = nama akun, kolom = tahun terbaru dulu)."""
    try:
        for n in names:
            if df is not None and n in df.index:
                s = df.loc[n].dropna()
                if len(s):
                    return float(s.iloc[0])
    except Exception:
        pass
    return None


def _fill(t, info):
    """Lengkapi data yang kosong dari fast_info dan laporan keuangan (endpoint Yahoo berbeda dari .info)."""
    info = dict(info)
    full = len(info) >= 15
    fast = _try(lambda: t.fast_info)
    price = info.get("regularMarketPrice") or info.get("currentPrice") or _fi(fast, "last_price")
    mc = info.get("marketCap") or _fi(fast, "market_cap")
    if price and not info.get("regularMarketPrice"):
        info["regularMarketPrice"] = price
    if mc:
        info["marketCap"] = mc
    if not info.get("sharesOutstanding"):
        sh = _fi(fast, "shares")
        if sh:
            info["sharesOutstanding"] = sh

    inc, bs = _try(lambda: t.income_stmt), _try(lambda: t.balance_sheet)
    rev = _row(inc, "Total Revenue", "Operating Revenue")
    ni = _row(inc, "Net Income Common Stockholders", "Net Income")
    eps = _row(inc, "Diluted EPS", "Basic EPS")
    eq = _row(bs, "Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest")
    debt = _row(bs, "Total Debt")
    if not info.get("totalRevenue") and rev:
        info["totalRevenue"] = rev
    if not info.get("netIncomeToCommon") and ni:
        info["netIncomeToCommon"] = ni
    if not info.get("trailingPE") and eps and eps > 0 and price:
        info["trailingPE"] = price / eps
    if not info.get("returnOnEquity") and ni is not None and eq and eq > 0:
        info["returnOnEquity"] = ni / eq
    if info.get("debtToEquity") is None and debt is not None and eq and eq > 0:
        info["debtToEquity"] = debt / eq * 100
    if not info.get("priceToBook") and mc and eq and eq > 0:
        info["priceToBook"] = mc / eq
    if not info.get("dividendRate"):
        div = _try(lambda: t.dividends)
        if div is not None and len(div):
            info["dividendRate"] = float(div[div.index > div.index[-1] - pd.Timedelta(days=365)].sum())
    info["_source"] = "lengkap" if full else "terbatas"
    return info


def load_full_info(symbol):
    """Info saham selengkap mungkin. Return {} jika semua sumber gagal."""
    t = yf.Ticker(symbol)
    info = {}
    for attempt in range(2):
        info = _try(lambda: t.info) or {}
        if len(info) >= 5:
            break
        time.sleep(0.8)
    if len(info) < 5:
        info = _try(lambda: t.get_info()) or info
    if len(info) < 5:
        info = {}
    info = _fill(t, info)
    real = [k for k in info if not k.startswith("_")]
    return info if len(real) >= 3 else {}
