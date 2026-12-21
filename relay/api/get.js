// Read-only relay for PUBLIC market data of Bybit and Binance options, deployed in an EU region.
// GitHub's runners are in the US, where both venues refuse requests; the scan asks this function instead:
//   GET /api/get?u=<https://api.bybit.com/... | https://eapi.binance.com/...>   header x-relay-token: <RELAY_TOKEN>
// Only GET, only these two hosts, only market-data paths, only with the shared token: no orders, no keys.
const crypto = require("crypto");
const zlib = require("zlib");

const ALLOW = {
  "api.bybit.com": ["/v5/market/"],
  "eapi.binance.com": ["/eapi/v1/exchangeInfo", "/eapi/v1/ticker", "/eapi/v1/mark", "/eapi/v1/index",
                       "/eapi/v1/depth"],
};

module.exports = async (req, res) => {
  const token = Buffer.from(process.env.RELAY_TOKEN || "");
  const got = Buffer.from(String(req.headers["x-relay-token"] || ""));
  if (!token.length || got.length !== token.length || !crypto.timingSafeEqual(got, token)) {
    return res.status(401).send("no token");
  }
  if (req.method !== "GET") return res.status(405).send("GET only");
  let u;
  try { u = new URL(String(req.query.u || "")); } catch { return res.status(400).send("bad url"); }
  const paths = ALLOW[u.hostname];
  if (u.protocol !== "https:" || u.port || u.username || u.password || !paths ||
      !paths.some((p) => u.pathname.startsWith(p))) {
    return res.status(400).send("not allowed");
  }
  let r, body;
  try {   // no redirects: a 30x could lead off the allowed hosts
    r = await fetch(u, { redirect: "error", headers: { "User-Agent": "crypto-arb-scanner/0.1 (read-only)" } });
    body = Buffer.from(await r.arrayBuffer());
  } catch (e) {
    return res.status(502).send("upstream error");
  }
  res.setHeader("Content-Type", r.headers.get("content-type") || "application/json");
  res.setHeader("Content-Encoding", "gzip");          // ~10x less transfer (free plan limits)
  res.setHeader("Cache-Control", "no-store");
  res.status(r.status).send(zlib.gzipSync(body));
};
