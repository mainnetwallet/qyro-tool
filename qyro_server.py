#!/usr/bin/env python3
"""Local backend for the unofficial Qyro registration tool. Standard library only.

Serves the registration page (embedded below) on 127.0.0.1 and forwards exactly two calls to
qyrolabs.space. The site rejects requests that lack its own Origin header, which
a browser page cannot set, so this process sets Origin and Referer.
"""
import base64
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARGS = sys.argv[1:]
PORT = next((int(a) for a in ARGS if a.isdigit()), 8787)
# By default the page listens on every address, so it opens at http://VPS_IP:PORT.
# --local keeps it on this device only (127.0.0.1). The old --public flag is still accepted.
PUBLIC = "--local" not in ARGS
HOST = "0.0.0.0" if PUBLIC else "127.0.0.1"
UPSTREAM = "https://qyrolabs.space"
SITE = "https://qyrolabs.space"
REGISTER_FN = "47ce1ab0de6bb548a0389b52ddf4f8f1745f0c9aa1d2861218248eb44ba77321"
RECEIPT_FN = "017a8c071de4a0d86c526575b62c36117ab84d1f7f16df0b280aee4a97bbc3b2"

# X usernames: one per line in "X user name.txt". Each one is used once. Used ones are
# recorded in "used_usernames.txt" and never handed out or registered again.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
POOL_FILE = os.path.join(BASE_DIR, "X user name.txt")
USED_FILE = os.path.join(BASE_DIR, "used_usernames.txt")
POOL_LOCK = threading.Lock()
NAME_RE = re.compile(r"[A-Za-z0-9_]{1,15}")


def read_names(path):
    try:
        with open(path, encoding="utf-8-sig") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return []
    names, seen = [], set()
    for line in lines:
        name = line.strip().lstrip("@")
        if NAME_RE.fullmatch(name) and name.lower() not in seen:
            seen.add(name.lower())
            names.append(name.lower())
    return names


def pool_state():
    """(next unused username or None, number still unused). Caller holds POOL_LOCK."""
    used = set(read_names(USED_FILE))
    unused = [name for name in read_names(POOL_FILE) if name not in used]
    return (unused[0] if unused else None), len(unused)


WALLET_FILE = os.path.join(BASE_DIR, "used_wallets.txt")
WALLET_RE = re.compile(r"0x[0-9a-fA-F]{40}")


def read_wallets(path):
    try:
        with open(path, encoding="utf-8-sig") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return []
    wallets, seen = [], set()
    for line in lines:
        wallet = line.strip().lower()
        if WALLET_RE.fullmatch(wallet) and wallet not in seen:
            seen.add(wallet)
            wallets.append(wallet)
    return wallets


def claim(wallet, name):
    """None if both are fresh (now recorded as used), else the reason. Caller holds POOL_LOCK."""
    wallet, name = wallet.lower(), name.lower()
    if wallet in set(read_wallets(WALLET_FILE)):
        return "Wallet already used"
    if name in set(read_names(USED_FILE)):
        return "Username already used"
    with open(WALLET_FILE, "a", encoding="utf-8") as handle:
        handle.write(wallet + "\n")
    with open(USED_FILE, "a", encoding="utf-8") as handle:
        handle.write(name + "\n")
    return None


def release(wallet, name):
    """Undo claim when the request provably never reached the server."""
    wallet, name = wallet.lower(), name.lower()
    with POOL_LOCK:
        for path, items, drop in ((WALLET_FILE, read_wallets(WALLET_FILE), wallet),
                                  (USED_FILE, read_names(USED_FILE), name)):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("".join(i + "\n" for i in items if i != drop))


# No password by default. To add one: QYRO_PASSWORD=yourpass python3 qyro_server.py
PASSWORD = os.environ.get("QYRO_PASSWORD", "").strip()
AUTH_ON = PUBLIC and bool(PASSWORD)


def not_delivered(error):
    """urllib raises URLError only while connecting or sending, never after a response started,
    so the request did not complete. A timeout while waiting for the answer is a different error."""
    return isinstance(error, urllib.error.URLError)


