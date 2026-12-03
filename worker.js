// Private relay for qyro_server.py (Cloudflare Worker).
// Forwards only the two Qyro server calls.
// Optional: add a Secret named PROXY_KEY to require the x-proxy-key header. Without it the relay is open.
const SITE = "https://qyrolabs.space";
const ALLOWED = new Set([
  "47ce1ab0de6bb548a0389b52ddf4f8f1745f0c9aa1d2861218248eb44ba77321", // registration
  "017a8c071de4a0d86c526575b62c36117ab84d1f7f16df0b280aee4a97bbc3b2", // receipt lookup
]);

const json = (data, status) =>
  new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });

const IP_SOURCES = ["https://www.cloudflare.com/cdn-cgi/trace", "https://api.ipify.org"];

// The IP this Worker is calling out from, as a "what is my IP" service sees it. "" if unknown.
async function egressIp() {
  for (const url of IP_SOURCES) {
    try {
      const reply = await fetch(url, { signal: AbortSignal.timeout(3000) });
      if (!reply.ok) continue;
      const text = (await reply.text()).slice(0, 2000);
      const found = text.match(/^ip=(\S+)/m);
      const ip = (found ? found[1] : text).trim();
      if (/^[0-9a-fA-F:.]{3,45}$/.test(ip)) return ip;
    } catch {}
  }
  return "";
}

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

    if (env.PROXY_KEY && !sameKey(request.headers.get("x-proxy-key") || "", env.PROXY_KEY)) {
      return json({ proxyError: "Unauthorized" }, 401);
    }

    const body = await request.text();
    if (body.length > 4000) return json({ proxyError: "Body too large" }, 413);

    // Fresh header set: nothing from the incoming request (such as your IP headers) is copied.
    const ipLookup = egressIp();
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
      headers: {
        "content-type": upstream.headers.get("content-type") || "application/json",
        "x-egress-ip": await ipLookup,
      },
    });
  },
};
