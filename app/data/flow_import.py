# app/data/flow_import.py -- impor data broker summary & orderbook dari CSV (tanpa API berbayar), lalu analisis.
# Data ini harus diekspor sendiri dari aplikasi broker/sekuritas Anda. Aplikasi tidak mengarang datanya.
import io
import re

import pandas as pd

from app.utils.broker_codes import get_broker_info

BROKER_TEMPLATE = "Broker,BuyVolume,SellVolume\nAK,1200000,800000\nBK,900000,1100000\nYP,700000,300000\nCC,500000,650000\nXL,400000,450000\n"
ORDERBOOK_TEMPLATE = "Side,Price,Lot\nBid,9800,1500\nBid,9775,900\nBid,9750,4200\nOffer,9825,800\nOffer,9850,1100\nOffer,9875,600\n"

_ALIAS = {
    "broker": {"broker", "brokercode", "kode", "kodebroker", "code", "firm"},
    "buy": {"buyvolume", "bvol", "buyvol", "buy", "beli", "blot", "buylot", "buylots", "volumebeli", "bvolume", "buyqty"},
    "sell": {"sellvolume", "svol", "sellvol", "sell", "jual", "slot", "selllot", "selllots", "volumejual", "svolume", "sellqty"},
    "net": {"net", "netvolume", "netvol", "netlot"},
    "side": {"side", "sisi", "type", "jenis"},
    "price": {"price", "harga", "prc"},
    "lot": {"lot", "lots", "volume", "vol", "qty", "size", "jumlah"},
}
_SIDE = {"bid": "bid", "b": "bid", "buy": "bid", "beli": "bid", "offer": "offer", "ask": "offer", "o": "offer", "a": "offer",
         "sell": "offer", "jual": "offer", "offr": "offer"}


def _clip(x, lo=-1.0, hi=1.0):
    return float(max(lo, min(hi, x)))


def _num(v):
    """'1.234.567' / '1,234,567' / '1.234,5' / 1500 -> float."""
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^0-9,.\-]", "", str(v))
    if not s or s in "-.,":
        return float("nan")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+", s) else s.replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return float("nan")


def _read(source):
    raw = source.read() if hasattr(source, "read") else source
    text = raw.decode("utf-8-sig", errors="ignore") if isinstance(raw, bytes) else str(raw)
    df = pd.read_csv(io.StringIO(text), sep=None, engine="python", dtype=str)
    df.columns = [re.sub(r"[^a-z0-9]", "", str(c).lower()) for c in df.columns]
    pick = {}
    for key, names in _ALIAS.items():
        for c in df.columns:
            if c in names and key not in pick:
                pick[key] = c
    return df, pick


def parse_broker_csv(source):
    """Kolom wajib: Broker + (BuyVolume & SellVolume) atau Net. Return (DataFrame[broker,buy,sell,net], pesan_error)."""
    try:
        df, p = _read(source)
    except Exception as e:
        return None, f"File tidak bisa dibaca: {e}"
    if "broker" not in p:
        return None, "Kolom kode broker tidak ditemukan (nama kolom yang dikenali: Broker, Kode, BrokerCode)."
    out = pd.DataFrame({"broker": df[p["broker"]].astype(str).str.strip().str.upper()})
    if "buy" in p and "sell" in p:
        out["buy"], out["sell"] = df[p["buy"]].map(_num), df[p["sell"]].map(_num)
    elif "net" in p:
        n = df[p["net"]].map(_num)
        out["buy"], out["sell"] = n.clip(lower=0), (-n).clip(lower=0)
    else:
        return None, "Butuh kolom BuyVolume dan SellVolume (atau Net)."
    out = out.dropna()
    out = out[out["broker"].str.fullmatch(r"[A-Z]{2}")].groupby("broker", as_index=False).sum()
    if len(out) < 3:
        return None, "Data broker terlalu sedikit (minimal 3 broker dengan kode 2 huruf)."
    out["net"] = out["buy"] - out["sell"]
    return out, None


def analyze_broker(df):
    d = df.copy()
    d["type"] = d["broker"].map(lambda c: get_broker_info(c)["type"])
    d["name"] = d["broker"].map(lambda c: get_broker_info(c)["name"])
    total = float(max(d["buy"].sum(), d["sell"].sum()))
    if total <= 0:
        return None
    buyers = d[d["net"] > 0].nlargest(3, "net")
    sellers = d[d["net"] < 0].nsmallest(3, "net")
    top_buy, top_sell = float(buyers["net"].sum()), float(-sellers["net"].sum())
    ratio = (top_buy - top_sell) / total
    fnet = float(d.loc[d["type"] == "FOREIGN", "net"].sum())
    score = round(_clip(0.7 * _clip(ratio / 0.10) + 0.3 * _clip(fnet / total / 0.10)) * 100)
    notes = [f"3 broker pembeli bersih teratas: {', '.join(buyers['broker']) or '-'} ({top_buy:,.0f})",
             f"3 broker penjual bersih teratas: {', '.join(sellers['broker']) or '-'} ({top_sell:,.0f})",
             f"Net asing {fnet:+,.0f} ({fnet / total * 100:+.1f}% dari volume)",
             f"Selisih konsentrasi (top-3 beli minus top-3 jual): {ratio * 100:+.1f}% dari volume"]
    return {"score": score, "ratio": ratio, "foreign_net": fnet, "total": total, "notes": notes,
            "table": d.sort_values("net", ascending=False)[["broker", "name", "type", "buy", "sell", "net"]]}


def parse_orderbook_csv(source):
    """Kolom: Side (Bid/Offer), Price, Lot. Return (DataFrame[side,price,lot], pesan_error)."""
    try:
        df, p = _read(source)
    except Exception as e:
        return None, f"File tidak bisa dibaca: {e}"
    if not {"side", "price", "lot"} <= set(p):
        return None, "Butuh kolom Side (Bid/Offer), Price, dan Lot."
    out = pd.DataFrame({"side": df[p["side"]].astype(str).str.strip().str.lower().map(_SIDE),
                        "price": df[p["price"]].map(_num), "lot": df[p["lot"]].map(_num)}).dropna()
    out = out[(out["price"] > 0) & (out["lot"] > 0)]
    if out["side"].nunique() < 2:
        return None, "Orderbook harus memuat sisi Bid dan Offer."
    return out, None


def analyze_orderbook(df, levels=10):
    bids = df[df["side"] == "bid"].nlargest(levels, "price")
    offers = df[df["side"] == "offer"].nsmallest(levels, "price")
    if bids.empty or offers.empty:
        return None
    b, o = float(bids["lot"].sum()), float(offers["lot"].sum())
    imb = (b - o) / (b + o)
    walls = []
    for name, side in (("Bid", bids), ("Offer", offers)):
        med = side["lot"].median()
        walls += [(name, float(r.price), float(r.lot)) for r in side.itertuples() if len(side) >= 3 and r.lot > 3 * med]
    spread = (offers["price"].min() - bids["price"].max()) / bids["price"].max() * 100
    notes = [f"Total bid {b:,.0f} lot vs offer {o:,.0f} lot ({levels} level terbaik): imbalance {imb * 100:+.0f}%",
             f"Spread {spread:.2f}%"] + [f"Tembok {n} di {p:,.0f}: {l:,.0f} lot" for n, p, l in walls]
    return {"score": round(_clip(imb / 0.4) * 100), "imbalance": imb, "bid": b, "offer": o, "spread": spread, "walls": walls, "notes": notes}
