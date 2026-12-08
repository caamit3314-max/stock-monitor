"""Portfolio monitor: sends a Telegram alert only for CONFIRMED events.
Runs on GitHub Actions (see monitor.yml). Writes data.json for index.html.

Rules (anything uncertain is skipped silently):
- News alert: needs a trusted site, the company named in the headline, a
  serious-event keyword, no hedging words, AND either a BSE/NSE source or two
  different trusted sites reporting the same kind of event.
- Price alert: only a 5-25% one-day move on fresh, consecutive-day data. Moves
  above 25% are treated as a probable split/bonus or data error and not alerted.
"""
import hashlib, json, os, re, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import yfinance as yf

# Your stocks live in holdings.json (name, symbol, search; optional match).
HOLDINGS = []
for _h in json.load(open("holdings.json", encoding="utf-8")):
    _ph = _h.get("search", "")
    _m = _h.get("match") or (re.escape(" ".join(_ph.split()[:2])) if _ph else None)
    HOLDINGS.append((_h["name"], _h["symbol"], _ph, _m))
TRUSTED = {"moneycontrol.com", "economictimes.indiatimes.com", "business-standard.com",
           "livemint.com", "bseindia.com", "nseindia.com"}
OFFICIAL = {"bseindia.com", "nseindia.com"}
SITES = " OR ".join("site:" + d for d in sorted(TRUSTED))
EVENTS = {  # category -> headline pattern
    "promoter pledge": r"pledge", "rating downgrade": r"downgrad|rating cut",
    "resignation": r"resign", "SEBI action": r"\bSEBI\b.*(order|penalt|notice|ban|probe)",
    "fraud or probe": r"fraud|probe|raid", "default": r"default|insolvency",
    "auditor issue": r"auditor", "penalty": r"penalt|show.cause",
}
UNSURE = re.compile(r"rumou?r|reportedly|speculat|might|could|likely|unconfirmed|"
                    r"sources said|said to|\?", re.I)
PX_ALERT, PX_MAX = 5.0, 25.0
RESULTS = re.compile(r"\bQ[1-4]\s?(FY)?\s?'?\d{2}\b|\bresults?\b|\bearnings\b|net profit|\bPAT\b|quarterly", re.I)
NOT_RESULTS = re.compile(r"\b(date|dates|preview|to announce|to consider|to declare|expected|what to expect|"
                         r"board meeting|intimation|schedule[d]?|ahead of|call)\b", re.I)

IST = timezone(timedelta(hours=5, minutes=30))
now = datetime.now(timezone.utc)


def get(url, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read()


def domain_of(url):
    return re.sub(r"^www\.", "", urllib.parse.urlparse(url or "").netloc)


def trusted_news(phrase, name_re, days=2, extra=""):
    q = f'"{phrase}" {extra} ({SITES}) when:{days}d'
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q)
           + "&hl=en-IN&gl=IN&ceid=IN:en")
    out = []
    for it in ET.fromstring(get(url)).iter("item"):
        src = it.find("source")
        dom = domain_of(src.get("url")) if src is not None else ""
        title = re.sub(r"\s+-\s+[^-]+$", "", it.findtext("title", ""))
        try:
            when = parsedate_to_datetime(it.findtext("pubDate"))
        except Exception:
            continue
        if dom in TRUSTED and re.search(name_re, title, re.I) and now - when < timedelta(days=days):
            out.append({"title": title, "link": it.findtext("link", ""),
                        "when": when.isoformat(), "src": src.text if src is not None else dom,
                        "dom": dom})
    out.sort(key=lambda x: x["when"], reverse=True)
    return out


def confirmed_events(items):
    """Return [(category, items)] only where the event is confirmed."""
    found = []
    for cat, pat in EVENTS.items():
        hits = [n for n in items if re.search(pat, n["title"], re.I) and not UNSURE.search(n["title"])]
        doms = {n["dom"] for n in hits}
        if hits and (doms & OFFICIAL or len(doms) >= 2):
            found.append((cat, hits))
    return found