PAGE_HTML = r'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Qyro Registration (Unofficial Tool)</title>
<style>
*{box-sizing:border-box}
body{
  margin:0;min-height:100vh;display:grid;place-items:center;
  padding:20px;background:#0b1020;color:#fff;
  font-family:Arial,sans-serif
}
.card{
  width:100%;max-width:430px;padding:26px;
  background:#151e33;border:1px solid #293653;
  border-radius:18px;min-width:0
}
h2{margin:0 0 8px}
p{color:#aab6d0;font-size:14px;line-height:1.5}
label{display:block;margin:18px 0 8px;font-size:14px}
input,textarea{
  width:100%;padding:14px;border-radius:10px;
  border:1px solid #394967;background:#0b1427;
  color:white;font-size:15px;outline:none
}
input:focus,textarea:focus{border-color:#829cff}
textarea{resize:vertical;font-family:monospace;font-size:13px;box-sizing:border-box}
#batch{display:none;margin-top:16px;padding:14px;border-radius:10px;background:#0b1427;white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;line-height:1.6;font-family:monospace}
#stop{display:none;background:#ff7b7b}
button{
  width:100%;padding:15px;margin-top:22px;
  border:0;border-radius:10px;background:#7895ff;
  color:#081126;font-size:16px;font-weight:bold;
  cursor:pointer
}
button:disabled{opacity:.5}
#result{
  display:none;margin-top:20px;padding:14px;
  border-radius:10px;background:#0b1427;
  white-space:pre-wrap;overflow-wrap:anywhere;
  font-size:13px;line-height:1.6
}
#status{
  display:none;margin-top:20px;padding:14px;border-radius:10px;
  border:1px solid;font-weight:bold;text-align:center
}
#status.VERIFIED{color:#6ee7a0}
#status.NOTREG{color:#ff7b7b}
#status.UNCONFIRMED{color:#ffd166}
.log-head{
  display:flex;align-items:center;gap:8px;margin-top:22px
}
.log-head strong{flex:1;font-size:14px}
.log-head button{
  width:auto;margin:0;padding:8px 12px;font-size:12px
}
#logs{
  margin-top:10px;padding:12px;height:280px;overflow:auto;
  border-radius:10px;border:1px solid #293653;background:#060b17;
  font-family:monospace;font-size:12px;line-height:1.5;
  white-space:pre-wrap;overflow-wrap:anywhere
}
.INFO{color:#aab6d0}
.OK{color:#6ee7a0}
#pool{font-size:12px;opacity:.7;margin:4px 0 10px}
#count{font-size:13px;font-weight:bold;color:#aab6d0;margin:8px 0 0}
.downloads{display:flex;gap:8px;margin-top:14px}
.downloads a{
  flex:1;padding:10px 8px;text-align:center;font-size:12px;font-weight:bold;
  color:#aab6d0;text-decoration:none;border:1px solid #293653;border-radius:10px;background:#0b1427
}
.WARN{color:#ffd166}
.ERROR{color:#ff7b7b}
</style>
</head>
<body>

<div class="card">
  <h2>Qyro Registration</h2>
  <p>Unofficial personal tool. Paste your wallets (one per line) and tap Start. X usernames are picked automatically.</p>

  <form id="form">
    <label for="wallets">Wallet Addresses (one per line)</label>
    <textarea id="wallets" rows="7" placeholder="0x...&#10;0x..." required></textarea>
    <div id="count">Wallets: 0</div>
    <div id="pool"></div>
    <div class="downloads">
      <a href="/download/used-usernames" download="used_usernames.txt">Download used X usernames</a>
      <a href="/download/used-wallets" download="used_wallets.txt">Download used wallets</a>
    </div>

    <button id="submit" type="submit">Start</button>
    <button id="stop" type="button">Stop after current wallet</button>
  </form>

  <div id="batch"></div>

  <div id="status" role="status"></div>
  <div id="result"></div>

  <div class="log-head">
    <strong>Logs</strong>
    <button id="copy" type="button">Copy</button>
    <button id="clear" type="button">Clear</button>
  </div>
  <div id="logs"></div>
</div>

<script>
const form = document.getElementById("form");
const button = document.getElementById("submit");
const result = document.getElementById("result");
const logs = document.getElementById("logs");
const statusBox = document.getElementById("status");

function show(message) {
  result.style.display = "block";
  result.textContent = message;
}

function log(level, message, detail) {
  const time = new Date().toISOString();
  let text = "[" + time + "] " + level + " " + message;

  if (detail !== undefined) {
    text += "\n" + (typeof detail === "string"
      ? detail
      : JSON.stringify(detail, null, 2));
  }

  const line = document.createElement("div");
  line.className = level;
  line.textContent = text;
  logs.appendChild(line);
  logs.scrollTop = logs.scrollHeight;
  console.log(text);
}

document.getElementById("clear").addEventListener("click", () => {
  logs.textContent = "";
});

// navigator.clipboard needs https or localhost; over http://VPS_IP use the old copy command.
async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const box = document.createElement("textarea");
  box.value = text;
  box.style.cssText = "position:fixed;top:0;left:0;opacity:0";
  document.body.appendChild(box);
  box.focus();
  box.select();
  const ok = document.execCommand("copy");
  box.remove();
  if (!ok) throw new Error("the browser blocked copying");
}

document.getElementById("copy").addEventListener("click", async () => {
  const text = Array.from(logs.children, el => el.textContent).join("\n");
  try {
    await copyText(text);
    log("OK", "Logs copied");
  } catch (error) {
    log("WARN", "Copy failed, select the text manually: " + error.message);
  }
});

window.addEventListener("error", (e) => {
  log("ERROR", "Script error: " + e.message + " (line " + e.lineno + ")");
});

window.addEventListener("unhandledrejection", (e) => {
  log("ERROR", "Unhandled promise: " + String(e.reason));
});

window.addEventListener("offline", () => log("WARN", "Network offline"));
window.addEventListener("online", () => log("INFO", "Network online"));

log("INFO", "Page loaded", {
  origin: location.origin,
  protocol: location.protocol,
  secureContext: window.isSecureContext,
  online: navigator.onLine
});

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// crypto.randomUUID only exists on https or localhost, so over http://VPS_IP it is missing.
// crypto.getRandomValues works everywhere, so build a standard v4 UUID from it.
function uuid4() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  return h.slice(0, 8) + "-" + h.slice(8, 12) + "-" + h.slice(12, 16) + "-" + h.slice(16, 20) + "-" + h.slice(20);
}

// Returns the next unused username from X user name.txt (or "" when none are left).
async function refreshUsername() {
  const pool = document.getElementById("pool");
  try {
    const info = await (await fetch("/api/username")).json();
    pool.textContent = info.next
      ? "Unused usernames left: " + info.remaining
      : "No unused usernames left. Add more lines to 'X user name.txt' and restart.";
    return info.next || "";
  } catch (error) {
    pool.textContent = "Could not load the username list.";
    log("WARN", "Username list unavailable: " + error.message);
    return "";
  }
}

function setStatus(status, reason) {
  statusBox.style.display = "block";
  statusBox.className = status === "NOT REGISTERED" ? "NOTREG" : status === "RATE LIMITED" ? "UNCONFIRMED" : status;
  statusBox.textContent = status;
  show(reason);
  log(status === "VERIFIED" ? "OK" : (status === "UNCONFIRMED" || status === "RATE LIMITED") ? "WARN" : "ERROR",
    "Final status: " + status + " - " + reason);
}

// Decodes the seroval nodes returned by the server function. Unknown shapes throw.
function decode(node, refs = new Map()) {
  if (!node || typeof node !== "object") throw new Error("bad node");
  switch (node.t) {
    case 0: return Number(node.s);
    case 1:
    case 5: return node.s;
    case 2:
      if (node.s === 0) return null;
      if (node.s === 1) return undefined;
      if (node.s === 2) return true;
      if (node.s === 3) return false;
      throw new Error("unknown constant " + node.s);
    case 4:
      if (!refs.has(node.i)) throw new Error("unknown reference");
      return refs.get(node.i);
    case 9: {
      const list = [];
      refs.set(node.i, list);
      for (const item of node.a) list.push(decode(item, refs));
      return list;
    }
    case 10:
    case 11: {
      const object = Object.create(null);
      refs.set(node.i, object);
      node.p.k.forEach((key, i) => { object[key] = decode(node.p.v[i], refs); });
      return object;
    }
    case 13:
    case 25: {
      const message = node.s && node.s.message;
      return { errorMessage: message && typeof message === "object"
        ? String(decode(message, refs)) : String(message || node.m || "server error") };
    }
    default: throw new Error("unknown node type " + node.t);
  }
}

// kind: "result" (clean answer), "server-error", or "unavailable"
async function call(label, route, data) {
  log("INFO", label + " request " + route, data);
  const start = performance.now();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 40000);
  try {
    const response = await fetch(route, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
      signal: controller.signal
    });
    const wrapper = await response.json();
    if (wrapper.proxyError) throw new Error(wrapper.proxyError);

    const status = wrapper.upstreamStatus;
    log("INFO", label + " response HTTP " + status + " in " +
      Math.round(performance.now() - start) + " ms", wrapper.body || "(empty)");

    let parsed = JSON.parse(wrapper.body);
    if (parsed && parsed.t && typeof parsed.t === "object") parsed = parsed.t;
    const value = decode(parsed);
    if (!value || typeof value !== "object") throw new Error("unexpected response shape");

    if (value.error !== undefined && value.error !== null) {
      const message = value.error.errorMessage || value.error.message || JSON.stringify(value.error);
      log("WARN", label + " server error: " + message);
      return { kind: "server-error", status, message };
    }
    if (status !== 200) throw new Error("HTTP " + status);
    if (!("result" in value)) throw new Error("no result field in response");
    log("INFO", label + " decoded result", value.result === undefined ? "undefined" : value.result);
    return { kind: "result", status, result: value.result };
  } catch (error) {
    log("ERROR", label + " unavailable: " + error.name + ": " + error.message);
    return { kind: "unavailable", message: error.message };
  } finally {
    clearTimeout(timer);
  }
}

