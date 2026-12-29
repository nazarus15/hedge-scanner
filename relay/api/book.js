// Public order book of ONE Kalshi market for the scanner's page: Kalshi answers servers, not other sites' pages.
//   GET /api/book?t=<ticker>    no token: public data, one path, one host, readable only by the scanner's page
// Cached 15 s at the edge: any number of open pages costs one call per market per 15 s (free plan: 1M a month,
// shared with the scan's own relay).
const ORIGIN = "https://nazarus15.github.io";

module.exports = async (req, res) => {
  res.setHeader("Access-Control-Allow-Origin", ORIGIN);
  res.setHeader("Vary", "Origin");
  if (req.method !== "GET") return res.status(405).send("GET only");
  const t = String(req.query.t || "");
  if (!/^KX[A-Za-z0-9.-]{3,60}$/.test(t)) return res.status(400).send("bad ticker");
  try {
    const r = await fetch(`https://api.elections.kalshi.com/trade-api/v2/markets/${t}/orderbook?depth=20`,
      { redirect: "error", headers: { "User-Agent": "crypto-arb-scanner/0.1 (read-only)" } });
    const body = await r.text();
    res.setHeader("Content-Type", "application/json");
    res.setHeader("Cache-Control", r.ok ? "public, max-age=0, s-maxage=15" : "no-store");
    return res.status(r.status).send(body);
  } catch (e) {
    return res.status(502).send("upstream error");
  }
};