def confirmed_results(items):
    """Return the earliest headline of a confirmed results announcement, else None.
    Needs a BSE/NSE source or two different trusted sites; previews and dates are ignored."""
    hits = [n for n in items if RESULTS.search(n["title"]) and not NOT_RESULTS.search(n["title"])
            and not UNSURE.search(n["title"])]
    doms = {n["dom"] for n in hits}
    if hits and (doms & OFFICIAL or len(doms) >= 2):
        first = min(hits, key=lambda n: n["when"])
        return {"date": first["when"], "title": first["title"], "link": first["link"], "src": first["src"]}
    return None


def price_for(symbol):
    h = yf.Ticker(symbol).history(period="10d")
    h = h[(h["Close"] > 0) & (h["Volume"] > 0)].dropna(subset=["Close"])
    if len(h) < 2:
        return None, None
    age = (now.astimezone(IST).date() - h.index[-1].date()).days
    if age > 5:
        return None, None  # stale data: show nothing rather than a wrong number
    return round(float(h["Close"].iloc[-1]), 2), round(float(h["Close"].iloc[-1] / h["Close"].iloc[-2] - 1) * 100, 2)


def telegram(text):
    tok, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT")
    if not (tok and chat):
        print("Telegram not configured; message was:\n" + text)
        return
    body = urllib.parse.urlencode({"chat_id": chat, "text": text[:3900],
                                   "disable_web_page_preview": "true"}).encode()
    get(f"https://api.telegram.org/bot{tok}/sendMessage", body)


def main():
    first_run = not os.path.exists("state.json")
    state = {"seen": [], "alerts": [], "results": {}} if first_run else json.load(open("state.json"))
    results = state.get("results", {})
    seen, new_alerts, holdings = set(state["seen"]), [], []
    today = now.astimezone(IST).date()

    for name, sym, phrase, name_re in HOLDINGS:
        rec = {"name": name, "symbol": sym, "price": None, "day_pct": None, "news": []}
        try:
            rec["price"], rec["day_pct"] = price_for(sym)
        except Exception as e:
            print("price failed", sym, e)
        items = []
        if name_re:
            try:
                items = trusted_news(phrase, name_re)
            except Exception as e:
                print("news failed", name, e)
        rec["news"] = items[:4]
        if name_re:
            try:
                r = confirmed_results(trusted_news(phrase, name_re, days=7, extra="results"))
                if r and (sym not in results or r["date"] > results[sym]["date"]):
                    results[sym] = r
            except Exception as e:
                print("results check failed", name, e)
        rec["results"] = results.get(sym)

        pct = rec["day_pct"]
        if pct is not None and PX_ALERT <= abs(pct) <= PX_MAX and f"px-{sym}-{today}" not in seen:
            seen.add(f"px-{sym}-{today}")
            new_alerts.append((f"{name}: price {pct:+.1f}% in a day (₹{rec['price']}). "
                               "Check the news before acting.", ""))
        for cat, hits in confirmed_events(items):
            key = f"{sym}-{cat}-{today}"
            if key in seen:
                continue
            seen.add(key)
            srcs = ", ".join(sorted({n["src"] for n in hits}))
            new_alerts.append((f"{name}: {cat}. Reported by {srcs}.\n{hits[0]['title']}", hits[0]["link"]))
        holdings.append(rec)

    stamp = now.astimezone(IST).strftime("%d %b %Y, %H:%M IST")
    history = [{"text": t, "link": l, "at": stamp} for t, l in new_alerts] + state["alerts"]
    state = {"seen": list(seen)[-1500:], "alerts": history[:40], "results": results}
    json.dump(state, open("state.json", "w"))
    json.dump({"updated": stamp, "holdings": holdings, "alerts": state["alerts"]},
              open("data.json", "w"), ensure_ascii=False, indent=1)

    if first_run:
        telegram("Portfolio monitor is running. You will only get alerts for confirmed events.")
    elif new_alerts:
        telegram("Confirmed alerts, " + stamp + "\n\n" + "\n\n".join(
            "🔴 " + t + (("\n" + l) if l else "") for t, l in new_alerts))
    print("done:", len(new_alerts), "confirmed alerts")


if __name__ == "__main__":
    main()
