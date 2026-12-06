"""Adds or removes a stock in holdings.json from a GitHub issue titled
'ADD: <name or symbol>' or 'REMOVE: <name or symbol>'.
Writes a short reply to result.txt. Only runs for the repository owner (see workflow)."""
import json, os, re, urllib.parse, urllib.request

NOISE = {"ltd", "limited", "the", "co", "company", "corp", "of", "and", "&"}


def fetch_quotes(query):
    url = ("https://query2.finance.yahoo.com/v1/finance/search?q=" + urllib.parse.quote(query)
           + "&quotesCount=8&newsCount=0")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.load(r).get("quotes", [])


def resolve(query, fetch=fetch_quotes):
    """Return (match, candidates). match is None unless the name clearly fits."""
    cands = [q for q in fetch(query)
             if q.get("quoteType") in ("EQUITY", "ETF") and str(q.get("symbol", "")).endswith((".NS", ".BO"))]
    cands.sort(key=lambda q: not q["symbol"].endswith(".NS"))  # prefer NSE
    toks = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if t not in NOISE]
    q_up = query.upper().replace(" ", "")
    for q in cands:
        name = (q.get("longname") or q.get("shortname") or "").lower()
        sym = q["symbol"].upper()
        if q_up in (sym, sym.rsplit(".", 1)[0]) or (toks and all(t in name for t in toks)):
            return q, cands
    return None, cands


def clean(name):
    name = re.sub(r"\b(limited|ltd\.?)\b", "", name, flags=re.I).strip(" .,")
    return name.title() if name.isupper() else name


def main():
    title = os.environ.get("TITLE", "")
    m = re.match(r"^(ADD|REMOVE):\s*([A-Za-z0-9 &.\-]{2,60})$", title.strip())
    if not m:
        msg = "I could not read that. Use letters and numbers only, for example: ADD: Infosys"
    else:
        action, query = m.group(1), m.group(2).strip()
        holdings = json.load(open("holdings.json", encoding="utf-8"))
        if action == "ADD":
            try:
                match, cands = resolve(query)
            except Exception as e:
                match, cands, msg = None, [], f"Could not reach the stock search ({e}). Try again later."
            else:
                msg = None
            if msg is None and match is None:
                opts = "\n".join(f"- {c['symbol']}: {c.get('longname') or c.get('shortname')}" for c in cands[:5])
                msg = (f"I could not match \"{query}\" with confidence, so nothing was added.\n"
                       + (f"Closest results:\n{opts}\nSubmit again with the exact symbol, for example ADD: {cands[0]['symbol']}"
                          if cands else "No NSE or BSE listing found."))
            elif msg is None:
                sym = match["symbol"]
                name = clean(match.get("longname") or match.get("shortname") or query)
                if any(h["symbol"].upper() == sym.upper() for h in holdings):
                    msg = f"{name} ({sym}) is already in your list."
                else:
                    holdings.append({"name": name, "symbol": sym, "search": name})
                    msg = (f"Added {name} ({sym}). Prices and news will show on your dashboard in about a minute. "
                           "Detailed analysis is not included; ask Claude to research it.")
        else:
            hit = [h for h in holdings if query.lower() in h["name"].lower() or query.lower() == h["symbol"].lower()]
            if len(hit) == 1:
                holdings.remove(hit[0])
                msg = f"Removed {hit[0]['name']} ({hit[0]['symbol']}) from your list."
            elif not hit:
                msg = f"\"{query}\" is not in your list, so nothing was removed."
            else:
                msg = "More than one stock matches: " + ", ".join(h["name"] for h in hit) + ". Be more specific."
        with open("holdings.json", "w", encoding="utf-8") as f:
            f.write("[\n" + ",\n".join(" " + json.dumps(h, ensure_ascii=False) for h in holdings) + "\n]\n")
    open("result.txt", "w", encoding="utf-8").write(msg)
    print(msg)


if __name__ == "__main__":
    main()