// A record counts only if BOTH wallet_address and x_username match.
function judge(lookup, wallet, username) {
  if (lookup.kind !== "result") return "unavailable";
  const record = lookup.result;
  if (record === null || record === undefined) return "empty";
  if (typeof record.wallet_address !== "string" || typeof record.x_username !== "string") {
    return "unknown-shape";
  }
  const sameWallet = record.wallet_address.toLowerCase() === wallet.toLowerCase();
  const sameUser = record.x_username.replace(/^@/, "").toLowerCase() === username.toLowerCase();
  log(sameWallet ? "OK" : "ERROR", "wallet_address match: " + sameWallet);
  log(sameUser ? "OK" : "ERROR", "x_username match: " + sameUser);
  return sameWallet && sameUser ? "match" : "mismatch";
}

function loadReceipt(wallet) {
  try { return localStorage.getItem("qyro-receipt:" + wallet.toLowerCase()); }
  catch { return null; }
}

function clearReceipt(wallet) {
  try { localStorage.removeItem("qyro-receipt:" + wallet.toLowerCase()); } catch {}
}

function saveReceipt(wallet, receipt) {
  try { localStorage.setItem("qyro-receipt:" + wallet.toLowerCase(), receipt); }
  catch { log("WARN", "Could not save Receipt ID in this browser. Copy it from the logs."); }
}

