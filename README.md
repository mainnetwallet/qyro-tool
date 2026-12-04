# Qyro Tool

Unofficial local web tool for registering wallets on [qyrolabs.space](https://qyrolabs.space) in batches.
Single file, Python 3 standard library only, no dependencies.

## Features

- Batch registration: paste wallets, one per line, and press **Start**.
- Pipelined: each wallet is verified in the background while the next one registers.
- Automatic X username assignment from a list, each username used once.
- Every registration is checked through a receipt lookup (`VERIFIED` / `NOT REGISTERED` / `UNCONFIRMED`).
- Used wallets and usernames are tracked and never submitted twice.
- Every call to the site shows the outgoing IP in the terminal and in the page.
- Download or import used usernames and wallets from **Settings** in the page.
- Stops automatically after 3 consecutive unverified wallets.

## Quick start

**1. Install and download**

```bash
git clone https://github.com/mainnetwallet/qyro-tool.git
cd qyro-tool
```

**2. Start the tool** (pick one)

Normal, direct connection:

```bash
python3 qyro_server.py --local
```

Through your Cloudflare Worker (hides your IP, see [Cloudflare Worker relay](#cloudflare-worker-relay-optional)):

```bash
python3 qyro_server.py --local \
  --worker https://quro.mainwalletbd.workers.dev
```

Through the Webshare HTTP proxy:

```bash
python3 qyro_server.py --local \
  --proxy http://evagoyjw:e0tw8yibx7pe@45.38.107.97:6014
```

Check the proxy first: `curl --proxy "http://evagoyjw:e0tw8yibx7pe@45.38.107.97:6014" https://ipv4.webshare.io/`
should print `45.38.107.97`. Without `--proxy`, the standard `HTTP_PROXY` / `HTTPS_PROXY` variables still work.

Through the ScraperAPI rotating proxy (new IP on every request, needs `--insecure`):

```bash
cd ~/qyro-tool
git pull
python3 qyro_server.py --local --insecure \
  --proxy http://scraperapi:5bf1ca22ff2da8a18f9d25921ba7bd74@proxy-server.scraperapi.com:8001
```

Check it first: `curl -x "http://scraperapi:5bf1ca22ff2da8a18f9d25921ba7bd74@proxy-server.scraperapi.com:8001" -k https://httpbin.org/ip`
should print a different IP each time.

Through the Rayobyte rotating residential proxy (new IP on every request, no `--insecure` needed):

```bash
cd ~/qyro-tool
python3 qyro_server.py --local \
  --proxy "http://j3i4tjjx10ki40p7:eff7a6wmO1F5pbh67dIEW7x8-country-US@us-east.gw.rayobyte.com:8000"
```

Some proxies re-sign HTTPS traffic (ScraperAPI proxy mode needs `curl -k`). For those, add `--insecure` after `--proxy`. This turns off certificate checking for proxy calls, so use it only with a proxy you trust.

**Windows (PowerShell)**

PowerShell does not use `\` for line breaks and has no `python3`. Use `python` and keep each command on one line. Install Python once, then close and reopen PowerShell:

```powershell
winget install Python.Python.3.12
python --version
```

Go to the folder:

```powershell
cd ~/qyro-tool
```

Run only **one** of 1 to 4 at a time.

1. No proxy:

```powershell
python qyro_server.py --local
```

2. No proxy, with `--insecure`:

```powershell
python qyro_server.py --local --insecure
```

3. ScraperAPI proxy, with `--insecure`:

```powershell
python qyro_server.py --local --insecure --proxy "http://scraperapi:5bf1ca22ff2da8a18f9d25921ba7bd74@proxy-server.scraperapi.com:8001"
```

4. Rayobyte proxy:

```powershell
python qyro_server.py --local --proxy "http://j3i4tjjx10ki40p7:eff7a6wmO1F5pbh67dIEW7x8-country-US@us-east.gw.rayobyte.com:8000"
```

To split a command over several lines, put a backtick `` ` `` at the end of each line, with no space after it:
Create acount free https://app.rayobyte.com/home
```powershell
python qyro_server.py --local `
  --proxy "http://j3i4tjjx10ki40p7:eff7a6wmO1F5pbh67dIEW7x8-country-US@us-east.gw.rayobyte.com:8000"
```

**3. Use it**

Open <http://127.0.0.1:8787>, paste wallets, press **Start**.
Stop the tool with `Ctrl+C`.

| Platform | Setup |
|---|---|
| Termux (Android) | `pkg update && pkg install git python` |
| Ubuntu / Debian | `sudo apt update && sudo apt install -y git python3` |
| Windows | `winget install Git.Git Python.Python.3.12`, then use `py qyro_server.py` |

Single file, no git: `curl -O https://raw.githubusercontent.com/mainnetwallet/qyro-tool/main/qyro_server.py`

## Usage

```
python3 qyro_server.py [PORT] [--local] [--check] [--ipv6]
```

| Option | Description |
|---|---|
| `PORT` | Listen port. Default `8787`. |
| `--local` | Listen on `127.0.0.1` only. Without it the page is reachable at `http://DEVICE_IP:PORT`. |
| `--check` | Test DNS, TCP and HTTPS access to qyrolabs.space from this machine, then exit. |
| `--ipv6` | Allow IPv6 for upstream connections. By default IPv4 is forced. |
| `--worker URL` | Send the two upstream calls through your own Cloudflare Worker (see below). `QYRO_WORKER_KEY` is optional. |

Environment: `QYRO_PASSWORD=secret` enables HTTP Basic auth (any user name).

Starting the tool again replaces an older copy on the same port.

## Data files

| File | Purpose | In git |
|---|---|---|
| `X user name.txt` | Username pool, one per line (`@` ignored). Edit and restart to add more. | yes |
| `used_usernames.txt` | Usernames already used. | no |
| `used_wallets.txt` | Wallets already submitted. | no |

A request that never reached the site (DNS error, connection refused) releases the wallet and
username again. A timeout counts as used, because the site may have stored it.
To redo an entry, delete its line from the matching `used_*.txt` file.

## Backup

`used_usernames.txt` and `used_wallets.txt` are the only record of finished work.
They survive `git pull`, but not `rm` or deleting the folder.

In the page, open **Settings** and use **Download used X usernames** and **Download used wallets**. To restore a backup (or move to another machine), use **Import used X usernames** and **Import used wallets** and pick the `.txt` file: new lines are merged in, duplicates and invalid lines are skipped. From a shell:

```bash
mkdir -p ~/qyro-backup/$(date +%F) && cp used_*.txt ~/qyro-backup/$(date +%F)/   # backup
cp ~/qyro-backup/<date>/used_*.txt ~/qyro-tool/                                  # restore
scp root@VPS_IP:~/qyro-tool/used_*.txt ~/qyro-backup/                            # VPS to local
```

## Running on a VPS

```bash
python3 qyro_server.py          # open http://VPS_IP:8787
sudo ufw allow 8787/tcp         # if the page does not load
```

The page has no password by default. Restrict the firewall to your own IP
(`sudo ufw allow from YOUR_IP to any port 8787 proto tcp`), set `QYRO_PASSWORD`, or keep it private
with `--local` and an SSH tunnel:

```bash
ssh -L 8787:127.0.0.1:8787 user@VPS_IP    # then open http://127.0.0.1:8787
```

The batch loop runs in the browser, so keep the tab open until it finishes.

**Keep it running**

```bash
tmux new -s qyro && python3 qyro_server.py    # detach: Ctrl+B, D   reattach: tmux attach -t qyro
```

systemd (run inside the `qyro-tool` folder):

```bash
sudo tee /etc/systemd/system/qyro.service > /dev/null <<EOF
[Unit]
Description=Qyro tool
After=network-online.target

[Service]
User=$USER
WorkingDirectory=$PWD
ExecStart=/usr/bin/python3 qyro_server.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload && sudo systemctl enable --now qyro
```

Update: `git pull`, then `sudo systemctl restart qyro` (or run the script again without systemd).

## Cloudflare Worker relay (optional)

Hides your own IP from the site: the two upstream calls go to your Worker, and the Worker calls
qyrolabs.space. `worker.js` only forwards the two Qyro calls. Without a `PROXY_KEY` secret the Worker is
open, so anyone who knows the URL can use it (and use up your free Cloudflare quota).
It is a privacy layer, not full anonymity: Cloudflare still sees your IP, and the site sees
Cloudflare's. It does not change or bypass the site's limits, and the tool still stops on
`RATE LIMITED`.

1. Cloudflare dashboard > Workers & Pages > Create > Worker. Paste `worker.js`, then Deploy.
2. Optional: Worker > Settings > Variables and Secrets > add a **Secret** named `PROXY_KEY` (a long random string) to keep it private.
3. Run the tool (with the same key as `QYRO_WORKER_KEY` only if you set `PROXY_KEY`):

```bash
python3 qyro_server.py --local --worker https://name.account.workers.dev
python3 qyro_server.py --check --worker https://name.account.workers.dev   # test the Worker
```

## Outgoing IP

Each registration and receipt lookup shows the public IP it went out from, in the terminal, in the
page logs and on the result row:

```
[2026-12-04 03:40:11] Registration 0x123456...abcdef @name | IP 203.0.113.7 (direct) | HTTP 200 | 412 ms
```

The IP comes from a "what is my IP" request (`www.cloudflare.com/cdn-cgi/trace`, then
`api.ipify.org`) made alongside the call. With `--worker`, the Worker makes that request and
reports its own outgoing IP; the address the site sees can differ, because Cloudflare picks it per
connection. **If your Worker was deployed from an older `worker.js`, paste the new one and Deploy
again, otherwise the IP shows as `unknown`.**

## Statuses

| Status | Meaning |
|---|---|
| `VERIFIED` | Receipt lookup returned a record matching both wallet and X username. |
| `NOT REGISTERED` | Registration answered without error, but the lookup has no record for this receipt. |
| `RATE LIMITED` | The site answered "Too many registrations". The run stops at once; the wallet and username are released. |
| `UNCONFIRMED` | Anything else: error, block, mismatch or unexpected response. |

The receipt ID is saved per wallet in the browser. Running a wallet again checks the saved receipt first.

## Troubleshooting

**`URLError: timed out` / cannot reach qyrolabs.space**
Run `python3 qyro_server.py --check` on the machine running the server. If TCP connect fails, the
network, a firewall or the site is blocking that machine (common with some VPS ranges). Use another
server, or run the tool on a phone or PC.

**Copy button does nothing over `http://`**
Browsers restrict the clipboard API to https and localhost. The tool falls back to a legacy copy method.

**Usernames ran out**
Add lines to `X user name.txt` and restart.

## How it works

The site rejects requests without `Origin: https://qyrolabs.space`, which a browser page cannot set.
The local server therefore forwards two calls and sets `Origin` and `Referer` itself.

| Purpose | Server function ID |
|---|---|
| Registration | `47ce1ab0de6bb548a0389b52ddf4f8f1745f0c9aa1d2861218248eb44ba77321` |
| Receipt lookup | `017a8c071de4a0d86c526575b62c36117ab84d1f7f16df0b280aee4a97bbc3b2` |

Endpoint: `POST https://qyrolabs.space/_serverFn/<id>`. IDs come from third-party analysis of the live
bundle ([source](https://github.com/didinska21/didinska-qyrolabs-eligibility)) and may change when the
site redeploys.

## Disclaimer

Unofficial and unaffiliated with Qyro Labs. Use at your own risk and follow the site's terms.
