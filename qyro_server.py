#!/usr/bin/env python3
"""Local backend for the unofficial Qyro registration tool. Standard library only.

Serves the registration page (embedded below) on 127.0.0.1 and forwards exactly two calls to
qyrolabs.space. The site rejects requests that lack its own Origin header, which
a browser page cannot set, so this process sets Origin and Referer.
"""
import base64
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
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

# Optional private relay (your own Cloudflare Worker, see worker.js and the README):
#   python3 qyro_server.py --local --worker https://name.account.workers.dev
# QYRO_WORKER_KEY is optional: set it only if the Worker has a PROXY_KEY secret.
WORKER_URL = ""
if "--worker" in ARGS:
    _i = ARGS.index("--worker")
    WORKER_URL = (ARGS[_i + 1] if _i + 1 < len(ARGS) else "").rstrip("/")
    if not (WORKER_URL.startswith("https://") or WORKER_URL.startswith(("http://127.0.0.1", "http://localhost"))):
        sys.exit("--worker needs your Worker URL, for example https://name.account.workers.dev")
# Optional HTTP proxy: python3 qyro_server.py --local --proxy http://USER:PASS@HOST:PORT
# If --proxy is not given, the standard HTTP_PROXY / HTTPS_PROXY variables are used as before.
PROXY_URL = ""
if "--proxy" in ARGS:
    _j = ARGS.index("--proxy")
    PROXY_URL = (ARGS[_j + 1] if _j + 1 < len(ARGS) else "").strip()
    if not PROXY_URL.startswith(("http://", "https://")):
        sys.exit("--proxy needs a proxy URL, for example http://USER:PASS@HOST:PORT")
WORKER_KEY = os.environ.get("QYRO_WORKER_KEY", "").strip()
if WORKER_URL:
    UPSTREAM = WORKER_URL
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


def unused_names():
    """Unused usernames in pool order. Caller holds POOL_LOCK."""
    used = set(read_names(USED_FILE))
    return [name for name in read_names(POOL_FILE) if name not in used]


def pool_state():
    """(next unused username or None, number still unused). Caller holds POOL_LOCK."""
    unused = unused_names()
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


IMPORT_LIMIT = 4_000_000


