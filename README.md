# balance-key-mismatch-alert

Find the wallets you can see but can never move.

If you run agents, bots or scripts across many wallets, sooner or later one
of them gets funded with an address whose private key you don't actually
hold — a regenerated wallet, a config pointing at the wrong address, a key
that never got saved. The balance sits there, visible on-chain, permanently
unspendable. This tool audits for exactly that: every address in your
registry whose on-chain balance is worth more than a threshold **and** whose
key you declare you don't hold gets flagged as stranded, loudly, before you
fund it further.

It is the audit-side companion to a verify-before-you-fund check: verify the
key *before* sending, audit for what's *already* stranded.

## How it works

1. You declare your wallets in `wallets.json`: address, a label, and
   `key_in_vault` — an explicit yes/no for "I hold this wallet's key".
2. The tool queries each address's ETH balance on Base via JSON-RPC
   (`eth_getBalance`, any endpoint — public default, override with
   `BASE_RPC_URL` or `--rpc`).
3. Any no-key wallet above the threshold (default $5 of ETH, priced via
   CoinGecko with an explicit fallback warning) is reported and appended to
   a JSONL alert log. Exit code 2 means "stranded funds found", so cron and
   CI can react.

## What it deliberately does NOT do

**It never looks for your keys.** Key coverage is declared by you in the
registry. An earlier internal version of this tool scanned `.env` files and
credential stores across the filesystem hunting for a key matching each
address — that pattern was removed on purpose: a script that walks your
disk collecting private keys is itself the kind of liability this tool
exists to prevent. If the registry says you hold the key, the tool trusts
the registry; keeping the registry honest is your job.

## Quick start

```bash
cp wallets.json.example wallets.json   # then edit in YOUR addresses
python3 balance-key-mismatch-alert.py
echo $?   # 0 = clean, 2 = stranded funds found, 1 = config error
```

Offline check of the alert logic (fake balances, no network):

```bash
python3 balance-key-mismatch-alert.py --self-test
```

## Config

| Setting | Source | Default |
|---|---|---|
| Registry path | `--config` / `WALLETS_CONFIG` | `./wallets.json` beside the script |
| RPC endpoint | `--rpc` / `BASE_RPC_URL` | `https://mainnet.base.org` |
| Threshold | `--threshold-usd` / `ALERT_THRESHOLD_USD` | `5` (USD of ETH) |
| ETH price | `--eth-price` | CoinGecko lookup, fallback $2500 **with a warning** |
| Alert log | `--log` / `ALERT_LOG` | `./alerts.jsonl` |

Registry entries are validated: real EVM addresses only, no zero address,
no duplicates, and `key_in_vault` must be an explicit boolean — a missing
flag is a config error, not a silent "no".

## Limits

- ETH balance on one chain (Base by default; any EVM RPC works for the
  chain that endpoint serves). Token balances are not checked.
- A failed balance query is reported as UNKNOWN and never counted as safe —
  but it also doesn't alert, so a dead RPC means a blind run, not a clean
  one. Watch the warnings.
- The USD threshold is only as good as the price feed; pass `--eth-price`
  for a deterministic run.
- Stdlib-only Python 3.10+, no dependencies.

## License

MIT — see `LICENSE`.
