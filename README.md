# Qyro registration tool (unofficial)

## Run

The web page is built into `qyro_server.py`, and it needs only Python 3 (no extra packages).
After starting it, open **http://127.0.0.1:8787** in a browser, paste your wallets (one per line) and tap Start. X usernames are picked automatically.
Stop with Ctrl+C. To use another port: `python qyro_server.py 8788`.

By default the page is also reachable from other devices (`http://DEVICE_IP:8787`, on a VPS
`http://VPS_IP:8787`), with no password. To keep it on this device only, start it with
`python qyro_server.py --local`.

**Restart = just run it again.** If an older copy of this tool is already running on the same port,
`python qyro_server.py` first stops it, then starts a fresh one. Only a copy of this tool is stopped;
if some other program uses the port, you get a "port not available" message instead. (A copy
started before this feature existed cannot be stopped this way: stop it once with Ctrl+C or
`pkill -f qyro_server.py`.)

### Termux (Android)

    pkg update && pkg install git python    # once
    git clone https://github.com/mainnetwallet/qyro-tool.git
    cd qyro-tool
    python qyro_server.py

Keep Termux open while using it. To update later: `cd qyro-tool && git pull`.

### PC (Windows PowerShell)

    winget install Git.Git                   # once, if git is missing
    winget install Python.Python.3.12        # once, if python is missing
    # close and reopen PowerShell after installing, then:
    git clone https://github.com/mainnetwallet/qyro-tool.git
    cd qyro-tool
    python qyro_server.py

If `python` is not found, use `py qyro_server.py`. To update later: `cd qyro-tool; git pull`.

### Ubuntu VPS

Install and start (once):

    sudo apt update && sudo apt install -y git python3
    git clone https://github.com/mainnetwallet/qyro-tool.git
    cd qyro-tool
    python3 qyro_server.py

This one command is enough. Open **http://VPS_IP:8787** in any browser. There is no password, so
anyone who knows the IP and port can use it: open the firewall only for your own IP if you can
(below). To add a password anyway, start it with `QYRO_PASSWORD=yourpass python3 qyro_server.py`
(the browser then asks for it; any user name).

If the page does not load, open the port in the firewall. On the VPS:

    sudo ufw allow 8787/tcp

and also in your VPS provider's panel (security group / firewall) if it has one. Safer: allow only
your own IP, `sudo ufw allow from YOUR_IP to any port 8787 proto tcp`. Another port:
`python3 qyro_server.py 8788`.

