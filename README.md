# Qyro registration tool (unofficial)

## Run (Termux)

Only one file is needed. The web page is built into `qyro_server.py`.

    pkg install python          # once
    python qyro_server.py       # prints http://127.0.0.1:8787

Open http://127.0.0.1:8787 in the phone browser, enter wallet + X username, tap Register.
Keep Termux open while using it. Stop with Ctrl+C. Different port: `python qyro_server.py 8788`.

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