def import_items(kind, text):
    """Merge lines from an uploaded file into the used list. Caller holds POOL_LOCK."""
    if kind == "usernames":
        path, reader, pattern = USED_FILE, read_names, NAME_RE
        normalize = lambda token: token.lstrip("@").lower()
    else:
        path, reader, pattern = WALLET_FILE, read_wallets, WALLET_RE
        normalize = lambda token: token.lower()
    existing = reader(path)
    known = set(existing)
    added, already, invalid = [], 0, 0
    for token in re.split(r"[\r\n,;]+", text.replace("\ufeff", "")):
        token = token.strip()
        if not token:
            continue
        item = normalize(token)
        if not pattern.fullmatch(item):
            invalid += 1
        elif item in known:
            already += 1
        else:
            known.add(item)
            added.append(item)
    if added:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("".join(i + "\n" for i in existing + added))
    return {"added": len(added), "existing": already, "invalid": invalid,
            "total": len(existing) + len(added)}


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
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Qyro Registration (Unofficial Tool)</title>
<script>
try { var m = localStorage.getItem("qyro-theme"); if (m === "light" || m === "dark") document.documentElement.setAttribute("data-theme", m); } catch (e) {}
</script>
<style>
:root{
  --bg:#F4F5FA;--card:#fff;--line:#E4E7F1;--text:#1B2033;--muted:#6B7390;--field:#F7F8FC;
  --accent:#4F5BD5;--on-accent:#fff;--track:#ECEEF6;--logbg:#fff;
  --ok:#1F7A55;--ok-bg:#E4F6EE;--warn:#8A5B0E;--warn-bg:#FDF3DC;--err:#B93636;--err-bg:#FCE9E9;--work:#3A45B5;--work-bg:#ECEEFB;
  --dot-ok:#1F9D6B;--dot-warn:#D99A1E
}
@media (prefers-color-scheme: dark){
  :root:not([data-theme="light"]){
    --bg:#0b1020;--card:#151e33;--line:#293653;--text:#E8ECF8;--muted:#aab6d0;--field:#0b1427;
    --accent:#7895ff;--on-accent:#081126;--track:#0b1427;--logbg:#060b17;
    --ok:#6ee7a0;--ok-bg:rgba(110,231,160,.12);--warn:#ffd166;--warn-bg:rgba(255,209,102,.12);--err:#ff7b7b;--err-bg:rgba(255,123,123,.12);--work:#9db2ff;--work-bg:rgba(120,149,255,.14);
    --dot-ok:#6ee7a0;--dot-warn:#ffd166
  }
}
:root[data-theme="dark"]{
  --bg:#0b1020;--card:#151e33;--line:#293653;--text:#E8ECF8;--muted:#aab6d0;--field:#0b1427;
  --accent:#7895ff;--on-accent:#081126;--track:#0b1427;--logbg:#060b17;
  --ok:#6ee7a0;--ok-bg:rgba(110,231,160,.12);--warn:#ffd166;--warn-bg:rgba(255,209,102,.12);--err:#ff7b7b;--err-bg:rgba(255,123,123,.12);--work:#9db2ff;--work-bg:rgba(120,149,255,.14);
  --dot-ok:#6ee7a0;--dot-warn:#ffd166
}
*{box-sizing:border-box}
html{color-scheme:light dark}
:root[data-theme="light"]{color-scheme:light}
:root[data-theme="dark"]{color-scheme:dark}
body{
  margin:0;background:var(--bg);color:var(--text);min-height:100vh;
  font-family:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;font-size:15px;line-height:1.5
}
.app{max-width:480px;margin:0 auto;padding:16px 16px calc(92px + env(safe-area-inset-bottom))}
button{font:inherit;cursor:pointer}
.i{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;flex:none}
.top{display:flex;align-items:center;justify-content:space-between;margin-bottom:14px}
.brand{display:flex;align-items:center;gap:10px}
.mark{width:34px;height:34px;border-radius:10px;background:var(--accent);color:var(--on-accent);display:grid;place-items:center;font-weight:600;font-size:17px}
.brand b{display:block;font-size:16px;font-weight:600;line-height:1.2}
.brand span{font-size:12px;color:var(--muted)}
.chip{font-size:12px;padding:4px 10px;border-radius:999px;background:var(--ok-bg);color:var(--ok)}
.chip.work{background:var(--work-bg);color:var(--work)}
.chip.warn{background:var(--warn-bg);color:var(--warn)}
.tab[hidden]{display:none}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;margin-bottom:10px;min-width:0}
.between{display:flex;justify-content:space-between;align-items:center;gap:8px}
.end{align-items:flex-end}
.label{font-size:12px;color:var(--muted)}
.big{font-size:30px;font-weight:600;line-height:1.1}
.track{height:8px;border-radius:4px;background:var(--track);overflow:hidden;margin:12px 0}
.fill{height:100%;width:0;background:var(--accent);border-radius:4px;transition:width .35s}
.small{font-size:12px;color:var(--muted)}
.small b{color:var(--text);font-weight:600}
.tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-bottom:10px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px 14px}
.tile .label{display:flex;align-items:center;gap:6px}
.tile .label i{width:8px;height:8px;border-radius:50%;display:inline-block}
.tile b{font-size:22px;font-weight:600}
.head{font-size:14px;font-weight:600}
label{display:block}
textarea{
  width:100%;margin-top:10px;padding:12px;border-radius:10px;border:1px solid var(--line);
  background:var(--field);color:var(--text);outline:none;resize:vertical;
  font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px
}
textarea:focus{border-color:var(--accent)}
#count{font-size:12px;color:var(--muted);margin-top:8px}
#pool{font-size:12px;color:var(--warn);margin-top:2px}
#pool:empty{display:none}
.actions{display:flex;gap:8px;margin-top:14px}
.primary{flex:1;height:46px;border:0;border-radius:12px;background:var(--accent);color:var(--on-accent);font-weight:600;font-size:15px}
.primary:disabled{opacity:.6}
#stop{display:none;height:46px;padding:0 18px;border-radius:12px;border:1px solid var(--line);background:var(--card);color:var(--err)}
#stop:disabled{opacity:.6}
.h{font-size:13px;font-weight:600;margin:6px 4px 8px}
.tools{display:flex;gap:6px}
.icon{width:34px;height:34px;display:grid;place-items:center;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--muted);padding:0}
.list{padding:2px 14px}
.row{display:flex;align-items:center;gap:10px;padding:11px 0}
.row+.row{border-top:1px solid var(--line)}
.row-main{flex:1;min-width:0}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px;overflow-wrap:anywhere}
.row .sub{font-size:11px;color:var(--muted)}
.badge{font-size:11px;padding:3px 9px;border-radius:999px;white-space:nowrap;background:var(--track);color:var(--muted)}
.badge.ok{background:var(--ok-bg);color:var(--ok)}
.badge.warn{background:var(--warn-bg);color:var(--warn)}
.badge.err{background:var(--err-bg);color:var(--err)}
.badge.work{background:var(--work-bg);color:var(--work)}
.empty{padding:14px 0;font-size:13px;color:var(--muted);text-align:center}
.empty.gone{display:none}
#batch{display:none;margin-bottom:10px;padding:12px;border-radius:12px;background:var(--card);border:1px solid var(--line);white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;line-height:1.6;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
#status{display:none;margin-bottom:10px;padding:12px;border-radius:12px;border:1px solid;font-weight:600;text-align:center}
#status.VERIFIED{color:var(--ok);background:var(--ok-bg);border-color:var(--ok)}
#status.NOTREG{color:var(--err);background:var(--err-bg);border-color:var(--err)}
#status.UNCONFIRMED{color:var(--warn);background:var(--warn-bg);border-color:var(--warn)}
#result{display:none;margin-bottom:10px;padding:12px;border-radius:12px;background:var(--card);border:1px solid var(--line);white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;line-height:1.6}
#logs{
  padding:12px;height:300px;overflow:auto;border-radius:14px;border:1px solid var(--line);background:var(--logbg);
  font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:11px;line-height:1.6;
  white-space:pre-wrap;overflow-wrap:anywhere
}
.INFO{color:var(--muted)}
.OK{color:var(--ok)}
.WARN{color:var(--warn)}
.ERROR{color:var(--err)}
.group{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:0 14px;margin-bottom:14px}
.item{display:flex;align-items:center;gap:12px;padding:14px 0;color:var(--text);text-decoration:none}
.item+.item{border-top:1px solid var(--line)}
.ico{width:38px;height:38px;border-radius:10px;background:var(--work-bg);color:var(--accent);display:grid;place-items:center;flex:none}
.item .t{flex:1;min-width:0}
.item .t b{display:block;font-weight:500;font-size:14px}
.item .t span{font-size:12px;color:var(--muted)}
.item .go{color:var(--muted)}
#impmsg{font-size:12px;margin:-6px 4px 14px;min-height:18px;color:var(--muted)}
#impmsg.ok{color:var(--ok)}
#impmsg.err{color:var(--err)}
.item{cursor:pointer}
.seg{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:4px;padding:4px;margin:14px 0;background:var(--track);border-radius:12px}
.seg button{height:36px;border:0;border-radius:9px;background:transparent;color:var(--muted);font-size:13px}
.seg button.on{background:var(--card);color:var(--text);font-weight:600}
nav{position:fixed;left:0;right:0;bottom:0;background:var(--card);border-top:1px solid var(--line);padding-bottom:env(safe-area-inset-bottom)}
nav div{max-width:480px;margin:0 auto;display:grid;grid-template-columns:repeat(3,minmax(0,1fr))}
nav button{height:60px;border:0;background:none;color:var(--muted);display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;font-size:11px}
nav button.on{color:var(--accent);font-weight:600}
</style>
</head>
<body>