Safest option: start with `python3 qyro_server.py --local` (this device only) and use an SSH tunnel
(run it on your own device, keep it open, then browse http://127.0.0.1:8787):

    ssh -L 8787:127.0.0.1:8787 youruser@VPS_IP

**Important:** the wallet loop runs in the browser page, not on the VPS. Keep the browser tab open
until the batch finishes. If you close it, the run stops; wallets already done stay recorded in
`used_wallets.txt` and are skipped next time.

Keep the server alive after you log out. Option A, tmux:

    sudo apt install -y tmux
    tmux new -s qyro
    python3 qyro_server.py
    # detach: press Ctrl+B, then D.   Come back later: tmux attach -t qyro

Option B, systemd (starts again after a reboot or crash). Run this inside the `qyro-tool` folder
as your normal user:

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
    sudo systemctl daemon-reload
    sudo systemctl enable --now qyro

Check it with `systemctl status qyro`, see logs with `journalctl -u qyro -f`.

Update later: `cd qyro-tool && git pull`, then run `python3 qyro_server.py` again (it stops
the old copy by itself), or `sudo systemctl restart qyro` if you use systemd. Note: running it by
hand while the systemd service is active replaces the service's copy, and systemd does not start it
again because it exited cleanly. Use `sudo systemctl restart qyro` to keep it under systemd.

### Without git (single file)

    curl -O https://raw.githubusercontent.com/mainnetwallet/qyro-tool/main/qyro_server.py
    python qyro_server.py

On Windows PowerShell use `curl.exe -O ...` (plain `curl` is an alias for another command there).

## X usernames (auto, one use each)

Put your X usernames in `X user name.txt`, one per line (an `@` is ignored). The page fills the
X Username field with the next unused one. When a registration is submitted, that username is
written to `used_usernames.txt` and is never offered or registered again. If the request fails
before it reaches the server (DNS error, connection refused), the username is released again.
A timeout counts as used, because the server may have stored it.

- Add more usernames: edit `X user name.txt` and restart the server.
- Free a username again by hand: delete its line from `used_usernames.txt`.
- `used_usernames.txt` is local only (git-ignored), so `git pull` will not touch it.

## Many wallets at once (each wallet used once)

Paste any number of wallet addresses into the box, one per line, and tap **Start**. The tool registers
them one after another, giving each wallet the next unused X username; verification of each
wallet runs in the background while the next one is registering. The progress list shows
the result per wallet. **Stop after current wallet** halts the run, and it also stops by itself if
3 wallets in a row are not VERIFIED (so a blocked site does not burn through your whole list).

Every wallet that was submitted is written to `used_wallets.txt`. If the same address shows up in a
later list, it is skipped. Invalid lines and duplicates in the box are skipped too. As with
usernames, a request that never reached the server (DNS error, connection refused) releases the
wallet and username again; a timeout counts as used.

To redo a wallet by hand, delete its line from `used_wallets.txt` (and its username from
`used_usernames.txt`). Both files are local only and git-ignored.

## Backup of used usernames and wallets

`used_usernames.txt` and `used_wallets.txt` are the only record of what was already registered.
They are git-ignored, so `git pull` keeps them, but deleting the folder or running
`rm -f used_*.txt` loses them. Back them up (run inside the tool folder):

```
mkdir -p ~/qyro-backup
cp used_usernames.txt used_wallets.txt ~/qyro-backup/
```

Easiest: in the page, tap **Download used X usernames** or **Download used wallets** (under the
username counter). The browser saves `used_usernames.txt` / `used_wallets.txt` to your phone.

Or copy by command. Keep dated copies:

```
mkdir -p ~/qyro-backup/$(date +%F) && cp used_*.txt ~/qyro-backup/$(date +%F)/
```

Restore:

```
cp ~/qyro-backup/used_usernames.txt ~/qyro-backup/used_wallets.txt ~/qyro-tool/
```

Copy from the VPS to your phone (run on the phone, replace `VPS_IP`):

```
scp root@VPS_IP:~/qyro-tool/used_*.txt ~/qyro-backup/
```

Copy from the phone to the VPS the other way round:

```
scp ~/qyro-tool/used_*.txt root@VPS_IP:~/qyro-tool/
```

Tip: back up after every batch. Receipt IDs are also in the page logs (**Copy** button).

## Troubleshooting

**"URLError: timed out" / "could not reach qyrolabs.space":** the machine running the server cannot
connect to the site. Test it on that machine:

    python3 qyro_server.py --check

It shows DNS, TCP and HTTPS results. If every connect fails, the network, a firewall or the site
itself is blocking that machine (this happens with some VPS ranges); the tool cannot work from there,
so use another server or run it on your phone or PC. In that case nothing was sent, so the wallet and
username are released again automatically (only a timeout while waiting for the site's answer counts
as used).

**"Copy" button on http://VPS_IP:** works through a fallback; browsers only allow the modern
clipboard API on https or localhost.

**Free a wallet or username by hand:** delete its line from `used_wallets.txt` / `used_usernames.txt`
(or delete the files to start fresh).

## Why a backend

The server reportedly answers 403 without `Origin: https://qyrolabs.space`, which a browser
page cannot set. The backend sets `Origin` and `Referer` to the site's own values, listens only
on 127.0.0.1, and forwards only the two functions below.

## Endpoints (POST https://qyrolabs.space/_serverFn/<id>)

| Purpose | id | input | used |
|---|---|---|---|
| Registration (write) | 47ce1ab0de6bb548a0389b52ddf4f8f1745f0c9aa1d2861218248eb44ba77321 | address, xUsername, receiptId | yes |
| Receipt / registration status | 017a8c071de4a0d86c526575b62c36117ab84d1f7f16df0b280aee4a97bbc3b2 | receiptId | yes |
| Season 01 eligibility | 2fd4b5113341bf76703358e42ee0fcb3d2881c877acc78b1ce119925434501e9 | address | no |
| Base allocation | 6241b492ccb92b52c48bba45948928d5e69bacbd7b2201f3d1555e2145d2294c | address | no |

Eligibility says nothing about registration, so it is not used for the status.

Source: third-party static analysis of the live bundle dated 2 Dec 2026,
https://github.com/didinska21/didinska-qyrolabs-eligibility (REA-FINDINGS.md, commit c5a4331).
Not confirmed by us against the live site. The IDs can change when the site redeploys.

## Statuses

- VERIFIED: the receipt lookup returned a record whose `wallet_address` and `x_username` both match.
- NOT REGISTERED: registration answered without error, yet the lookup returns no record for this
  receipt, the same answer as for a random ID. It is about this receipt, not every record for the wallet.
- UNCONFIRMED: everything else (errors, blocks, mismatch, unexpected format).

The Receipt ID is saved in the browser per wallet. Clicking Register again checks it first.
