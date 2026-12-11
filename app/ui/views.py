# app/ui/views.py -- dua halaman: ANALISIS (satu saham/emas) dan PEMINDAI (banyak saham)
import math
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from app.core.analysis import analyze_gold, get_institutional_holders
from app.core.horizon import all_signals, apply_risk, longterm_signal, scalping_signal, swing_signal
from app.core.pattern_detector import get_latest_patterns
from app.core.confluence import LAYERS, WEIGHTS, build_confluence, fm_from_row, fundamental_layer
from app.core.radar import flow, summarize
from app.core.scalping import generate_scalping_signal
from app.core.smc import SMCConfig
from app.data.market import (batch_history, fundamentals, get_dividends, get_history, get_info, get_intraday,
                             get_live_price, get_news, refresh_info, resolve_symbol)
from app.data.flow_import import (BROKER_TEMPLATE, ORDERBOOK_TEMPLATE, analyze_broker, analyze_orderbook, parse_broker_csv,
                                   parse_orderbook_csv)
from app.models.forecast import exponential_smoothing
from app.ui import components as ui
from app.utils import config as cfg
from app.utils.currency import format_price, get_currency
from app.utils.symbols import clean, display_code

ss = st.session_state
DEFAULT_WATCH = ["BBCA", "BBRI", "TLKM", "GOLD"]


GROUPS = {"Large cap": cfg.LARGE_CAP_STOCKS, "Mid cap": cfg.MID_CAP_STOCKS, "Small cap": cfg.SMALL_CAP_STOCKS,
          "Perbankan": cfg.BANK_STOCKS, "Energi & tambang": cfg.ENERGY_STOCKS, "Konsumer": cfg.CONSUMER_STOCKS,
          "Properti": cfg.PROPERTY_STOCKS, "Infrastruktur": cfg.INFRA_STOCKS, "Retail": cfg.RETAIL_STOCKS,
          "Otomotif": cfg.AUTOMOTIVE_STOCKS, "Healthcare": cfg.HEALTHCARE_STOCKS, "Teknologi": cfg.TECH_STOCKS,
          "Telekomunikasi": cfg.TELCO_STOCKS, "Dividen (semua)": cfg.DIVIDEN_STOCKS, "Top dividen": cfg.TOP_DIVIDEN,
          "Big cap dividen murah": cfg.CHEAP_BIG_CAPS_DIVIDEN, "Mid cap dividen murah": cfg.CHEAP_MID_CAPS_DIVIDEN,
          "Small cap dividen murah": cfg.CHEAP_SMALL_CAPS_DIVIDEN, "Dividen + bandarmology": cfg.BANDARMOLOGY_DIVIDEN}

BANDAR_CATS = {"Foreign flow uptrend": cfg.FOREIGN_FLOW_UPTREN, "Net foreign 1 bulan": cfg.ONE_MONTH_NET_FOREIGN,
               "Akumulasi besar": cfg.BIG_ACCUMULATIONS, "Bandar akumulasi + uptrend": cfg.BANDAR_ACCUM_UPTREN,
               "Lonjakan frekuensi": cfg.FREQUENCY_SPIKES, "Insider net buy": cfg.INSIDER_NET_BUY,
               "Dividen + bandarmology": cfg.BANDARMOLOGY_DIVIDEN}


def watchlist():
    return st.session_state.setdefault("watch", [("GC=F" if c == "GOLD" else c + ".JK") for c in DEFAULT_WATCH])


def toggle_watch(sym):
    wl = watchlist()
    wl.remove(sym) if sym in wl else wl.append(sym)


def summary_line(sigs):
    buy = [s["title"] for s in sigs if s["action"] == "BUY"]
    sell = [s["title"] for s in sigs if s["action"] == "SELL"]
    if buy and sell:
        return f"<b>Sinyal berbeda tiap gaya:</b> beli di {', '.join(buy)}, jual di {', '.join(sell)}. Pilih sesuai jangka waktu Anda."
    if buy:
        return f"<b>{len(buy)} dari 3 gaya menunjukkan beli:</b> {', '.join(buy)}."
    if sell:
        return f"<b>{len(sell)} dari 3 gaya menunjukkan jual atau hindari:</b> {', '.join(sell)}."
    return "<b>Belum ada sinyal jelas.</b> Tunggu konfirmasi sebelum masuk."


def _big(v):
    if not v:
        return "-"
    for div, suf in ((1e12, "T"), (1e9, "M"), (1e6, "Jt")):
        if v >= div:
            return f"{v / div:,.1f} {suf}"
    return f"{v:,.0f}"


def live_quote(symbol, name, df):
    """Header harga yang menyegarkan dirinya sendiri sesuai interval di sidebar."""
    every = st.session_state.get("refresh_sec", 30) or None

    @st.fragment(run_every=every)
    def _q():
        lp = get_live_price(symbol)
        last, prev = lp if lp else (float(df["Close"].iloc[-1]), float(df["Close"].iloc[-2]))
        now = datetime.now(ZoneInfo("Asia/Jakarta")).strftime("%H:%M:%S")
        ui.quote_header(symbol, name, last, prev, f"Diperbarui {now} WIB · data tertunda")
    _q()


def _line_fig(h=380):
    fig = go.Figure()
    fig.update_layout(height=h, margin=dict(l=0, r=0, t=10, b=0), legend=dict(orientation="h", y=1.08), hovermode="x unified")
    return fig


def _forecast(df, alpha, horizon):
    """Proyeksi + pita dari volatilitas harian. Return (tanggal, nilai, bawah, atas, mape_model, mape_naif)."""
    close = df["Close"].dropna()
    vals = np.array(exponential_smoothing(close, alpha, horizon), dtype=float)
    idx = close.index.tz_localize(None) if close.index.tz is not None else close.index
    dates = pd.bdate_range(idx[-1] + pd.Timedelta(days=1), periods=horizon)
    vol = float(close.pct_change().tail(60).std() or 0)
    band = vals[0] * 0 + float(close.iloc[-1]) * 1.28 * vol * np.sqrt(np.arange(1, horizon + 1))
    mape_m = mape_n = None
    if len(close) > 120:
        train, actual = close.iloc[:-30], close.iloc[-30:].values
        pred = np.array(exponential_smoothing(train, alpha, 30), dtype=float)
        mape_m = float(np.mean(np.abs(pred - actual) / actual) * 100)
        mape_n = float(np.mean(np.abs(float(train.iloc[-1]) - actual) / actual) * 100)
    return dates, vals, vals - band, vals + band, mape_m, mape_n


