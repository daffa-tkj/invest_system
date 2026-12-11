# app/data/market.py -- semua pengambilan data pasar + cache
import time

import pandas as pd
import streamlit as st
import yfinance as yf
from app.utils.symbols import candidates


@st.cache_data(ttl=300, show_spinner=False)
def _history_cached(symbol, period, interval):
    # Error SENGAJA dilempar (bukan ditangkap) supaya kegagalan sesaat dari Yahoo tidak tersimpan di cache.
    df = yf.Ticker(symbol).history(period=period, interval=interval)
    return df if df is not None and not df.empty else None


def get_history(symbol, period="2y", interval="1d"):
    try:
        return _history_cached(symbol, period, interval)
    except Exception:
        return None


def resolve_symbol(query):
    """Cari simbol valid dari input bebas (tanpa .JK). Return (symbol, df_harian)."""
    for sym in candidates(query):
        df = get_history(sym, "2y", "1d")
        if df is not None and len(df) > 5:
            return sym, df
    return None, None


_FAIL = {}   # simbol -> waktu gagal terakhir (jeda 60 detik agar Yahoo tidak dibanjiri permintaan ulang)


@st.cache_data(ttl=3600, show_spinner=False)
def _info_cached(symbol):
    from app.data.info import load_full_info
    info = load_full_info(symbol)
    if not info:
        raise ValueError("info kosong")   # tidak di-cache
    return info


def get_info(symbol):
    if time.time() - _FAIL.get(symbol, 0) < 60:
        return {}
    try:
        return _info_cached(symbol)
    except Exception:
        _FAIL[symbol] = time.time()
        return {}


def refresh_info(symbol):
    """Dipakai tombol 'Coba lagi'."""
    _FAIL.pop(symbol, None)
    _info_cached.clear()


def get_intraday(symbol, timeframe="1h"):
    """Data intraday untuk scalping. timeframe: '1h' atau '4h'."""
    df = get_history(symbol, "1mo", "1h")
    if df is None:
        return None
    if timeframe == "4h":
        df = df.resample("4h").agg({"Open": "first", "High": "max", "Low": "min",
                                    "Close": "last", "Volume": "sum"}).dropna()
    return df


@st.cache_data(ttl=600, show_spinner=False)
def _batch_cached(symbols, period, interval):
    raw = yf.download(list(symbols), period=period, interval=interval,
                      group_by="ticker", threads=True, progress=False, auto_adjust=False)
    out = {}
    for s in symbols:
        try:
            d = raw[s] if isinstance(raw.columns, pd.MultiIndex) else raw
            d = d.dropna(subset=["Close"])
            if len(d) > 20:
                out[s] = d
        except Exception:
            continue
    if not out:
        raise ValueError("tidak ada data")   # hasil kosong tidak di-cache
    return out


def batch_history(symbols, period="1y", interval="1d"):
    """Unduh banyak saham sekaligus untuk pemindai dan radar."""
    try:
        return _batch_cached(tuple(symbols), period, interval)
    except Exception:
        return {}


@st.cache_data(ttl=15, show_spinner=False)
def get_live_price(symbol):
    """(harga terakhir, penutupan sebelumnya). Tertunda sesuai kebijakan Yahoo (IDX sekitar 10-15 menit)."""
    try:
        fi = yf.Ticker(symbol).fast_info
        return float(fi["last_price"]), float(fi["previous_close"])
    except Exception:
        return None


@st.cache_data(ttl=3600, show_spinner=False)
def _fund_cached(symbols):
    from concurrent.futures import ThreadPoolExecutor
    from app.data.fetcher import get_fundamental
    with ThreadPoolExecutor(8) as ex:
        rows = [r for r in ex.map(get_fundamental, symbols) if r]
    if not rows:
        raise ValueError("kosong")
    return pd.DataFrame(rows)


def fundamentals(symbols):
    """Data fundamental banyak saham sekaligus (paralel)."""
    try:
        return _fund_cached(tuple(symbols))
    except Exception:
        return pd.DataFrame()


@st.cache_data(ttl=600, show_spinner=False)
def _news_cached(symbol):
    out = []
    for n in (yf.Ticker(symbol).news or [])[:12]:
        c = n.get("content", n)
        url = (c.get("canonicalUrl") or {}).get("url") or c.get("link") or n.get("link")
        src = (c.get("provider") or {}).get("displayName") or c.get("publisher") or ""
        title = c.get("title")
        if title and url:
            out.append((title, url, src))
    return out


def get_news(symbol):
    """Berita terbaru: list of (judul, url, sumber). Mendukung format lama dan baru yfinance."""
    try:
        return _news_cached(symbol)
    except Exception:
        return []


@st.cache_data(ttl=3600, show_spinner=False)
def _div_cached(symbol):
    d = yf.Ticker(symbol).dividends
    return d if d is not None and not d.empty else None


def get_dividends(symbol):
    try:
        return _div_cached(symbol)
    except Exception:
        return None