// Stage 1: register. Returns { final: status } when finished early, else a context for verify().
async function register(wallet, username, tag) {
  const saved = loadReceipt(wallet);
  const receipt = saved || uuid4();
  const end = (status, reason) => { setStatus(status, reason + "\n\nReceipt ID: " + receipt); return { final: status }; };
  log("INFO", tag + " " + (saved ? "Reusing saved Receipt ID: " : "Receipt ID generated: ") + receipt);
  show("Receipt ID: " + receipt + "\nWorking...");

  if (saved) {
    const before = await call(tag + " Pre-check", "/api/receipt", { receiptId: receipt });
    const found = judge(before, wallet, username);
    if (found === "match") {
      return end("VERIFIED", "Already registered with this wallet and username. Nothing was re-submitted.");
    }
    if (found === "mismatch" || found === "unknown-shape") {
      return end("UNCONFIRMED", "The saved receipt has a record that does not match your input. Nothing was submitted.");
    }
    if (found === "unavailable" && before.kind === "unavailable") {
      return end("UNCONFIRMED", "Could not check the earlier receipt, so nothing was re-submitted. Try again later.");
    }
  }

  saveReceipt(wallet, receipt);
  const registration = await call(tag + " Registration", "/api/register",
    { address: wallet, xUsername: username, receiptId: receipt });

  if (registration.kind === "server-error" && /too many registrations/i.test(registration.message)) {
    // Nothing was stored and the server freed the wallet and username. Forget the receipt.
    clearReceipt(wallet);
    setStatus("RATE LIMITED", "The site says: " + registration.message +
      "\nNothing was registered; this wallet and username are free again. Wait a few minutes, then run again.");
    return { final: "RATE LIMITED", rateLimited: true };
  }

  if (registration.kind === "unavailable" && /already used/i.test(registration.message)) {
    return end("UNCONFIRMED", registration.message + " before, so it was not submitted again.");
  }

  if (registration.kind === "unavailable" && /URLError/.test(registration.message)) {
    // The VPS never reached qyrolabs.space, so nothing was sent. The server freed the wallet
    // and username again; forget this receipt so a retry starts clean.
    clearReceipt(wallet);
    return end("UNCONFIRMED", "The server could not reach qyrolabs.space, so nothing was registered " +
      "and this wallet and username are still unused.\n" + registration.message +
      "\nOn the server run: python3 qyro_server.py --check");
  }

  return { receipt, registration, wallet, username, tag };
}

