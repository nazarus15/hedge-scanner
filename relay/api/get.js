// Read-only relay for PUBLIC market data of Bybit and Binance options, deployed in an EU region.
// GitHub's runners are in the US, where both venues refuse requests; the scan asks this function instead:
//   GET /api/get?u=<https://api.bybit.com/... | https://eapi.binance.com/...>   header x-relay-token: <RELAY_TOKEN>
// Only GET, only these two hosts, only market-data paths, only with the shared token: no orders, no keys.
const zlib = require("zlib");

const ALLOW = {
  "api.bybit.com": ["/v5/market/"],
  "eapi.binance.com": ["/eapi/v1/exchangeInfo", "/eapi/v1/ticker", "/eapi/v1/mark", "/eapi/v1/index",
                       "/eapi/v1/depth"],
};

module.exports = async (req, res) => {
  const token = process.env.RELAY_TOKEN;
  if (!token || req.headers["x-relay-token"] !== token) return res.status(401).send("no token");
  if (req.method !== "GET") return res.status(405).send("GET only");
  let u;
  try { u = new URL(String(req.query.u || "")); } catch { return res.status(400).send("bad url"); }
  const paths = ALLOW[u.hostname];
  if (u.protocol !== "https:" || !paths || !paths.some((p) => u.pathname.startsWith(p))) {
    return res.status(400).send("not allowed");
  }
  const r = await fetch(u, { headers: { "User-Agent": "crypto-arb-scanner/0.1 (read-only)" } });
  const body = Buffer.from(await r.arrayBuffer());
  res.setHeader("Content-Type", r.headers.get("content-type") || "application/json");
  res.setHeader("Content-Encoding", "gzip");          // ~10x less transfer (free plan limits)
  res.setHeader("Cache-Control", "no-store");
  res.status(r.status).send(zlib.gzipSync(body));
};