def _forecast_block(symbol, df, key):
    c1, c2 = st.columns(2)
    horizon = c1.slider("Horizon (hari bursa)", 7, 60, 30, key=f"h_{key}")
    alpha = c2.slider("Kepekaan terhadap harga terbaru", 0.1, 0.9, 0.3, 0.05, key=f"a_{key}",
                      help="Makin besar, proyeksi makin mengikuti pergerakan terakhir.")
    dates, vals, lo, hi, mm, mn = _forecast(df, alpha, horizon)
    close = df["Close"]
    hidx = close.index.tz_localize(None) if close.index.tz is not None else close.index
    fig = _line_fig(400)
    fig.add_trace(go.Scatter(x=hidx[-180:], y=close.iloc[-180:], name="Harga", line=dict(width=2)))
    fig.add_trace(go.Scatter(x=dates, y=hi, line=dict(width=0), showlegend=False, hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=dates, y=lo, fill="tonexty", fillcolor="rgba(18,163,107,.15)", line=dict(width=0), name="Pita volatilitas"))
    fig.add_trace(go.Scatter(x=dates, y=vals, name="Proyeksi", line=dict(dash="dash", color="#12a36b", width=2)))
    st.plotly_chart(fig, width="stretch", config={"displaylogo": False})
    a, b, c = st.columns(3)
    a.metric(f"Proyeksi hari ke-{horizon}", format_price(float(vals[-1]), symbol), f"{(vals[-1] / close.iloc[-1] - 1) * 100:+.1f}%")
    b.metric("Kisaran (±1,28σ)", f"{format_price(float(lo[-1]), symbol)} – {format_price(float(hi[-1]), symbol)}")
    if mm is not None:
        c.metric("Uji 30 hari terakhir (MAPE)", f"{mm:.1f}%", f"naif {mn:.1f}%", delta_color="off",
                 help="Rata-rata selisih proyeksi vs harga sebenarnya pada 30 hari terakhir. 'Naif' = menganggap harga tidak berubah.")
        if mm >= mn:
            st.caption("Pada uji 30 hari terakhir, model ini tidak lebih akurat daripada menganggap harga diam. Anggap proyeksi sebagai gambaran arah tren saja.")


def render_analysis(symbol, df, risk="Moderate"):
    info = get_info(symbol)
    live_quote(symbol, info.get("longName", symbol), df)
    with st.spinner("Menghitung sinyal..."):
        intraday = get_intraday(symbol, "1h")
        sigs = all_signals(symbol, df, intraday, info, risk)
    c_sum, c_star = st.columns([5, 1])
    c_sum.markdown(f'<div class="note">{summary_line(sigs)}</div>', unsafe_allow_html=True)
    inw = symbol in watchlist()
    c_star.button("★ Di watchlist" if inw else "☆ Simpan", key="star", on_click=toggle_watch, args=(symbol,),
                  width="stretch")
    ui.horizon_cards(sigs, symbol)
    st.caption("Kartu di atas adalah rencana trading dari **teknikal murni** (harga, tanpa volume dan tanpa fundamental). "
               "Gabungannya dengan fundamental dan aliran dana ada di bagian Konfluensi.")
    if symbol.endswith(".JK"):
        ui.note("Di bursa Indonesia, sinyal <b>JUAL</b> berarti keluar atau hindari posisi. "
                "Short selling tidak tersedia untuk kebanyakan investor ritel.")

    last = df.tail(252)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Tertinggi 52 mgg", format_price(float(last["High"].max()), symbol))
    c2.metric("Terendah 52 mgg", format_price(float(last["Low"].min()), symbol))
    c3.metric("Volume terakhir", f"{int(df['Volume'].iloc[-1]):,}".replace(",", "."))
    c4.metric("Rata-rata vol. 20 hari", f"{int(df['Volume'].tail(20).mean()):,}".replace(",", "."))

    st.subheader("Grafik harga")
    days = (st.select_slider("Rentang", [60, 120, 180, 365, 500], value=180,
                                                    format_func=lambda d: f"{d} hari"))
    ui.price_chart(df, symbol, days=days, smc=smc_controls())
    pats = get_latest_patterns(df, 5)
    if pats:
        with st.expander("Pola candlestick 5 hari terakhir"):
            for p in pats:
                st.write("• " + p)


def _gold_extras(sym, df):

    st.subheader("Emas vs Dolar AS (DXY)")
    dxy = get_history("DX-Y.NYB", "1y", "1d")
    g = df["Close"].tail(252)
    if dxy is not None:
        gi = g.copy(); gi.index = gi.index.tz_localize(None) if gi.index.tz is not None else gi.index
        di = dxy["Close"].copy(); di.index = di.index.tz_localize(None) if di.index.tz is not None else di.index
        both = pd.concat([gi.rename("Emas"), di.rename("DXY")], axis=1).dropna()
        if len(both) > 30:
            fig = _line_fig(320)
            for col, color in (("Emas", "#d99a0b"), ("DXY", "#4c8bf5")):
                fig.add_trace(go.Scatter(x=both.index, y=both[col] / both[col].iloc[0] * 100, name=col, line=dict(color=color, width=2)))
            fig.update_yaxes(title="Indeks (awal = 100)")
            st.plotly_chart(fig, width="stretch", config={"displaylogo": False})
            corr = both.pct_change().tail(60).corr().iloc[0, 1]
            st.metric("Korelasi harian 60 hari (Emas vs DXY)", f"{corr:+.2f}",
                      "Biasanya negatif: dolar menguat, emas cenderung tertekan" if corr < -0.2 else
                      "Hubungan sedang lemah atau searah", delta_color="off")
    else:
        st.caption("Data DXY tidak tersedia.")

    g_an = analyze_gold()
    if g_an:
        with st.expander("Indikator emas (RSI, MACD, MA50)"):
            c1, c2, c3 = st.columns(3)
            c1.metric("RSI 14", f"{g_an['rsi']:.1f}")
            c2.metric("MACD", f"{g_an['macd']:.2f}")
            c3.metric("MA50", format_price(float(g_an["ma50"]), sym))
            for line in g_an["signals"]:
                st.write(line)


