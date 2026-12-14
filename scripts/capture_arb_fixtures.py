"""Save small live samples of every venue for tests/fixtures/arb (run from the repo root, PYTHONPATH=src)."""

import json
from pathlib import Path

from crypto_arb.http import Http

OUT = Path("tests/fixtures/arb")
h = Http()


def save(name, data):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


ev = h.get("https://gamma-api.polymarket.com/events", params={"slug": "what-price-will-ethereum-hit-before-2027"})
ev[0]["markets"] = ev[0]["markets"][:6]
save("pm_event.json", ev)
m = next(x for x in ev[0]["markets"] if x.get("clobTokenIds"))
no = json.loads(m["clobTokenIds"])[json.loads(m["outcomes"]).index("No")]
b = h.get("https://clob.polymarket.com/book", params={"token_id": no})
b["bids"], b["asks"] = b["bids"][-8:], b["asks"][-8:]
save("pm_book.json", b)
K = "https://api.elections.kalshi.com/trade-api/v2"
km = h.get(f"{K}/markets", params={"series_ticker": "KXETHMINMON", "status": "open", "limit": 6})
save("kalshi_markets.json", km)
save("kalshi_book.json", h.get(f"{K}/markets/{km['markets'][0]['ticker']}/orderbook", params={"depth": 8}))
D = "https://www.deribit.com/api/v2/public"
inst = h.get(f"{D}/get_instruments", params={"currency": "ETH", "kind": "option", "expired": "false"})["result"]
inst = [i for i in inst if i["instrument_name"].startswith("ETH-1JAN27")][:40]
names = {i["instrument_name"] for i in inst}
summ = [s for s in h.get(f"{D}/get_book_summary_by_currency", params={"currency": "ETH", "kind": "option"})["result"]
        if s["instrument_name"] in names]
save("deribit_instruments.json", inst)
save("deribit_summary.json", summ)
O = "https://www.okx.com/api/v5"
oi = [i for i in h.get(f"{O}/public/instruments", params={"instType": "OPTION", "instFamily": "ETH-USD"})["data"]
      if "-270101-" in i["instId"]][:40]
ids = {i["instId"] for i in oi}
save("okx_instruments.json", oi)
save("okx_tickers.json", [t for t in h.get(f"{O}/market/tickers", params={"instType": "OPTION",
                                                                          "instFamily": "ETH-USD"})["data"]
                          if t["instId"] in ids])
save("okx_summary.json", [s for s in h.get(f"{O}/public/opt-summary", params={"instFamily": "ETH-USD"})["data"]
                          if s["instId"] in ids])
save("okx_index.json", h.get(f"{O}/market/index-tickers", params={"instId": "ETH-USD"})["data"])
print("saved to", OUT)