<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <symbol id="i-home" viewBox="0 0 24 24"><path d="M3 11l9-8 9 8"/><path d="M5 10v10h14V10"/></symbol>
  <symbol id="i-list" viewBox="0 0 24 24"><path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/></symbol>
  <symbol id="i-set" viewBox="0 0 24 24"><path d="M4 6h10M20 6h0M4 12h4M14 12h6M4 18h12M20 18h0"/><circle cx="17" cy="6" r="2"/><circle cx="11" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></symbol>
  <symbol id="i-down" viewBox="0 0 24 24"><path d="M12 4v11M7 11l5 5 5-5M5 20h14"/></symbol>
  <symbol id="i-copy" viewBox="0 0 24 24"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h8"/></symbol>
  <symbol id="i-trash" viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></symbol>
  <symbol id="i-user" viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 4-6 8-6s8 2 8 6"/></symbol>
  <symbol id="i-up" viewBox="0 0 24 24"><path d="M12 20V9M7 13l5-5 5 5M5 4h14"/></symbol>
  <symbol id="i-wallet" viewBox="0 0 24 24"><path d="M4 7a2 2 0 0 1 2-2h12v4"/><path d="M4 7v11a2 2 0 0 0 2 2h14V9H6a2 2 0 0 1-2-2z"/><circle cx="16" cy="14.5" r="1"/></symbol>
</svg>