def render_fundamental(sym):
    info = get_info(sym)
    if not info:
        st.warning("Profil dari Yahoo Finance tidak berhasil diambil. Penyebab yang umum: Yahoo sedang membatasi permintaan "
                   "dari server (sering terjadi di hosting cloud), atau kode ini memang tidak punya profil di Yahoo.")
        st.button("Coba lagi", on_click=refresh_info, args=(sym,), key="retry_info")
    else:
        if info.get("_source") == "terbatas":
            ui.note("Profil lengkap dari Yahoo tidak tersedia. Angka di bawah dihitung dari laporan keuangan tahunan, "
                    "sehingga deskripsi perusahaan dan pengurus bisa kosong.")
        st.subheader(info.get("longName", sym))
        st.caption(f"{info.get('sector', '-')} · {info.get('industry', '-')} · {info.get('website', '')}")
        r1 = st.columns(4)
        r1[0].metric("Kapitalisasi", _big(info.get("marketCap")))
        r1[1].metric("PER", f"{info['trailingPE']:.1f}x" if info.get("trailingPE") else "-")
        r1[2].metric("PBV", f"{info['priceToBook']:.2f}x" if info.get("priceToBook") else "-")
        r1[3].metric("ROE", f"{info['returnOnEquity'] * 100:.1f}%" if info.get("returnOnEquity") else "-")
        r2 = st.columns(4)
        r2[0].metric("DER", f"{info['debtToEquity']:.0f}%" if info.get("debtToEquity") is not None else "-")
        r2[1].metric("Beta", f"{info['beta']:.2f}" if info.get("beta") else "-")
        r2[2].metric("Pendapatan", _big(info.get("totalRevenue")))
        r2[3].metric("Laba bersih", _big(info.get("netIncomeToCommon")))
        with st.expander("Tentang perusahaan", expanded=True):
            st.write(info.get("longBusinessSummary") or "Deskripsi perusahaan tidak tersedia dari Yahoo untuk kode ini.")
        offs = info.get("companyOfficers") or []
        if offs:
            with st.expander("Pengurus"):
                st.dataframe(pd.DataFrame([{"Nama": o.get("name"), "Jabatan": o.get("title")} for o in offs[:8]]),
                             hide_index=True, width="stretch")

    st.subheader("Berita terbaru")
    news = get_news(sym)
    if news:
        for title, url, src in news[:10]:
            st.markdown(f"- [{title}]({url})" + (f"  \n  <small>{src}</small>" if src else ""), unsafe_allow_html=True)
    else:
        st.caption("Tidak ada berita yang tersedia untuk kode ini dari Yahoo Finance.")

    div = get_dividends(sym)
    if div is not None:
        st.subheader("Riwayat dividen")
        yearly = div.groupby(div.index.year).sum().tail(10)
        fig = _line_fig(260)
        fig.add_trace(go.Bar(x=yearly.index.astype(str), y=yearly.values, marker_color="#12a36b", name="Dividen per saham"))
        st.plotly_chart(fig, width="stretch", config={"displaylogo": False})

    with st.expander("Pemegang saham institusi"):
        h = get_institutional_holders(sym)
        if h and h["institutional_holders"]:
            st.dataframe(pd.DataFrame(h["institutional_holders"]), hide_index=True, width="stretch")
            ff = h["fund_flow"]
            st.caption(f"Institusi {ff['held_percent_institutions']:.1f}% · Insider {ff['held_percent_insiders']:.1f}%")
        else:
            st.caption("Data pemegang institusi tidak tersedia untuk saham ini.")

    st.subheader("Grup konglomerat")
    own = [g for g in cfg.ALL_KONGLOMERAT_GROUPS if sym in g["stocks"]]
    if own:
        st.success("Saham ini termasuk grup: " + ", ".join(g["name"] for g in own))
    for g in cfg.ALL_KONGLOMERAT_GROUPS:
        with st.expander(g["name"], expanded=g in own):
            st.write(g["desc"])
            st.write("Anggota: " + ", ".join(display_code(x) for x in g["stocks"]))