// Stage 2: verify. Runs in the background while the next wallet is being registered.
async function verify(ctx) {
  const { receipt, registration, wallet, username, tag } = ctx;
  const end = (status, reason) => { setStatus(status, reason + "\n\nReceipt ID: " + receipt); return status; };

  // Verify even if registration failed: the server may have stored it anyway.
  let lookup, verdict;
  for (let attempt = 1; attempt <= 3; attempt++) {
    await sleep(attempt * 1500);
    lookup = await call(tag + " Verification " + attempt + "/3", "/api/receipt", { receiptId: receipt });
    verdict = judge(lookup, wallet, username);
    if (verdict === "match" || verdict === "mismatch") break;
  }

  if (verdict === "match") {
    return end("VERIFIED", "Receipt lookup returned your wallet and X username.");
  }
  if (verdict === "mismatch") {
    return end("UNCONFIRMED", "Receipt lookup returned a different wallet or username.");
  }
  if (registration.kind === "server-error") {
    return end("UNCONFIRMED", "Server rejected the request: " + registration.message +
      "\nThe wallet may have been registered earlier under another receipt.");
  }
  if (verdict === "empty" && registration.kind === "result") {
    // Confirm what "no record" looks like, using a random ID that cannot exist.
    const control = await call(tag + " Control (random ID)", "/api/receipt", { receiptId: uuid4() });
    if (control.kind === "result" && control.result === lookup.result) {
      return end("NOT REGISTERED", "The server has no record for this receipt.");
    }
  }
  return end("UNCONFIRMED", "Could not verify. Do not assume you are registered.");
}

const stopButton = document.getElementById("stop");
let stopRequested = false;
stopButton.addEventListener("click", () => {
  stopRequested = true;
  stopButton.disabled = true;
  log("WARN", "Stop requested. Finishing the current wallet first.");
});

