// Private relay for qyro_server.py (Cloudflare Worker).
// Forwards only the two Qyro server calls and only for requests that carry your secret key.
// Setup: see "Cloudflare Worker relay" in README.md. Secret name: PROXY_KEY.
const SITE = "https://qyrolabs.space";
const ALLOWED = new Set([
  "47ce1ab0de6bb548a0389b52ddf4f8f1745f0c9aa1d2861218248eb44ba77321", // registration
  "017a8c071de4a0d86c526575b62c36117ab84d1f7f16df0b280aee4a97bbc3b2", // receipt lookup
]);

const json = (data, status) =>
  new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });

// Constant-time string comparison.
function sameKey(a, b) {
  const x = new TextEncoder().encode(a);
  const y = new TextEncoder().encode(b);
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) diff |= (x[i] || 0) ^ (y[i] || 0);
  return diff === 0;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/health") return json({ ok: true }, 200);

    const match = url.pathname.match(/^\/_serverFn\/([0-9a-f]{64})$/);
    if (request.method !== "POST" || !match || !ALLOWED.has(match[1])) {
      return json({ proxyError: "Not found" }, 404);
    }

    const key = request.headers.get("x-proxy-key") || "";
    if (!env.PROXY_KEY || !sameKey(key, env.PROXY_KEY)) {
      return json({ proxyError: "Unauthorized" }, 401);
    }

    const body = await request.text();
    if (body.length > 4000) return json({ proxyError: "Body too large" }, 413);

    // Fresh header set: nothing from the incoming request (such as your IP headers) is copied.
    const upstream = await fetch(SITE + url.pathname, {
      method: "POST",
      redirect: "manual",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "x-tsr-serverFn": "true",
        Origin: SITE,
        Referer: SITE + "/",
        "User-Agent": request.headers.get("user-agent") || "qyro-worker",
      },
      body,
    });

    const text = (await upstream.text()).slice(0, 100000);
    return new Response(text, {
      status: upstream.status,
      headers: { "content-type": upstream.headers.get("content-type") || "application/json" },
    });
  },
};