def render_scalping(sym, risk):
    s1 = apply_risk(scalping_signal(get_intraday(sym, "1h")), risk)
    s4 = apply_risk(scalping_signal(get_intraday(sym, "4h")), risk)
    ui.horizon_cards([dict(s1, title="Scalping 1 Jam"), dict(s4, title="Scalping 4 Jam")], sym)
    if "DATA KURANG" not in (s1["recommendation"], s4["recommendation"]):
        if s1["action"] == s4["action"] and s1["action"] != "WAIT":
            ui.note("<b>Searah:</b> timeframe 1 jam dan 4 jam sama-sama menunjukkan " + ("beli." if s1["action"] == "BUY" else "jual."))
        elif {s1["action"], s4["action"]} == {"BUY", "SELL"}:
            ui.note("<b>Berlawanan:</b> 1 jam dan 4 jam saling bertentangan. Sebaiknya tunggu salah satu menyesuaikan.")

    tf = st.radio("Timeframe grafik", ["1h", "4h"], format_func={"1h": "1 Jam", "4h": "4 Jam"}.get, horizontal=True)
    intr = get_intraday(sym, tf)
    if intr is None or len(intr) < 25:
        st.warning("Data intraday belum cukup. Coba saat bursa buka.")
        return
    raw = generate_scalping_signal(intr)
    if raw:
        a, b, c, d = st.columns(4)
        a.metric("ATR", f"{raw['atr']:.2f}")
        b.metric("Pivot", format_price(raw["pivot"], sym))
        c.metric("Resisten R1", format_price(raw["r1"], sym))
        d.metric("Support S1", format_price(raw["s1"], sym))
        e, f = st.columns(2)
        e.metric("Stoch RSI K / D", f"{raw['stoch_rsi_k']:.0f} / {raw['stoch_rsi_d']:.0f}")
        f.metric("EMA 5 / 10 / 20", f"{raw['ema5']:.1f} / {raw['ema10']:.1f} / {raw['ema20']:.1f}")
    ui.price_chart(intr, sym, days=120, smc=smc_controls())

    with st.expander("Kalkulator ukuran posisi"):
        cur = get_currency(sym)[0]
        c1, c2 = st.columns(2)
        modal = c1.number_input(f"Modal ({cur})", min_value=0.0, value=10_000_000.0 if cur == "IDR" else 1000.0, step=1_000_000.0 if cur == "IDR" else 100.0, key=f"modal_{sym}")
        rsk = c2.number_input("Risiko per transaksi (%)", 0.1, 10.0, 1.0, 0.1, key=f"rsk_{sym}")
        entry = c1.number_input("Harga entri", min_value=0.0, value=float(s1["entry"] or 0), key=f"en_{sym}")
        sl = c2.number_input("Cut loss", min_value=0.0, value=float(s1["stop_loss"] or 0), key=f"sl_{sym}")
        tp = c1.number_input("Target", min_value=0.0, value=float(s1["take_profit"] or 0), key=f"tp_{sym}")
        per_unit = abs(entry - sl)
        if entry > 0 and per_unit > 0 and modal > 0:
            units = modal * rsk / 100 / per_unit
            lot = 100 if sym.endswith(".JK") else 1
            qty = math.floor(units / lot) * lot
            value = qty * entry
            m1, m2, m3 = st.columns(3)
            m1.metric("Jumlah lot" if lot == 100 else "Jumlah unit", f"{qty // lot:,}".replace(",", "."))
            m2.metric("Nilai posisi", format_price(value, sym), f"{value / modal * 100:.0f}% dari modal", delta_color="off")
            m3.metric("Rugi jika kena cut loss", format_price(qty * per_unit, sym))
            if value > modal:
                st.warning("Nilai posisi melebihi modal. Kecilkan risiko atau lebarkan jarak cut loss.")
            if tp > 0:
                st.caption(f"Potensi untung di target: {format_price(qty * abs(tp - entry), sym)} · rasio {abs(tp - entry) / per_unit:.2f} : 1")
        else:
            st.caption("Isi harga entri dan cut loss yang berbeda untuk menghitung ukuran posisi.")


def render_flow(sym):
    st.subheader(f"Radar akumulasi dan distribusi {display_code(sym)}")
    daily = get_history(sym, "2y", "1d")
    flows = [flow(get_intraday(sym, "1h"), "SCALPING"), flow(daily, "SWING"), flow(daily, "LONGTERM")]
    ui.radar_cards(flows)
    ui.note(summarize(flows))
    st.caption("Dihitung dari harga dan volume (CMF, OBV, MFI), bukan data broker. Cari saham lain yang sedang diakumulasi di halaman Radar.")
    render_flow_inputs(sym)

def _fx(name):
    return ss.setdefault(name, {})


def _fx_clear(name, sym):
    _fx(name).pop(sym, None)
    ss[f"upc_{name}_{sym}"] = ss.get(f"upc_{name}_{sym}", 0) + 1   # ganti key uploader agar file lama terhapus


def _stamp():
    return datetime.now(ZoneInfo("Asia/Jakarta")).strftime("%d %b %H:%M WIB")


def render_flow_inputs(sym):
    st.subheader("Data broker dan orderbook (opsional)")
    st.caption("Yahoo Finance tidak menyediakan broker summary maupun orderbook saham Indonesia, dan aplikasi ini tidak mengarang datanya. "
               "Ekspor dari aplikasi sekuritas Anda lalu unggah CSV. Data masuk ke layer Aliran dana di bagian Konfluensi.")
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Broker summary** (harian)")
        up = st.file_uploader("CSV broker summary", type=["csv", "txt"], label_visibility="collapsed",
                              key=f"up_b_{sym}_{ss.get(f'upc_fx_broker_{sym}', 0)}")
        if up is not None:
            df, err = parse_broker_csv(up)
            if err:
                st.error(err)
            else:
                _fx("fx_broker")[sym] = (df, _stamp())
        st.download_button("Unduh contoh format", BROKER_TEMPLATE, "contoh_broker_summary.csv", "text/csv", key=f"dl_b_{sym}")
    with c2:
        st.markdown("**Orderbook** (snapshot)")
        up = st.file_uploader("CSV orderbook", type=["csv", "txt"], label_visibility="collapsed",
                              key=f"up_o_{sym}_{ss.get(f'upc_fx_ob_{sym}', 0)}")
        if up is not None:
            df, err = parse_orderbook_csv(up)
            if err:
                st.error(err)
            else:
                _fx("fx_ob")[sym] = (df, _stamp())
        st.download_button("Unduh contoh format", ORDERBOOK_TEMPLATE, "contoh_orderbook.csv", "text/csv", key=f"dl_o_{sym}")

    if sym in _fx("fx_broker"):
        df, when = _fx("fx_broker")[sym]
        r = analyze_broker(df)
        st.markdown(f"#### Broker summary · diunggah {when}")
        if r:
            m = st.columns(3)
            m[0].metric("Skor broker", f"{r['score']:+d}", help="Selisih konsentrasi 3 pembeli vs 3 penjual terbesar, plus net asing")
            m[1].metric("Net asing", f"{r['foreign_net']:+,.0f}".replace(",", "."))
            m[2].metric("Jumlah broker", len(df))
            t = r["table"].head(10)
            fig = _line_fig(300)
            fig.add_trace(go.Bar(x=t["broker"], y=t["net"], marker_color=["#12a36b" if v > 0 else "#e5484d" for v in t["net"]],
                                 customdata=t["name"], hovertemplate="%{customdata}<br>Net %{y:,.0f}<extra></extra>"))
            fig.update_layout(showlegend=False)
            st.plotly_chart(fig, width="stretch", config={"displaylogo": False})
            for n in r["notes"]:
                st.write("• " + n)
            with st.expander("Tabel lengkap"):
                st.dataframe(r["table"], hide_index=True, width="stretch")
        st.button("Hapus data broker", on_click=_fx_clear, args=("fx_broker", sym), key=f"clr_b_{sym}")
    if sym in _fx("fx_ob"):
        df, when = _fx("fx_ob")[sym]
        r = analyze_orderbook(df)
        st.markdown(f"#### Orderbook · snapshot {when}")
        if r:
            m = st.columns(3)
            m[0].metric("Skor orderbook", f"{r['score']:+d}", help="Imbalance bid vs offer pada 10 level terbaik")
            m[1].metric("Bid / Offer (lot)", f"{r['bid']:,.0f} / {r['offer']:,.0f}".replace(",", "."))
            m[2].metric("Spread", f"{r['spread']:.2f}%")
            for n in r["notes"]:
                st.write("• " + n)
            st.caption("Orderbook berubah tiap detik: snapshot ini cepat usang. Pakai hanya untuk keputusan sesaat (Scalping).")
        st.button("Hapus data orderbook", on_click=_fx_clear, args=("fx_ob", sym), key=f"clr_o_{sym}")