function addBatchLine(text) {
  const box = document.getElementById("batch");
  box.style.display = "block";
  box.textContent += (box.textContent ? "\n" : "") + text;
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  statusBox.style.display = "none";

  if (location.protocol === "file:") {
    log("ERROR", "Opened as a file. Run qyro_server.py and open http://127.0.0.1:8787");
    show("Run qyro_server.py, then open http://127.0.0.1:8787");
    return;
  }

  const wallets = [], seen = new Set();
  for (const raw of document.getElementById("wallets").value.split(/[\s,;]+/)) {
    const wallet = raw.trim();
    if (!wallet) continue;
    if (!/^0x[a-fA-F0-9]{40}$/.test(wallet)) {
      log("WARN", "Skipped invalid wallet: " + wallet);
      addBatchLine("Skipped invalid wallet: " + wallet);
      continue;
    }
    if (seen.has(wallet.toLowerCase())) continue;
    seen.add(wallet.toLowerCase());
    wallets.push(wallet);
  }
  if (!wallets.length) {
    show("No valid wallet addresses found. Paste one 0x... address per line.");
    return;
  }

  let usedWallets;
  try {
    usedWallets = new Set((await (await fetch("/api/wallets")).json()).done);
  } catch (error) {
    show("Could not load the used-wallet list. Is the server running?");
    return;
  }
  const todo = wallets.filter((w) => !usedWallets.has(w.toLowerCase()));
  const already = wallets.length - todo.length;
  document.getElementById("batch").textContent = "";
  if (already) addBatchLine("Skipped " + already + " wallet(s) already used earlier.");
  if (!todo.length) {
    show("Nothing to do: every wallet in the list was already used.");
    return;
  }

  button.disabled = true;
  stopRequested = false;
  stopButton.disabled = false;
  stopButton.style.display = "block";
  const tally = {};
  let count = 0, finished = 0, failStreak = 0, halt = false, why = "";
  const pending = [];

  // Called when a wallet is completely done (registered and verified).
  const finish = (idx, wallet, username, status) => {
    finished++;
    tally[status] = (tally[status] || 0) + 1;
    addBatchLine(idx + ". " + wallet.slice(0, 8) + "..." + wallet.slice(-6) + " @" + username + " -> " + status);
    failStreak = status === "VERIFIED" ? 0 : failStreak + 1;
    if (failStreak >= 3 && !halt) {
      halt = true;
      why = "Stopped: 3 wallets in a row were not verified. Check the logs before continuing.";
    }
    button.textContent = "Registering " + count + "/" + todo.length + " (done " + finished + ")...";
  };

  try {
    for (const wallet of todo) {
      if (stopRequested) { why = "Stopped by you."; break; }
      if (halt) break;
      const username = await refreshUsername();
      if (!username) { why = "No unused usernames left."; break; }
      count++;
      const idx = count, tag = "[" + idx + "/" + todo.length + "]";
      button.textContent = "Registering " + count + "/" + todo.length + " (done " + finished + ")...";
      log("INFO", tag + " Wallet", { wallet, username });
      let ctx;
      try {
        ctx = await register(wallet, username, tag);
      } catch (error) {
        log("ERROR", tag + " " + error.name + ": " + error.message);
        setStatus("UNCONFIRMED", "Unexpected error: " + error.message);
        ctx = { final: "UNCONFIRMED" };
      }
      if (ctx.final) {
        finish(idx, wallet, username, ctx.final);
        if (ctx.rateLimited) {
          halt = true;
          why = "Stopped: the site answered 'Too many registrations'. Wait a few minutes and run again. " +
            "That wallet and its username are free again.";
        }
      } else {
        // Verify in the background; the next wallet starts registering right away.
        pending.push(verify(ctx).catch((error) => {
          log("ERROR", tag + " " + error.name + ": " + error.message);
          setStatus("UNCONFIRMED", "Unexpected error: " + error.message);
          return "UNCONFIRMED";
        }).then((status) => finish(idx, wallet, username, status)));
      }
      if (count < todo.length && !stopRequested && !halt) await sleep(200);
    }
    await Promise.all(pending);
  } finally {
    button.disabled = false;
    button.textContent = "Start";
    stopButton.style.display = "none";
    const parts = Object.entries(tally).map(([k, v]) => v + " " + k);
    addBatchLine("Finished: " + (parts.join(", ") || "nothing submitted") + ". " + why);
    log("INFO", "Batch finished", { tally, why });
    await refreshUsername();
    await loadUsed();
    updateCount();
  }
});

// Live count of the wallets in the box (valid, new, already used, invalid, duplicates).
let usedSet = new Set();
async function loadUsed() {
  try { usedSet = new Set((await (await fetch("/api/wallets")).json()).done); } catch {}
}
function updateCount() {
  const seen = new Set();
  let valid = 0, used = 0, invalid = 0, dupes = 0;
  for (const raw of document.getElementById("wallets").value.split(/[\s,;]+/)) {
    const wallet = raw.trim();
    if (!wallet) continue;
    if (!/^0x[a-fA-F0-9]{40}$/.test(wallet)) { invalid++; continue; }
    const key = wallet.toLowerCase();
    if (seen.has(key)) { dupes++; continue; }
    seen.add(key);
    valid++;
    if (usedSet.has(key)) used++;
  }
  let text = "Wallets: " + valid;
  if (used) text += " (" + (valid - used) + " new, " + used + " already used)";
  if (invalid) text += " | invalid: " + invalid;
  if (dupes) text += " | duplicate: " + dupes;
  document.getElementById("count").textContent = text;
}
document.getElementById("wallets").addEventListener("input", updateCount);
loadUsed().then(updateCount);

refreshUsername();
</script>

