"""NSE/Yahoo se latest FII/DII data laakar data.json mein jodta hai."""
import csv, datetime as dt, io, json, pathlib, sys, time
import pandas as pd
import requests

OUT = pathlib.Path(__file__).with_name("data.json")
S = requests.Session()
S.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
})


def get(*urls):
    errors = []
    for attempt in range(3):
        for url in urls:
            try:
                r = S.get(url, timeout=30)
                if r.ok and r.content:
                    return r
                errors.append(f"{r.status_code} {url}")
            except requests.RequestException as e:
                errors.append(f"{type(e).__name__} {url}")
        time.sleep(5 * (attempt + 1))
    raise RuntimeError("Download fail: " + "; ".join(errors[-len(urls):]))


def num(x):
    return float(str(x).replace(",", "").strip())


def cash():
    """Returns (date, fii_net, dii_net)."""
    base = ["https://www.nseindia.in/api/fiidiiTradeReact",
            "https://www.nseindia.com/api/fiidiiTradeReact"]
    try:
        rows = [(x["category"], x["date"], x["netValue"]) for x in get(*base).json()]
    except (RuntimeError, ValueError, KeyError):
        text = get(*[u + "?csv=true" for u in base]).content.decode("utf-8-sig")
        rows = [(r[0], r[1], r[-1]) for r in list(csv.reader(io.StringIO(text)))[1:] if len(r) >= 5]
    nets, date = {}, None
    for cat, d, net in rows:
        key = "dii" if cat.strip().upper().startswith("DII") else "fii"
        nets[key] = num(net)
        date = dt.datetime.strptime(d.strip(), "%d-%b-%Y").date()
    return date, nets["fii"], nets["dii"]


def parse_fno(rows):
    """rows: [name, buy_qty, buy_amt, sell_qty, sell_amt, ...]. Net = buy - sell."""
    net = {}
    for r in rows:
        try:
            net[" ".join(str(r[0]).upper().split())] = round(num(r[2]) - num(r[4]), 2)
        except (ValueError, IndexError):
            continue
    subs = lambda kind: [{"name": label, "val": net.get(f"{sym} {kind}", 0.0)} for label, sym in [
        ("Nifty 50", "NIFTY"), ("Nifty Bank", "BANKNIFTY"),
        ("Nifty Financial Services", "FINNIFTY"), ("Nifty India FPI 150", "NIFTYFPI150"),
        ("Nifty Midcap Select", "MIDCPNIFTY"), ("Nifty Next 50", "NIFTYNXT50")]]
    return {
        "idxFut": {"total": net["INDEX FUTURES"], "subs": subs("FUTURES")},
        "idxOpt": {"total": net["INDEX OPTIONS"], "subs": subs("OPTIONS")},
        "stkFut": net["STOCK FUTURES"],
        "stkOpt": {"total": net["STOCK OPTIONS"], "subs": []},
    }


def fno(day):
    name = f"content/fo/fii_stats_{day:%d-%b-%Y}.xls"
    content = get(f"https://nsearchives.nseindia.com/{name}",
                  f"https://nsearchives.nseindia.in/{name}").content
    df = pd.read_excel(io.BytesIO(content), header=None)
    return parse_fno(df.values.tolist())


def indices(day):
    name = f"content/indices/ind_close_all_{day:%d%m%Y}.csv"
    text = get(f"https://nsearchives.nseindia.com/{name}",
               f"https://nsearchives.nseindia.in/{name}").content.decode("utf-8-sig")
    rows = {r["Index Name"].strip().lower(): r for r in csv.DictReader(io.StringIO(text))}

    def pick(n):
        r = rows[n]
        return {"val": num(r["Closing Index Value"]), "chg": num(r["Points Change"]),
                "pct": num(r["Change(%)"])}

    return {"nifty": pick("nifty 50"), "vix": pick("india vix"), "sensex": sensex(day)}


def sensex(day):
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    date_of = lambda t: dt.datetime.fromtimestamp(t, ist).date()
    pts, approx, tried = {}, set(), []

    def have():
        return day in pts and any(d < day for d in pts)

    def yahoo(host, rng, interval):
        url = (f"https://{host}/v8/finance/chart/%5EBSESN"
               f"?interval={interval}&range={rng}&includePrePost=false")
        res = get(url).json()["chart"]["result"][0]
        last = {}
        for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
            if c:
                last[date_of(t)] = c  # din ki aakhri bar (daily mein wahi close hai)
        for d, c in last.items():
            if d not in pts:
                pts[d] = c
                if interval != "1d":
                    approx.add(d)  # intraday se bhara hua (daily bar Yahoo par nahi tha)
        meta = res["meta"]
        if date_of(meta["regularMarketTime"]) == day:
            pts[day] = meta["regularMarketPrice"]
            approx.discard(day)

    def stooq():
        text = get("https://stooq.com/q/d/l/?s=%5Esns&i=d").content.decode("utf-8-sig")
        for r in csv.DictReader(io.StringIO(text)):
            try:
                pts.setdefault(dt.date.fromisoformat(r["Date"]), num(r["Close"]))
            except (KeyError, ValueError):
                continue

    # Pehle daily, phir intraday (Yahoo kabhi daily bar chhod deta hai), phir Stooq
    sources = [(yahoo, h, "1mo", "1d") for h in ("query1.finance.yahoo.com", "query2.finance.yahoo.com")]
    sources += [(yahoo, h, rng, iv) for h in ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
                for rng, iv in (("1mo", "15m"), ("5d", "5m"))]
    sources.append((stooq,))
    for fn, *args in sources:
        try:
            fn(*args)
        except Exception as e:
            tried.append(f"{fn.__name__}{tuple(args)}: {type(e).__name__}")
        if have():
            break

    if day not in pts:
        raise RuntimeError(f"Sensex {day} kisi source par nahi mila; "
                           f"mila: {sorted(pts)[-4:]}; fail: {tried}")
    earlier = [d for d in pts if d < day]
    if not earlier:
        raise RuntimeError(f"Sensex ka pichla close {day} se pehle nahi mila")
    val, prev = pts[day], pts[max(earlier)]
    if abs(val - prev) / prev > 0.10:
        raise RuntimeError(f"Sensex value shak wali: {val} vs pichla {prev}")
    if day in approx:
        print(f"Note: Sensex {day} intraday ki aakhri bar se liya (daily close Yahoo par nahi tha)")
    return {"val": round(val, 2), "chg": round(val - prev, 2),
            "pct": round((val - prev) / prev * 100, 2)}


def main():
    day, fii, dii = cash()
    data = json.loads(OUT.read_text()) if OUT.exists() else {}
    key = day.isoformat()
    page = OUT.with_name("FIIDII.html")
    if key in data or (page.exists() and f'"{key}":' in page.read_text(encoding="utf-8")):
        print(key, "pehle se hai")
        return
    # Koi bhi hissa fail hua to kuch save nahi hoga (adhoora/galat data nahi jayega)
    data[key] = {"label": f"{day:%a, %d %b %Y}", "short": f"{day:%d %b}",
                 "fiiCash": fii, "diiCash": dii, **fno(day), "indices": indices(day)}
    OUT.write_text(json.dumps(dict(sorted(data.items())), indent=1))
    print(key, "save ho gaya")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        sys.exit(f"Update fail: {type(e).__name__}: {e}")