def render_confluence(sym, df):
    info = get_info(sym)
    broker, ob = _fx("fx_broker").get(sym), _fx("fx_ob").get(sym)
    b_res = analyze_broker(broker[0]) if broker else None
    o_res = analyze_orderbook(ob[0]) if ob else None
    with st.spinner("Menghitung konfluensi..."):
        res = build_confluence(sym, df, get_intraday(sym, "1h"), info, b_res, o_res)
    st.caption("Tiga layer dinilai terpisah, **tiap indikator hanya dihitung di satu layer**, lalu digabung dengan bobot sesuai gaya trading. "
               "Selaras = jumlah layer yang searah dengan hasil akhir.")
    ui.confluence_cards(res)
    src = ["volume"] + (["broker summary"] if b_res else []) + (["orderbook"] if o_res else [])
    st.caption(f"Sumber layer Aliran dana: {', '.join(src)}." + ("" if b_res or o_res else " Unggah CSV broker/orderbook di bagian Aliran dana untuk data yang lebih kuat."))

    with st.expander("Pembagian indikator dan bobot (agar tidak tumpang tindih)", expanded=False):
        rows = [{"Layer": L["name"], "Indikator yang dinilai": L["owns"],
                 **{META_TITLE[h]: f"{WEIGHTS[h][k]:.0%}" if WEIGHTS[h][k] else "tidak dipakai" for h in ("SCALPING", "SWING", "LONGTERM")}}
                for k, L in LAYERS.items()]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    with st.expander("Rincian tiap layer"):
        t = st.tabs(["Scalping", "Swing", "Longterm"])
        for tab, r in zip(t, res):
            with tab:
                for k in ("FUNDAMENTAL", "TECHNICAL", "FLOW"):
                    l = r["layers"][k]
                    st.markdown(f"**{l['name']}**: {l['label']}" + (f" ({l['score']:+d})" if l["ok"] else ""))
                    for n in l["notes"]:
                        st.write("• " + n)


META_TITLE = {"SCALPING": "Bobot Scalping", "SWING": "Bobot Swing", "LONGTERM": "Bobot Longterm"}


def smc_controls():
    """Panel pengaturan Smart Money Concepts (LuxAlgo). Return SMCConfig, atau None jika dimatikan."""
    with st.expander("Smart Money Concepts (LuxAlgo): struktur, order block, FVG"):
        if not st.toggle("Tampilkan overlay SMC di grafik", value=True, key="smc_on"):
            return None
        F = ["All", "BOS", "CHoCH"]
        t1, t2, t3, t4, t5 = st.tabs(["Struktur", "Order Block", "EQH/EQL & FVG", "Level & zona", "Tampilan"])
        with t1:
            a, b = st.columns(2)
            internal = a.checkbox("Struktur internal", True, key="smc_int")
            ibull = a.selectbox("Internal bullish", F, key="smc_ibull")
            ibear = a.selectbox("Internal bearish", F, key="smc_ibear")
            conf = a.checkbox("Filter konfluensi internal", False, key="smc_conf", help="Menyaring breakout internal yang tidak signifikan.")
            swing = b.checkbox("Struktur swing", True, key="smc_sw")
            sbull = b.selectbox("Swing bullish", F, key="smc_sbull")
            sbear = b.selectbox("Swing bearish", F, key="smc_sbear")
            c1, c2 = st.columns(2)
            pts = c1.checkbox("Titik swing (HH, HL, LH, LL)", False, key="smc_pts")
            length = c2.slider("Panjang swing (bar)", 10, 100, 50, key="smc_len", help="Makin besar, makin sedikit swing tetapi lebih signifikan.")
            hl = st.checkbox("Strong/Weak High & Low", True, key="smc_hl")
        with t2:
            a, b = st.columns(2)
            iob = a.checkbox("Order block internal", True, key="smc_iob")
            iobn = a.slider("Jumlah OB internal", 1, 20, 5, key="smc_iobn")
            sob = b.checkbox("Order block swing", False, key="smc_sob")
            sobn = b.slider("Jumlah OB swing", 1, 20, 5, key="smc_sobn")
            flt = a.selectbox("Filter OB volatil", ["Atr", "Cumulative Mean Range"], key="smc_obf",
                              help="Gunakan Cumulative Mean Range bila datanya sedikit.")
            mit = b.selectbox("Mitigasi OB memakai", ["High/Low", "Close"], key="smc_obm")
        with t3:
            a, b = st.columns(2)
            eq = a.checkbox("Equal High/Low (EQH/EQL)", True, key="smc_eq")
            eql = a.slider("Konfirmasi (bar)", 1, 10, 3, key="smc_eql")
            eqt = a.slider("Ambang", 0.0, 0.5, 0.1, 0.1, key="smc_eqt", help="Makin kecil, makin sedikit tetapi makin presisi.")
            fvg = b.checkbox("Fair Value Gap", False, key="smc_fvg")
            fauto = b.checkbox("Ambang otomatis", True, key="smc_fauto")
            fext = b.slider("Perpanjang FVG (bar)", 0, 10, 1, key="smc_fext")
        with t4:
            a, b, c = st.columns(3)
            dly = a.checkbox("High/Low hari sebelumnya", False, key="smc_d")
            wkl = b.checkbox("High/Low pekan sebelumnya", False, key="smc_w")
            mth = c.checkbox("High/Low bulan sebelumnya", False, key="smc_m")
            zones = st.checkbox("Zona Premium / Equilibrium / Discount", False, key="smc_zone")
        with t5:
            a, b = st.columns(2)
            mode = a.radio("Mode", ["Historical", "Present"], horizontal=True, key="smc_mode",
                           help="Historical menampilkan semua struktur, Present hanya yang terbaru.")
            style = b.radio("Gaya warna", ["Colored", "Monochrome"], horizontal=True, key="smc_style")
            cc = st.checkbox("Warnai candle sesuai tren struktur", False, key="smc_cc")
        with st.expander("Cara membaca"):
            st.markdown("- **BOS** (Break of Structure): harga menembus swing sebelumnya searah tren, tren berlanjut.\n"
                        "- **CHoCH** (Change of Character): tembusan berlawanan arah tren, tanda awal pembalikan.\n"
                        "- **Order Block**: area candle terakhir sebelum pergerakan kuat. Dianggap zona minat institusi sampai tertembus.\n"
                        "- **EQH/EQL**: dua puncak/lembah hampir sama tinggi, sering menjadi target likuiditas.\n"
                        "- **FVG**: celah harga tanpa tumpang tindih antar candle, sering terisi kembali.\n"
                        "- **Premium/Discount**: bagian atas atau bawah rentang swing. Beli di discount, hati-hati di premium.")
        st.caption("Port Python dari 'Smart Money Concepts' © LuxAlgo, lisensi CC BY-NC-SA 4.0: hanya non-komersial, wajib atribusi, bagikan dengan lisensi sama.")
    return SMCConfig(mode=mode, style=style, color_candles=cc, show_internal=internal, internal_bull=ibull, internal_bear=ibear,
                     confluence=conf, show_structure=swing, swing_bull=sbull, swing_bear=sbear, show_swing_points=pts,
                     swings_length=length, show_hl=hl, show_internal_ob=iob, internal_ob_n=iobn, show_swing_ob=sob, swing_ob_n=sobn,
                     ob_filter=flt, ob_mitigation=mit, show_eq=eq, eq_len=eql, eq_thr=eqt, show_fvg=fvg, fvg_auto=fauto,
                     fvg_extend=fext, show_daily=dly, show_weekly=wkl, show_monthly=mth, show_zones=zones)