</body>
</html>
'''.encode("utf-8")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def envelope(data):
    """Same seroval envelope the original tool sends."""
    inner = {"t": 10, "i": 1, "p": {"k": list(data), "v": [{"t": 1, "s": v} for v in data.values()]}, "o": 0}
    return {"t": {"t": 10, "i": 0, "p": {"k": ["data"], "v": [inner]}, "o": 0}, "f": 127, "m": []}


def valid_uuid(value):
    try:
        return str(uuid.UUID(value)) == value.lower()
    except (ValueError, AttributeError, TypeError):
        return False


def clean_input(path, data):
    if not isinstance(data, dict) or not valid_uuid(data.get("receiptId")):
        return None
    if path == "/api/receipt":
        return RECEIPT_FN, {"receiptId": data["receiptId"]}
    address, username = data.get("address"), data.get("xUsername")
    if not isinstance(address, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        return None
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,15}", username):
        return None
    return REGISTER_FN, {"address": address, "xUsername": username, "receiptId": data["receiptId"]}


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return  # browser dropped the connection; nothing to report
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body, content_type="application/json", headers=None):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # the browser already left (tab closed, Stop pressed); nobody to answer

    def local_host(self):
        host = self.headers.get("Host", "")
        if PUBLIC:  # reached by IP or domain; the password protects it
            return host or None
        port = self.server.server_address[1]
        return host if host in (f"127.0.0.1:{port}", f"localhost:{port}") else None

    def authorized(self):
        if not AUTH_ON:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            given = base64.b64decode(header[6:]).decode("utf-8").partition(":")[2]
        except ValueError:
            return False
        return hmac.compare_digest(given.encode(), PASSWORD.encode())

    def deny(self):
        self.reply(401, {"proxyError": "Password required"},
                   headers={"WWW-Authenticate": 'Basic realm="Qyro tool"'})

    def do_GET(self):
        if not self.authorized():
            return self.deny()
        if not self.local_host():
            return self.reply(403, {"proxyError": "Forbidden host"})
        if self.path == "/favicon.ico":
            return self.reply(204, b"", "image/x-icon")
        if self.path == "/api/wallets":
            with POOL_LOCK:
                return self.reply(200, {"done": read_wallets(WALLET_FILE)})
        if self.path in ("/download/used-usernames", "/download/used-wallets"):
            names = self.path.endswith("usernames")
            with POOL_LOCK:
                items = read_names(USED_FILE) if names else read_wallets(WALLET_FILE)
            filename = "used_usernames.txt" if names else "used_wallets.txt"
            return self.reply(200, "".join(i + "\n" for i in items).encode("utf-8"),
                              "text/plain; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="{filename}"'})
        if self.path == "/api/username":
            with POOL_LOCK:
                name, remaining = pool_state()
            return self.reply(200, {"next": name, "remaining": remaining})
        if self.path not in ("/", "/index.html"):
            return self.reply(404, {"proxyError": "Not found"})
        self.reply(200, PAGE_HTML, "text/html; charset=utf-8")

    def do_POST(self):
        if not self.authorized():
            return self.deny()
        host = self.local_host()
        # Only this page may use the backend, not other websites open in the browser.
        if (not host or self.headers.get("Origin") != f"http://{host}"
                or self.headers.get("Content-Type") != "application/json"):
            return self.reply(403, {"proxyError": "Forbidden request"})
        if self.path == "/api/shutdown":
            self.reply(200, {"stopping": "qyro"})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if self.path not in ("/api/register", "/api/receipt"):
            return self.reply(404, {"proxyError": "Not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2000:
                raise ValueError
            cleaned = clean_input(self.path, json.loads(self.rfile.read(length)))
        except ValueError:
            cleaned = None
        if not cleaned:
            return self.reply(400, {"proxyError": "Invalid input"})

        function_id, data = cleaned
        claimed = None
        if function_id == REGISTER_FN:
            with POOL_LOCK:
                problem = claim(data["address"], data["xUsername"])
            if problem:
                return self.reply(409, {"proxyError": problem})
            claimed = (data["address"], data["xUsername"])
        request = urllib.request.Request(
            f"{UPSTREAM}/_serverFn/{function_id}",
            data=json.dumps(envelope(data)).encode(),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "x-tsr-serverFn": "true",
                "Origin": SITE,
                "Referer": SITE + "/",
                "User-Agent": self.headers.get("User-Agent", "qyro-local-tool"),
            },
        )
        try:
            try:
                try:
                    response = OPENER.open(request, timeout=15)
                except urllib.error.HTTPError:
                    raise
                except (TimeoutError, urllib.error.URLError):
                    if function_id != RECEIPT_FN:
                        raise
                    response = OPENER.open(request, timeout=15)  # read-only lookup, safe to retry
            except urllib.error.HTTPError as error:
                response = error
            with response:
                body = response.read(100_000).decode("utf-8", "replace")
                limited = bool(claimed and re.search(r"too many registrations", body, re.I))
                if limited:
                    release(*claimed)  # rejected, nothing stored: wallet and username stay free
                self.reply(200, {
                    "upstreamStatus": response.getcode(),
                    "body": body,
                    "released": limited,
                })
        except Exception as error:  # DNS, TLS, timeout, connection reset
            if claimed and not_delivered(error):
                release(*claimed)  # never reached the server, so wallet and username are still free
            self.reply(502, {"proxyError": f"{type(error).__name__}: {error}"})


def check_network():
    """python3 qyro_server.py --check : can this machine reach qyrolabs.space?"""
    host = SITE.split("//")[1]
    print(f"Checking {host} from this machine...")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as error:
        print(f"DNS lookup FAILED: {error}")
        return
    reached = False
    for family, _, _, _, address in infos:
        label = "IPv6" if family == socket.AF_INET6 else "IPv4"
        started = time.time()
        try:
            socket.create_connection(address[:2], timeout=8).close()
            reached = True
            print(f"{label} {address[0]}: TCP connect OK ({int((time.time() - started) * 1000)} ms)")
        except OSError as error:
            print(f"{label} {address[0]}: connect FAILED ({error})")
    if not reached:
        print("RESULT: this machine cannot connect to the site at all (network, firewall or the site")
        print("        blocks this IP). The tool cannot work from here. Try another server or network.")
        return
    try:
        request = urllib.request.Request(SITE + "/", headers={"User-Agent": "qyro-check"})
        with OPENER.open(request, timeout=15) as response:
            print(f"HTTPS GET /: HTTP {response.getcode()}")
    except urllib.error.HTTPError as error:
        print(f"HTTPS GET /: HTTP {error.code} (the site answered, so it is reachable)")
    except Exception as error:
        print(f"HTTPS GET / FAILED: {type(error).__name__}: {error}")
        return
    print("RESULT: the site is reachable from this machine.")


def stop_old_instance():
    """If an older copy of this tool is already running on PORT, stop it and wait for the port."""
    base = f"http://127.0.0.1:{PORT}"
    request = urllib.request.Request(
        base + "/api/shutdown", data=b"{}", method="POST",
        headers={"Content-Type": "application/json", "Origin": base})
    secret = PASSWORD
    if not secret:  # an older copy may have been started with a generated password
        try:
            with open(os.path.join(BASE_DIR, "qyro_password.txt"), encoding="utf-8") as handle:
                secret = handle.read().strip()
        except OSError:
            secret = ""
    if secret:
        token = base64.b64encode(("qyro:" + secret).encode()).decode()
        request.add_header("Authorization", "Basic " + token)
    try:
        # No proxies: this is a local call, and a VPS may have proxy variables set.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=3) as response:
            if json.loads(response.read(1000)).get("stopping") != "qyro":
                return
    except (OSError, ValueError):
        return  # nothing listening, or it is not this tool
    print(f"An older copy is running on port {PORT}. Stopping it...")
    for _ in range(40):
        time.sleep(0.25)
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=0.5).close()
        except OSError:
            print("Old copy stopped.")
            return


def force_ipv4():
    """Many VPS have broken IPv6: connects hang until timeout. Use IPv4 only (falls back if no A record)."""
    real = socket.getaddrinfo

    def ipv4_first(*args, **kwargs):
        infos = real(*args, **kwargs)
        v4 = [i for i in infos if i[0] == socket.AF_INET]
        return v4 or infos

    socket.getaddrinfo = ipv4_first


def main():
    if "--check" in ARGS:
        return check_network()
    if "--ipv6" not in ARGS:
        force_ipv4()
    stop_old_instance()
    url = f"http://127.0.0.1:{PORT}"
    try:
        server = QuietServer((HOST, PORT), Handler)
    except OSError as error:
        sys.exit(f"Port {PORT} is not available ({error}). Try: python qyro_server.py 8788")
    if PUBLIC:
        print(f"Qyro tool running on port {PORT}. Open http://YOUR_VPS_IP:{PORT} (or {url} on this device)")
        print("Password protected." if AUTH_ON else "No password: anyone who knows the IP and port can use it. (--local = this device only)")
        print("Open the port in the VPS firewall if the page does not load. Press Ctrl+C to stop.")
    else:
        print(f"Qyro tool running -> {url}")
        print("Open that link in your phone browser. Press Ctrl+C to stop.")
    opener = shutil.which("termux-open-url")
    if opener:  # needs the Termux:API app; silently skipped otherwise
        try:
            subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