<div class="app">
  <div class="top">
    <div class="brand">
      <div class="mark">Q</div>
      <div><b>Qyro tool</b><span>Unofficial local tool</span></div>
    </div>
    <span id="chip" class="chip">Ready</span>
  </div>

  <section class="tab" id="tab-home">
    <div class="card">
      <div class="between end">
        <div><div class="label">Batch progress</div><div class="big" id="pct">0%</div></div>
        <div class="label" id="of">0 of 0 wallets</div>
      </div>
      <div class="track"><div class="fill" id="bar"></div></div>
      <div class="between small"><span>Usernames left</span><b id="left">-</b></div>
    </div>

    <div class="tiles">
      <div class="tile"><div class="label"><i style="background:var(--dot-ok)"></i>Verified</div><b id="okc">0</b></div>
      <div class="tile"><div class="label"><i style="background:var(--dot-warn)"></i>Not verified</div><b id="badc">0</b></div>
    </div>

    <form id="form" class="card">
      <div class="between"><label class="head" for="wallets">Wallet addresses</label><span class="small">one per line</span></div>
      <textarea id="wallets" rows="7" placeholder="0x...&#10;0x..." required></textarea>
      <div id="count">Wallets: 0</div>
      <div id="pool"></div>
      <div class="actions">
        <button id="submit" class="primary" type="submit">Start</button>
        <button id="stop" type="button">Stop</button>
      </div>
    </form>
  </section>

  <section class="tab" id="tab-activity" hidden>
    <div class="h">Results</div>
    <div class="card list">
      <div id="empty" class="empty">No results yet. Start a batch from Home.</div>
      <div id="rows"></div>
    </div>
    <div id="batch"></div>
    <div id="status" role="status"></div>
    <div id="result"></div>
    <div class="between">
      <div class="h">Logs</div>
      <div class="tools">
        <button id="copy" class="icon" type="button" aria-label="Copy logs"><svg class="i"><use href="#i-copy"/></svg></button>
        <button id="clear" class="icon" type="button" aria-label="Clear logs"><svg class="i"><use href="#i-trash"/></svg></button>
      </div>
    </div>
    <div id="logs"></div>
  </section>

  <section class="tab" id="tab-settings" hidden>
    <div class="h">Appearance</div>
    <div class="seg" id="seg" style="margin-top:0">
      <button type="button" data-mode="auto">Auto</button>
      <button type="button" data-mode="light">Light</button>
      <button type="button" data-mode="dark">Dark</button>
    </div>
    <div class="h">Downloads</div>
    <div class="group">
      <a class="item" href="/download/used-usernames" download="used_usernames.txt">
        <div class="ico"><svg class="i"><use href="#i-user"/></svg></div>
        <div class="t"><b>Used X usernames</b><span>used_usernames.txt</span></div>
        <svg class="i go"><use href="#i-down"/></svg>
      </a>
      <a class="item" href="/download/used-wallets" download="used_wallets.txt">
        <div class="ico"><svg class="i"><use href="#i-wallet"/></svg></div>
        <div class="t"><b>Used wallets</b><span>used_wallets.txt</span></div>
        <svg class="i go"><use href="#i-down"/></svg>
      </a>
    </div>
    <div class="h">Import</div>
    <div class="group">
      <label class="item" for="imp-usernames">
        <div class="ico"><svg class="i"><use href="#i-user"/></svg></div>
        <div class="t"><b>Import used X usernames</b><span>Choose a .txt file</span></div>
        <svg class="i go"><use href="#i-up"/></svg>
      </label>
      <label class="item" for="imp-wallets">
        <div class="ico"><svg class="i"><use href="#i-wallet"/></svg></div>
        <div class="t"><b>Import used wallets</b><span>Choose a .txt file</span></div>
        <svg class="i go"><use href="#i-up"/></svg>
      </label>
    </div>
    <input type="file" id="imp-usernames" accept=".txt,text/plain" hidden>
    <input type="file" id="imp-wallets" accept=".txt,text/plain" hidden>
    <div id="impmsg" role="status"></div>
  </section>
</div>

<nav><div>
  <button class="on" type="button" data-tab="home"><svg class="i"><use href="#i-home"/></svg>Home</button>
  <button type="button" data-tab="activity"><svg class="i"><use href="#i-list"/></svg>Activity</button>
  <button type="button" data-tab="settings"><svg class="i"><use href="#i-set"/></svg>Settings</button>
</div></nav>

<script>
const form = document.getElementById("form");
const button = document.getElementById("submit");
const result = document.getElementById("result");
const logs = document.getElementById("logs");
const statusBox = document.getElementById("status");

// ---- UI layer: tabs, theme, progress and result rows ----
const chip = document.getElementById("chip");
const rowsBox = document.getElementById("rows");
const ui = { total: 0, done: 0, ok: 0, bad: 0, rows: {}, subs: {} };
const BADGE = { VERIFIED: "ok", UNCONFIRMED: "warn", "NOT REGISTERED": "err", "NOT ELIGIBLE": "err", "RATE LIMITED": "warn", WORKING: "work" };

function setChip(text, kind) { chip.textContent = text; chip.className = "chip" + (kind ? " " + kind : ""); }

function renderProgress() {
  const pct = ui.total ? Math.round(ui.done / ui.total * 100) : 0;
  document.getElementById("pct").textContent = pct + "%";
  document.getElementById("bar").style.width = pct + "%";
  document.getElementById("of").textContent = ui.done + " of " + ui.total + " wallets";
  document.getElementById("okc").textContent = ui.ok;
  document.getElementById("badc").textContent = ui.bad;
}

function uiBegin(total) {
  ui.total = total; ui.done = 0; ui.ok = 0; ui.bad = 0; ui.rows = {}; ui.subs = {};
  rowsBox.textContent = "";
  document.getElementById("empty").classList.add("gone");
  setChip("Running", "work");
  renderProgress();
}

function setBadge(el, status) {
  el.textContent = status === "WORKING" ? "Working" : status === "VERIFIED" ? "Verified" : status === "UNCONFIRMED" ? "Unconfirmed" :
    status === "NOT REGISTERED" ? "Not registered" : status === "NOT ELIGIBLE" ? "Not eligible" :
    status === "RATE LIMITED" ? "Rate limited" : status;
  el.className = "badge " + (BADGE[status] || "");
}

function uiStart(idx, wallet, username) {
  const row = document.createElement("div");
  row.className = "row";
  const main = document.createElement("div");
  main.className = "row-main";
  const w = document.createElement("div");
  w.className = "mono";
  w.textContent = wallet.slice(0, 8) + "..." + wallet.slice(-6);
  const u = document.createElement("div");
  u.className = "sub";
  u.textContent = "@" + username;
  main.append(w, u);
  const badge = document.createElement("span");
  setBadge(badge, "WORKING");
  row.append(main, badge);
  rowsBox.prepend(row);
  ui.rows[idx] = badge;
  ui.subs[idx] = u;
}