def render_summary(sym, df, risk):
    render_analysis(sym, df, risk)
    if sym == "GC=F":
        _gold_extras(sym, df)
    with st.expander("Proyeksi tren"):
        ui.note("Ini ekstrapolasi tren (exponential smoothing), bukan prediksi pasti. Pita dihitung dari volatilitas 60 hari terakhir.")
        _forecast_block(sym, df, "main")


SECTIONS = ["Ringkasan", "Konfluensi", "Scalping", "Fundamental & berita", "Aliran dana"]


def render_analysis_page(sym, df, risk):
    sec = st.pills("Bagian", SECTIONS, key="sec", default="Ringkasan", label_visibility="collapsed") or "Ringkasan"
    if sec == "Ringkasan":
        render_summary(sym, df, risk)
    elif sec == "Konfluensi":
        render_confluence(sym, df)
    elif sec == "Scalping":
        render_scalping(sym, risk)
    elif sec == "Fundamental & berita":
        render_fundamental(sym)
    else:
        render_flow(sym)


# ============================ PEMINDAI ============================
def _wl_add():
    code = st.session_state.get("wl_add", "")
    if clean(code):
        sym, _ = resolve_symbol(code)
        if sym and sym not in watchlist():
            watchlist().append(sym)
        elif not sym:
            st.session_state["wl_msg"] = True
    st.session_state["wl_add"] = ""


def _wl_remove():
    for s in st.session_state.get("wl_rm", []):
        if s in watchlist():
            watchlist().remove(s)
    st.session_state["wl_rm"] = []


def open_detail(sym, sec="Ringkasan"):
    ss["q"] = display_code(sym)
    ss["nav"] = "🔎 Analisis"
    ss["sec"] = sec


_ICON = {"BUY": "▲ ", "SELL": "▼ ", "WAIT": "• "}
FILTERS = {"Semua": lambda r: True,
           "Beli di Swing": lambda r: r["_act"][0] == "BUY", "Beli di Scalping": lambda r: r["_act"][1] == "BUY",
           "Beli di Longterm": lambda r: r["_act"][2] == "BUY",
           "Beli di 2 gaya atau lebih": lambda r: sum(a == "BUY" for a in r["_act"]) >= 2,
           "Jual atau hindari": lambda r: "SELL" in r["_act"]}
SORTS = {"Skor Swing": "_sw", "Skor Scalping": "_sc", "Skor Longterm": "_lt", "Skor fundamental": "Fundamental",
         "Dividen %": "Dividen %", "Lonjakan volume": "Vol x", "Perubahan hari ini": "Hari ini %"}


def all_groups(include_all=False):
    g = {"⭐ Watchlist saya": watchlist(), **GROUPS, **{f"Bandarmology: {k}": v for k, v in BANDAR_CATS.items()}}
    if include_all:
        g["Semua saham di config (±170, lebih lambat)"] = list(dict.fromkeys(cfg.ALL_STOCKS))
    return g


def manage_watchlist():
    with st.expander("Kelola watchlist"):
        st.text_input("Tambah saham", key="wl_add", on_change=_wl_add, placeholder="Ketik kode lalu Enter, mis. ANTM")
        if st.session_state.pop("wl_msg", None):
            st.warning("Kode tidak ditemukan. Periksa ejaan.")
        st.multiselect("Hapus dari watchlist", watchlist(), key="wl_rm", format_func=display_code)
        st.button("Hapus yang dipilih", on_click=_wl_remove)


def _scan_rows(syms, risk, with_fund):
    daily = batch_history(syms, "2y", "1d")
    intra = batch_history(syms, "1mo", "1h")
    fund = {}
    if with_fund:
        raw = fundamentals(syms)
        if not raw.empty:
            for rec in raw.to_dict("records"):
                lay = fundamental_layer(fm_from_row(rec))
                fund[rec["symbol"]] = (lay["score"] if lay["ok"] else None, rec.get("dividend_yield"))
    rows = []
    for s in syms:
        d = daily.get(s)
        if d is None:
            continue
        try:
            sw = apply_risk(swing_signal(d, s), risk)
            sc = apply_risk(scalping_signal(intra.get(s)), risk)
            lt = apply_risk(longterm_signal(d), risk)
        except Exception:
            continue
        close, vol = d["Close"], d["Volume"]
        surge = float(vol.tail(5).mean() / vol.tail(25).mean()) if vol.tail(25).mean() else 1.0
        f = fund.get(s, (None, None))
        rows.append({"sym": s, "Kode": display_code(s), "Harga": float(close.iloc[-1]),
                     "Hari ini %": float(close.iloc[-1] / close.iloc[-2] - 1) * 100,
                     "Swing": _ICON[sw["action"]] + sw["recommendation"], "Scalping": _ICON[sc["action"]] + sc["recommendation"],
                     "Longterm": _ICON[lt["action"]] + lt["recommendation"], "Fundamental": f[0], "Dividen %": f[1],
                     "Vol x": surge, "_sw": sw["score"], "_sc": sc["score"], "_lt": lt["score"],
                     "_act": (sw["action"], sc["action"], lt["action"])})
    return rows


def render_scanner(risk):
    groups = all_groups()
    c1, c2 = st.columns([3, 2])
    grp = c1.selectbox("Kelompok saham", list(groups), key="scan_grp")
    with_fund = c2.checkbox("Sertakan fundamental dan dividen", key="scan_fund", value=True,
                            help="Lebih akurat untuk Longterm dan dividen, tetapi 10-30 detik lebih lambat.")
    if grp.startswith("⭐"):
        manage_watchlist()
    if st.button("Pindai sekarang", type="primary", width="stretch"):
        ss["scan_on"] = True
    if not ss.get("scan_on"):
        st.caption("Satu tabel berisi sinyal Swing, Scalping, Longterm, skor fundamental, dividen, dan aliran dana. "
                   "Pemindaian 30-60 saham butuh sekitar 10-40 detik, hasil disimpan sementara.")
        return
    syms = tuple(dict.fromkeys(groups[grp]))
    if not syms:
        st.info("Kelompok ini kosong. Tambahkan saham lewat Kelola watchlist.")
        return
    with st.spinner(f"Memindai {len(syms)} saham..."):
        rows = _scan_rows(syms, risk, with_fund)
    if not rows:
        st.warning("Tidak ada data yang bisa dihitung saat ini. Coba lagi saat bursa buka.")
        return
    f1, f2 = st.columns(2)
    flt = f1.selectbox("Tampilkan", list(FILTERS))
    srt = f2.selectbox("Urutkan", list(SORTS))
    shown = [r for r in rows if FILTERS[flt](r)]
    key = SORTS[srt]
    shown.sort(key=lambda r: (r[key] is None, -(r[key] or 0)))
    if not shown:
        st.info("Tidak ada saham yang cocok dengan filter ini.")
        return
    out = pd.DataFrame(shown).drop(columns=[c for c in ("sym", "_sw", "_sc", "_lt", "_act") if c in shown[0]])
    if not with_fund:
        out = out.drop(columns=["Fundamental", "Dividen %"])
    cfgc = {"Harga": st.column_config.NumberColumn(format="%.2f"), "Hari ini %": st.column_config.NumberColumn(format="%+.2f%%"),
            "Vol x": st.column_config.NumberColumn(format="%.2fx", help="Volume 5 hari terakhir dibanding rata-rata 25 hari"),
            "Dividen %": st.column_config.NumberColumn(format="%.2f"),
            "Fundamental": st.column_config.NumberColumn(format="%+.0f", help="Skor layer Fundamental (-100 sampai +100), sama dengan di Konfluensi")}
    st.dataframe(out, hide_index=True, width="stretch", column_config=cfgc)
    st.caption(f"{len(shown)} dari {len(rows)} saham. ▲ beli · ▼ jual atau hindari · • tunggu. "
               "Longterm di pemindai memakai teknikal; fundamental ditampilkan terpisah. Untuk akumulasi dan distribusi, gunakan halaman Radar.")
    o1, o2 = st.columns([3, 1])
    pick = o1.selectbox("Buka detail", [r["sym"] for r in shown], format_func=display_code, label_visibility="collapsed")
    o2.button("Buka analisis", on_click=open_detail, args=(pick,), width="stretch")


# ============================ RADAR AKUMULASI / DISTRIBUSI ============================
STYLE_KEY = {"Scalping": "SCALPING", "Swing": "SWING", "Longterm": "LONGTERM"}
_TAG = {"ACC": "▲ ", "DIST": "▼ ", "NEUTRAL": "• ", "NONE": ""}


def _tag(f):
    return "-" if not f["ok"] else f"{_TAG[f['direction']]}{f['label'].title()} {f['score']:+d}"


def _radar_rows(syms):
    daily = batch_history(syms, "2y", "1d")
    intra = batch_history(syms, "1mo", "1h")
    rows = []
    for s in syms:
        d = daily.get(s)
        if d is None:
            continue
        try:
            fl = {"SCALPING": flow(intra.get(s), "SCALPING"), "SWING": flow(d, "SWING"), "LONGTERM": flow(d, "LONGTERM")}
        except Exception:
            continue
        rows.append({"sym": s, "fl": fl, "price": float(d["Close"].iloc[-1]),
                     "chg": float(d["Close"].iloc[-1] / d["Close"].iloc[-2] - 1) * 100})
    return rows


def _pick(rows, sign, thr, styles, aligned, hidden):
    want = "ACC" if sign > 0 else "DIST"
    out = []
    for r in rows:
        if hidden:   # harga berlawanan arah dengan aliran uang: kekuatan diukur dari |CMF|
            hits = [h for h in styles if r["fl"][h]["ok"] and r["fl"][h]["div_dir"] == want]
            strength = {h: abs(r["fl"][h]["cmf"]) * 100 for h in hits}
        else:
            hits = [h for h in styles if r["fl"][h]["ok"] and sign * r["fl"][h]["score"] >= thr]
            strength = {h: sign * r["fl"][h]["score"] for h in hits}
        if len(hits) < (2 if aligned else 1):
            continue
        best = max(hits, key=lambda h: strength[h])
        out.append((strength[best], r, best))
    out.sort(key=lambda x: -x[0])
    return out