// Shows on the result row which IP the wallet's call went out from.
function uiIp(tag, username, reply) {
  const row = ui.subs[parseInt(tag.slice(1), 10)];
  if (row && reply.ipText) row.textContent = "@" + username + " \u00b7 " + reply.ipText;
}

function uiDone(idx, status) {
  if (ui.rows[idx]) setBadge(ui.rows[idx], status);
  ui.done++;
  if (status === "VERIFIED") ui.ok++; else ui.bad++;
  renderProgress();
}

function uiEnd(stopped) {
  if (stopped) setChip("Stopped", "warn"); else setChip("Done", "");
}

function showTab(name) {
  document.querySelectorAll(".tab").forEach((t) => { t.hidden = t.id !== "tab-" + name; });
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
  window.scrollTo(0, 0);
}
document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

function applyTheme(mode) {
  const root = document.documentElement;
  if (mode === "light" || mode === "dark") root.setAttribute("data-theme", mode); else root.removeAttribute("data-theme");
  document.querySelectorAll("#seg button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
}
document.querySelectorAll("#seg button").forEach((b) => b.addEventListener("click", () => {
  applyTheme(b.dataset.mode);
  try { localStorage.setItem("qyro-theme", b.dataset.mode); } catch {}
}));
let savedTheme = "auto";
try { savedTheme = localStorage.getItem("qyro-theme") || "auto"; } catch {}
applyTheme(savedTheme);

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
    document.getElementById("left").textContent = Number(info.remaining || 0).toLocaleString();
    pool.textContent = info.next
      ? ""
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
  statusBox.className = (status === "NOT REGISTERED" || status === "NOT ELIGIBLE") ? "NOTREG" : status === "RATE LIMITED" ? "UNCONFIRMED" : status;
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

// A proxy that rejects the login (407) or cannot open a tunnel stops the whole batch.
const PROXY_ERROR_RE = /Proxy Authentication Required|Tunnel connection failed|\b407\b/i;
let proxyFailure = "";

// kind: "result" (clean answer), "server-error", or "unavailable"
async function call(label, route, data) {
  log("INFO", label + " request " + route, data);
  const start = performance.now();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 40000);
  let ipText = "";
  try {
    const response = await fetch(route, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
      signal: controller.signal
    });
    const wrapper = await response.json();
    // Present whenever the server actually made (or tried) a call to the site.
    if (wrapper.via) ipText = "IP " + (wrapper.ip || "unknown") + " (" + wrapper.via + ")";
    if (wrapper.proxyError) throw new Error(wrapper.proxyError);

    const status = wrapper.upstreamStatus;
    log("INFO", label + " response HTTP " + status + " in " +
      Math.round(performance.now() - start) + " ms, " + ipText, wrapper.body || "(empty)");

    let parsed = JSON.parse(wrapper.body);
    if (parsed && parsed.t && typeof parsed.t === "object") parsed = parsed.t;
    const value = decode(parsed);
    if (!value || typeof value !== "object") throw new Error("unexpected response shape");

    if (value.error !== undefined && value.error !== null) {
      const message = value.error.errorMessage || value.error.message || JSON.stringify(value.error);
      log("WARN", label + " server error: " + message);
      return { kind: "server-error", status, message, ipText };
    }
    if (status !== 200) throw new Error("HTTP " + status);
    if (!("result" in value)) throw new Error("no result field in response");
    log("INFO", label + " decoded result", value.result === undefined ? "undefined" : value.result);
    return { kind: "result", status, result: value.result, ipText };
  } catch (error) {
    log("ERROR", label + " unavailable: " + error.name + ": " + error.message + (ipText ? ", " + ipText : ""));
    if (!proxyFailure && PROXY_ERROR_RE.test(error.message || "")) proxyFailure = error.message;
    return { kind: "unavailable", message: error.message, ipText };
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
async function register(wallet, username, tag, shouldAbort = () => false) {
  const saved = loadReceipt(wallet);
  const receipt = saved || uuid4();
  const end = (status, reason, extra = {}) => { setStatus(status, reason + "\n\nReceipt ID: " + receipt); return { final: status, ...extra }; };
  log("INFO", tag + " " + (saved ? "Reusing saved Receipt ID: " : "Receipt ID generated: ") + receipt);
  show("Receipt ID: " + receipt + "\nWorking...");

  if (saved) {
    const before = await call(tag + " Pre-check", "/api/receipt", { receiptId: receipt });
    uiIp(tag, username, before);
    const found = judge(before, wallet, username);
    if (found === "match") {
      return end("VERIFIED", "Already registered with this wallet and username. Nothing was re-submitted.");
    }
    if (found === "mismatch" || found === "unknown-shape") {
      return end("UNCONFIRMED", "The saved receipt has a record that does not match your input. Nothing was submitted.", { unusedUsername: true });
    }
    if (found === "unavailable" && before.kind === "unavailable") {
      return end("UNCONFIRMED", "Could not check the earlier receipt, so nothing was re-submitted. Try again later.", { unusedUsername: true });
    }
  }

  if (shouldAbort()) {
    return end("UNCONFIRMED", "Skipped: the batch was halted before this wallet was submitted. Nothing was sent.", { unusedUsername: true });
  }
  saveReceipt(wallet, receipt);
  const registration = await call(tag + " Registration", "/api/register",
    { address: wallet, xUsername: username, receiptId: receipt });
  uiIp(tag, username, registration);

  if (registration.kind === "server-error" && /too many registrations/i.test(registration.message)) {
    // Nothing was stored and the server freed the wallet and username. Forget the receipt.
    clearReceipt(wallet);
    setStatus("RATE LIMITED", "The site says: " + registration.message +
      "\nNothing was registered; this wallet and username are free again. Wait a few minutes, then run again.");
    return { final: "RATE LIMITED", rateLimited: true };
  }

  if (registration.kind === "server-error" && /not eligible/i.test(registration.message)) {
    // The rejection belongs to the wallet, not to the network, and nothing was stored under this
    // receipt. Do not verify or retry. The server keeps the wallet in the used list, so later runs skip it.
    clearReceipt(wallet);
    return end("NOT ELIGIBLE", "The site says: " + registration.message +
      "\nThis wallet was not checked again and will be skipped in later runs.");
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
      "\nOn the server run: python3 qyro_server.py --check", { unusedUsername: true });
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
    if (proxyFailure) break;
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
let onStopWake = null;
stopButton.addEventListener("click", () => {
  stopRequested = true;
  stopButton.disabled = true;
  if (onStopWake) onStopWake();
  log("WARN", "Stop requested. Finishing active wallets first.");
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

  let usernameQueue = [];
  let remainingNames = 0;
  try {
    const poolInfo = await (await fetch("/api/usernames?limit=" + (todo.length + 20))).json();
    usernameQueue = Array.isArray(poolInfo.names) ? poolInfo.names : [];
    remainingNames = Number(poolInfo.remaining || 0);
    document.getElementById("left").textContent = remainingNames.toLocaleString();
    document.getElementById("pool").textContent = usernameQueue.length
      ? ""
      : "No unused usernames left. Add more lines to 'X user name.txt' and restart.";
  } catch (error) {
    show("Could not load the username list. Is the server running?");
    return;
  }

  button.disabled = true;
  stopRequested = false;
  stopButton.disabled = false;
  stopButton.style.display = "block";
  uiBegin(todo.length);
  const PARALLEL = 5;
  proxyFailure = "";
  let proxyStopped = false;
  const MAX_IN_FLIGHT = PARALLEL * 3; // registrations running + verifications waiting
  const tally = {};
  let count = 0, finished = 0, failStreak = 0, halt = false, why = "";
  let nextWallet = 0, verifyActive = 0, inFlight = 0;
  const pending = [], slotWaiters = [], spaceWaiters = [];

  const wakeSpaceWaiters = () => {
    while (spaceWaiters.length && (stopRequested || halt || inFlight < MAX_IN_FLIGHT)) {
      spaceWaiters.shift()();
    }
  };
  onStopWake = wakeSpaceWaiters;

  // First proxy error (407, tunnel failed) halts the batch: no new wallets, no more retries.
  const stopOnProxyFailure = () => {
    if (!proxyFailure || proxyStopped) return;
    proxyStopped = true;
    halt = true;
    why = "Stopped: proxy error (" + proxyFailure + "). Fix the proxy login, then run again. " +
      "Wallets that already have a saved receipt are re-checked first and not submitted twice.";
    log("ERROR", "Batch halted by proxy error", proxyFailure);
    wakeSpaceWaiters();
  };

  // Called when a wallet is completely done (registered and verified).
  const finish = (idx, wallet, username, status) => {
    stopOnProxyFailure();
    finished++;
    tally[status] = (tally[status] || 0) + 1;
    uiDone(idx, status);
    addBatchLine(idx + ". " + wallet.slice(0, 8) + "..." + wallet.slice(-6) + " @" + username + " -> " + status);
    failStreak = status === "VERIFIED" ? 0 : status === "NOT ELIGIBLE" ? failStreak : failStreak + 1;
    if (failStreak >= 3 && !halt) {
      halt = true;
      why = "Stopped: 3 wallets in a row were not verified. Check the logs before continuing.";
      wakeSpaceWaiters();
    }
    button.textContent = "Registering " + count + "/" + todo.length + " (done " + finished + ")...";
  };

  // Stage 2 pool: up to 5 receipt lookups run in parallel while registration continues.
  const enqueueVerify = async (ctx, idx, wallet, username) => {
    try {
      while (verifyActive >= PARALLEL) {
        await new Promise((resolve) => slotWaiters.push(resolve));
      }
      verifyActive++;
      try {
        const status = await verify(ctx).catch((error) => {
          log("ERROR", ctx.tag + " " + error.name + ": " + error.message);
          setStatus("UNCONFIRMED", "Unexpected error: " + error.message);
          return "UNCONFIRMED";
        });
        finish(idx, wallet, username, status);
      } finally {
        verifyActive--;
        if (slotWaiters.length) slotWaiters.shift()();
      }
    } finally {
      inFlight--;
      wakeSpaceWaiters();
    }
  };

  // Stage 1 pool: up to 5 registrations run in parallel.
  const registerWorker = async () => {
    while (!stopRequested && !halt) {
      while (!stopRequested && !halt && inFlight >= MAX_IN_FLIGHT) {
        await new Promise((resolve) => spaceWaiters.push(resolve));
      }
      if (stopRequested || halt || nextWallet >= todo.length) break;
      if (!usernameQueue.length) {
        if (!why) why = "No unused usernames left.";
        break;
      }
      const wallet = todo[nextWallet++];
      const username = usernameQueue.shift();
      inFlight++; // reserve a slot now so several workers cannot pass the cap check together
      remainingNames = Math.max(0, remainingNames - 1);
      document.getElementById("left").textContent = remainingNames.toLocaleString();
      const idx = ++count, tag = "[" + idx + "/" + todo.length + "]";
      button.textContent = "Registering " + count + "/" + todo.length + " (done " + finished + ")...";
      log("INFO", tag + " Wallet", { wallet, username });
      uiStart(idx, wallet, username);
      let ctx;
      try {
        ctx = await register(wallet, username, tag, () => halt || !!proxyFailure);
      } catch (error) {
        log("ERROR", tag + " " + error.name + ": " + error.message);
        setStatus("UNCONFIRMED", "Unexpected error: " + error.message);
        ctx = { final: "UNCONFIRMED" };
      }
      stopOnProxyFailure();
      if (ctx.unusedUsername || ctx.rateLimited) {
        usernameQueue.unshift(username);
        remainingNames++;
        document.getElementById("left").textContent = remainingNames.toLocaleString();
      }
      if (ctx.final) {
        inFlight--;
        finish(idx, wallet, username, ctx.final);
        if (ctx.rateLimited) {
          halt = true;
          why = "Stopped: the site answered 'Too many registrations'. Wait a few minutes and run again. " +
            "That wallet and its username are free again.";
        }
        wakeSpaceWaiters();
      } else {
        pending.push(enqueueVerify(ctx, idx, wallet, username));
      }
      if (nextWallet < todo.length && !stopRequested && !halt) await sleep(200);
    }
  };

  try {
    if (!usernameQueue.length) {
      why = "No unused usernames left.";
    } else {
      const workerCount = Math.min(PARALLEL, todo.length);
      log("INFO", "Batch started", { total: todo.length, parallel: workerCount });
      await Promise.all(Array.from({ length: workerCount }, registerWorker));
      await Promise.all(pending);
      if (stopRequested && !why) why = "Stopped by you.";
    }
  } finally {
    onStopWake = null;
    button.disabled = false;
    button.textContent = "Start";
    stopButton.style.display = "none";
    uiEnd(!!why);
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

// Import a .txt file into the used usernames or used wallets list (merged, duplicates skipped).
async function importFile(kind, input) {
  const msg = document.getElementById("impmsg");
  const file = input.files && input.files[0];
  input.value = "";
  if (!file) return;
  const say = (text, cls) => { msg.textContent = text; msg.className = cls || ""; };
  if (file.size > 1500000) { say("That file is too large. The limit is 1.5 MB.", "err"); return; }
  say("Importing...");
  try {
    const text = await file.text();
    const response = await fetch("/api/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, text })
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.proxyError || "HTTP " + response.status);
    let line = "Imported " + data.added + " new " + kind;
    if (data.existing) line += ", " + data.existing + " already there";
    if (data.invalid) line += ", " + data.invalid + " invalid";
    line += ". Total: " + data.total + ".";
    say(line, "ok");
    log("OK", "Import " + kind + ": " + line);
    await refreshUsername();
    await loadUsed();
    updateCount();
  } catch (error) {
    say("Import failed: " + error.message, "err");
    log("ERROR", "Import " + kind + " failed: " + error.message);
  }
}
document.getElementById("imp-usernames").addEventListener("change", (e) => importFile("usernames", e.target));
document.getElementById("imp-wallets").addEventListener("change", (e) => importFile("wallets", e.target));

refreshUsername();
</script>

</body>
</html>
'''.encode("utf-8")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


if PROXY_URL:
    _proxy_handlers = [urllib.request.ProxyHandler({"http": PROXY_URL, "https": PROXY_URL}), NoRedirect]
    if "--insecure" in ARGS:
        # Only for proxies that re-sign HTTPS (for example ScraperAPI proxy mode needs curl -k).
        # This turns OFF certificate checking for calls made through the proxy.
        _ctx = ssl.create_default_context()
        _ctx.check_hostname = False
        _ctx.verify_mode = ssl.CERT_NONE
        _proxy_handlers.append(urllib.request.HTTPSHandler(context=_ctx))
    OPENER = urllib.request.build_opener(*_proxy_handlers)
else:
    OPENER = urllib.request.build_opener(NoRedirect)

# "What is my IP" services, tried in order. Used to show which public IP the calls go out from.
IP_SOURCES = ("https://www.cloudflare.com/cdn-cgi/trace", "https://api.ipify.org")


def parse_ip(text):
    """The address from a trace page (ip=...) or a bare-address reply, else None."""
    found = re.search(r"^ip=(\S+)", text or "", re.M)
    candidate = found.group(1) if found else (text or "").strip()
    if "%" in candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def public_ip():
    """This machine's outgoing public IP right now, or None."""
    for url in IP_SOURCES:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "qyro-local-tool"})
            with OPENER.open(request, timeout=4) as response:
                address = parse_ip(response.read(2000).decode("ascii", "replace"))
            if address:
                return address
        except Exception:  # a failed IP lookup must never affect the real call
            pass
    return None


def start_ip_lookup():
    """Look the IP up alongside the real call. Returns a function that gives the result."""
    found = []
    worker = threading.Thread(target=lambda: found.append(public_ip()), daemon=True)
    worker.start()

    def result():
        worker.join(5)
        return found[0] if found else None

    return result


def log_call(label, address, via, outcome, started):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {label} | IP {address or 'unknown'} ({via}) | "
          f"{outcome} | {int((time.time() - started) * 1000)} ms", flush=True)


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
        path_only, _, query = self.path.partition("?")
        if path_only == "/api/usernames":
            limit = None
            for part in query.split("&"):
                if part.startswith("limit="):
                    try:
                        limit = max(0, int(part.split("=", 1)[1]))
                    except ValueError:
                        return self.reply(400, {"proxyError": "Invalid limit"})
            with POOL_LOCK:
                names = unused_names()
            total = len(names)
            if limit is not None:
                names = names[:limit]
            return self.reply(200, {"names": names, "remaining": total})
        if path_only == "/api/username":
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
        if self.path == "/api/import":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= IMPORT_LIMIT:
                    raise ValueError
                payload = json.loads(self.rfile.read(length))
                kind, text = payload.get("kind"), payload.get("text")
                if kind not in ("usernames", "wallets") or not isinstance(text, str):
                    raise ValueError
            except (ValueError, AttributeError):
                return self.reply(400, {"proxyError": "Invalid input"})
            with POOL_LOCK:
                return self.reply(200, import_items(kind, text))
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
        if WORKER_URL and WORKER_KEY:
            request.add_header("x-proxy-key", WORKER_KEY)
        if function_id == REGISTER_FN:
            label = f"Registration {data['address'][:8]}...{data['address'][-6:]} @{data['xUsername']}"
        else:
            label = f"Receipt lookup {data['receiptId'][:8]}"
        # Through the Worker, the site is called from the Worker's IP, which the Worker reports back.
        via = "worker" if WORKER_URL else ("proxy" if PROXY_URL else "direct")
        lookup_ip = None if WORKER_URL else start_ip_lookup()
        started = time.time()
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
                if WORKER_URL:
                    address = parse_ip(response.headers.get("x-egress-ip"))
                else:
                    address = lookup_ip()
                log_call(label, address, via, f"HTTP {response.getcode()}", started)
                self.reply(200, {
                    "ip": address,
                    "via": via,
                    "upstreamStatus": response.getcode(),
                    "body": body,
                    "released": limited,
                })
        except Exception as error:  # DNS, TLS, timeout, connection reset
            if claimed and not_delivered(error):
                release(*claimed)  # never reached the server, so wallet and username are still free
            address = lookup_ip() if lookup_ip else None
            log_call(label, address, via, f"FAILED {type(error).__name__}: {error}", started)
            self.reply(502, {"ip": address, "via": via, "proxyError": f"{type(error).__name__}: {error}"})


def check_network():
    """python3 qyro_server.py --check : can this machine reach qyrolabs.space?"""
    target = WORKER_URL or SITE
    host, _, port = target.split("//")[1].split("/")[0].partition(":")
    port = int(port) if port.isdigit() else 443
    print(f"Checking {host} from this machine...")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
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
        request = urllib.request.Request(target + ("/health" if WORKER_URL else "/"),
                                         headers={"User-Agent": "qyro-check"})
        with OPENER.open(request, timeout=15) as response:
            print(f"HTTPS GET {'/health' if WORKER_URL else '/'}: HTTP {response.getcode()}")
    except urllib.error.HTTPError as error:
        print(f"HTTPS GET: HTTP {error.code} (it answered, so it is reachable)")
    except Exception as error:
        print(f"HTTPS GET / FAILED: {type(error).__name__}: {error}")
        return
    print("RESULT: the Worker is reachable from this machine." if WORKER_URL else "RESULT: the site is reachable from this machine.")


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
    if WORKER_URL:
        print(f"Relay: ON. Registration and receipt calls go through {WORKER_URL}")
    elif PROXY_URL:
        print(f"Proxy: ON. Calls go through {PROXY_URL.split('@')[-1]}")
        if "--insecure" in ARGS:
            print("WARNING: --insecure is ON. HTTPS certificates are not checked for proxy calls.")
    else:
        print("Relay: OFF. Calls go directly from this machine to qyrolabs.space")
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