def _radar_table(items):
    rows = []
    for strength, r, best in items:
        fl = r["fl"]
        rows.append({"Kode": display_code(r["sym"]), "Harga": r["price"], "Hari ini %": r["chg"],
                     "Scalping": _tag(fl["SCALPING"]), "Swing": _tag(fl["SWING"]), "Longterm": _tag(fl["LONGTERM"]),
                     "Terkuat": PROFILE_TITLE[best], "Catatan": fl[best]["headline"]})
    return pd.DataFrame(rows)


PROFILE_TITLE = {"SCALPING": "Scalping", "SWING": "Swing", "LONGTERM": "Longterm"}


def render_radar():
    st.caption("Radar menangkap saham yang sedang diakumulasi (tekanan beli) atau didistribusi (tekanan jual) di tiga gaya trading, "
               "dihitung dari harga dan volume (CMF, OBV, MFI). Ini estimasi, bukan data broker.")
    groups = all_groups(include_all=True)
    c1, c2 = st.columns([3, 2])
    grp = c1.selectbox("Kelompok saham", list(groups), key="rd_grp")
    styles = c2.multiselect("Gaya yang dipantau", list(STYLE_KEY), default=list(STYLE_KEY), key="rd_styles")
    d1, d2 = st.columns([2, 3])
    direction = d1.radio("Arah", ["Akumulasi", "Distribusi", "Keduanya"], horizontal=True, key="rd_dir")
    thr = d2.slider("Kekuatan minimal", 15, 70, 25, 5, key="rd_thr", help="25 = akumulasi/distribusi, 50 = kuat")
    e1, e2 = st.columns(2)
    aligned = e1.checkbox("Selaras di 2 gaya atau lebih", key="rd_al", help="Sinyal lebih kuat jika beberapa jangka waktu searah.")
    hidden = e2.checkbox("Hanya sinyal tersembunyi", key="rd_div", help="Harga turun tetapi uang masuk (akumulasi tersembunyi), atau harga naik tetapi uang keluar (distribusi terselubung). Mengabaikan kekuatan minimal.")
    if grp.startswith("⭐"):
        manage_watchlist()
    if not styles:
        st.info("Pilih minimal satu gaya trading.")
        return
    if st.button("Jalankan radar", type="primary", width="stretch"):
        ss["rd_on"] = True
    if not ss.get("rd_on"):
        st.caption("Memindai 30-60 saham butuh sekitar 10-40 detik. Kelompok terbesar (±170 saham) bisa 1-2 menit.")
        return
    syms = tuple(dict.fromkeys(groups[grp]))
    if not syms:
        st.info("Kelompok ini kosong. Tambahkan saham lewat Kelola watchlist.")
        return
    with st.spinner(f"Memindai {len(syms)} saham..."):
        rows = _radar_rows(syms)
    if not rows:
        st.warning("Tidak ada data yang bisa dihitung saat ini. Coba lagi saat bursa buka.")
        return

    keys = [STYLE_KEY[x] for x in styles]
    m = st.columns(len(keys))
    for col, k in zip(m, keys):
        acc = sum(1 for r in rows if r["fl"][k]["ok"] and r["fl"][k]["score"] >= thr)
        dis = sum(1 for r in rows if r["fl"][k]["ok"] and r["fl"][k]["score"] <= -thr)
        col.metric(PROFILE_TITLE[k], f"{acc} ▲  /  {dis} ▼", f"dari {len(rows)} saham", delta_color="off")

    cfgc = {"Harga": st.column_config.NumberColumn(format="%.2f"), "Hari ini %": st.column_config.NumberColumn(format="%+.2f%%")}
    shown = []
    for title, sign, want in (("🟢 Sedang diakumulasi", 1, "Akumulasi"), ("🔴 Sedang didistribusi", -1, "Distribusi")):
        if direction not in (want, "Keduanya"):
            continue
        items = _pick(rows, sign, thr, keys, aligned, hidden)
        st.subheader(f"{title} ({len(items)})")
        if items:
            st.dataframe(_radar_table(items), hide_index=True, width="stretch", column_config=cfgc)
            shown += [r["sym"] for _, r, _ in items]
        else:
            st.caption("Tidak ada saham yang memenuhi filter ini. Coba turunkan kekuatan minimal atau matikan filter tambahan.")

    with st.expander("Peta aliran dana: Swing × Longterm"):
        pts = [r for r in rows if r["fl"]["SWING"]["ok"] and r["fl"]["LONGTERM"]["ok"]]
        if pts:
            top = sorted(pts, key=lambda r: -(abs(r["fl"]["SWING"]["score"]) + abs(r["fl"]["LONGTERM"]["score"])))[:40]
            fig = go.Figure(go.Scatter(
                x=[r["fl"]["SWING"]["score"] for r in top], y=[r["fl"]["LONGTERM"]["score"] for r in top], mode="markers+text",
                text=[display_code(r["sym"]) for r in top], textposition="top center",
                marker=dict(size=11, color=[r["fl"]["SCALPING"]["score"] if r["fl"]["SCALPING"]["ok"] else 0 for r in top],
                            colorscale="RdYlGn", cmin=-100, cmax=100, colorbar=dict(title="Scalping"))))
            fig.add_hline(y=0, line_color="rgba(127,127,127,.5)"); fig.add_vline(x=0, line_color="rgba(127,127,127,.5)")
            fig.update_layout(height=430, margin=dict(l=0, r=0, t=10, b=0), xaxis_title="Swing (← distribusi · akumulasi →)",
                              yaxis_title="Longterm (← distribusi · akumulasi →)")
            st.plotly_chart(fig, width="stretch", config={"displaylogo": False})
            st.caption("Kanan-atas: akumulasi di jangka menengah dan panjang. Kiri-bawah: distribusi di keduanya. Warna titik = Scalping.")

    if shown:
        o1, o2 = st.columns([3, 1])
        pick = o1.selectbox("Buka detail", list(dict.fromkeys(shown)), format_func=display_code, label_visibility="collapsed", key="rd_open")
        o2.button("Buka radar saham", on_click=open_detail, args=(pick, "Aliran dana"), width="stretch")
