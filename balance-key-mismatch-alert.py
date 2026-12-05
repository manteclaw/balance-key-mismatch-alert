#!/usr/bin/env python3
"""
Balance-Key Mismatch Alert — find stranded funds before they strand you.

Reads a user-supplied wallet registry (wallets.json), checks each address's
ETH balance on Base via a public JSON-RPC endpoint, and alerts when an
address holds more than a threshold value but the registry says you do NOT
hold its key. Funds in a wallet whose key you don't control are funds you
can see but never move — this tool exists to surface them while recovery
is still possible.

Key coverage is DECLARED in the registry, never discovered: this tool does
not scan .env files, credential stores, or the filesystem hunting for
private keys. (An earlier internal version did exactly that; a key-hunting
scanner is itself a liability, so the pattern was removed by design.)

Config:
    wallets.json          {"wallets": [{"address": "0x...", "label": "...",
                                        "key_in_vault": true|false}, ...]}
                          Path from --config, else $WALLETS_CONFIG, else
                          ./wallets.json next to this script.
    BASE_RPC_URL          JSON-RPC endpoint (default https://mainnet.base.org)
    ALERT_THRESHOLD_USD   Alert threshold in USD (default 5)
    ALERT_LOG             JSONL alert log path (default ./alerts.jsonl)

Usage:
    python3 balance-key-mismatch-alert.py [--config wallets.json]
                                          [--rpc URL] [--threshold-usd 5]
                                          [--eth-price 3200] [--self-test]

Exit codes: 0 = no stranded funds found, 2 = one or more alerts,
            1 = configuration / usage error.
"""

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
ADDRESS_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
DEFAULT_RPC = "https://mainnet.base.org"
PRICE_API = "https://api.coingecko.com/api/v3/simple/price?ids=ethereum&vs_currencies=usd"
FALLBACK_ETH_PRICE = 2500.0


def load_registry(config_path: Path) -> list[dict]:
    """Load and validate the wallet registry. Raises ValueError on problems."""
    if not config_path.exists():
        raise ValueError(
            f"wallet registry not found: {config_path}\n"
            "Create one from wallets.json.example — addresses and key coverage "
            "are declared by you, never scanned for."
        )
    try:
        data = json.loads(config_path.read_text())
    except json.JSONDecodeError as e:
        raise ValueError(f"wallet registry is not valid JSON: {e}") from e
    wallets = data.get("wallets")
    if not isinstance(wallets, list) or not wallets:
        raise ValueError("wallet registry must contain a non-empty 'wallets' list")
    seen = set()
    for i, entry in enumerate(wallets):
        if not isinstance(entry, dict):
            raise ValueError(f"wallets[{i}] is not an object")
        addr = entry.get("address", "")
        if not ADDRESS_RE.match(addr):
            raise ValueError(f"wallets[{i}].address is not a valid EVM address: {addr!r}")
        addr = addr.lower()
        if addr == ZERO_ADDRESS:
            raise ValueError(f"wallets[{i}] is the zero address — not a real wallet")
        if addr in seen:
            raise ValueError(f"duplicate address in registry: {addr}")
        seen.add(addr)
        if not isinstance(entry.get("key_in_vault"), bool):
            raise ValueError(
                f"wallets[{i}].key_in_vault must be true or false — declare "
                "explicitly whether you hold this wallet's key"
            )
        entry["address"] = addr
    return wallets


def get_eth_price_usd(explicit: float | None) -> float:
    """ETH price in USD: explicit value wins; else CoinGecko; else fallback
    (with a warning — the original version silently used the fallback, which
    could quietly move the alert threshold)."""
    if explicit is not None:
        return explicit
    try:
        req = urllib.request.Request(PRICE_API, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read())
            return float(data["ethereum"]["usd"])
    except Exception as e:
        print(f"[balance-alert] WARN: price lookup failed ({e}); "
              f"using fallback ${FALLBACK_ETH_PRICE:.2f} — threshold is approximate",
              file=sys.stderr)
        return FALLBACK_ETH_PRICE


def get_eth_balance(address: str, rpc_url: str) -> float | None:
    """ETH balance via eth_getBalance. Returns None on query failure —
    a failed query must never be reported as a zero balance (the original
    version returned 0.0 on error, which reads as 'safe' when it is not)."""
    payload = json.dumps({
        "jsonrpc": "2.0", "id": 1,
        "method": "eth_getBalance",
        "params": [address, "latest"],
    }).encode()
    req = urllib.request.Request(rpc_url, data=payload,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        if "error" in data:
            print(f"  [WARN] RPC error for {address}: {data['error']}", file=sys.stderr)
            return None
        return int(data.get("result", "0x0"), 16) / 1e18
    except Exception as e:
        print(f"  [WARN] Balance query failed for {address}: {e}", file=sys.stderr)
        return None


def audit(wallets: list[dict], rpc_url: str, threshold_usd: float,
          eth_price: float, balance_fn=get_eth_balance) -> list[dict]:
    """Check every registry wallet; return the list of alert dicts."""
    eth_threshold = threshold_usd / eth_price if eth_price > 0 else float("inf")
    print(f"[balance-alert] ETH price: ${eth_price:.2f} | "
          f"Alert threshold: {eth_threshold:.6f} ETH (${threshold_usd:.2f})")
    alerts = []
    for entry in wallets:
        addr = entry["address"]
        label = entry.get("label", "")
        bal = balance_fn(addr, rpc_url)
        if bal is None:
            print(f"  {addr}: balance UNKNOWN (query failed) — not counted as safe")
            continue
        usd_value = bal * eth_price
        if not entry["key_in_vault"] and bal > eth_threshold:
            msg = (
                f"STRANDED FUNDS: {addr} ({label})\n"
                f"   Balance: {bal:.6f} ETH (${usd_value:.2f})\n"
                f"   KEY NOT HELD: registry declares no key for this wallet\n"
                f"   Action: recover the key from your vault/backup, or accept the loss"
            )
            print(f"[balance-alert] {msg}")
            alerts.append({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "level": "CRITICAL",
                "address": addr,
                "label": label,
                "balance_eth": bal,
                "balance_usd": round(usd_value, 2),
                "reason": "key_not_held",
                "message": msg,
            })
        else:
            key_state = "key held" if entry["key_in_vault"] else "no key, below threshold"
            print(f"  {addr}: {bal:.6f} ETH (${usd_value:.2f}) — OK ({key_state})")
    return alerts


def self_test() -> int:
    """Offline test: fake balances exercise the alert logic end to end."""
    wallets = [
        {"address": "0x1111111111111111111111111111111111111111",
         "label": "stranded", "key_in_vault": False},
        {"address": "0x2222222222222222222222222222222222222222",
         "label": "mine", "key_in_vault": True},
        {"address": "0x3333333333333333333333333333333333333333",
         "label": "dust-no-key", "key_in_vault": False},
        {"address": "0x4444444444444444444444444444444444444444",
         "label": "query-fails", "key_in_vault": False},
    ]
    fake = {
        "0x1111111111111111111111111111111111111111": 1.0,    # $2500, no key -> alert
        "0x2222222222222222222222222222222222222222": 1.0,    # key held -> ok
        "0x3333333333333333333333333333333333333333": 0.0001,  # below $5 -> ok
        "0x4444444444444444444444444444444444444444": None,   # failed query -> skipped
    }
    alerts = audit(wallets, "self-test", 5.0, 2500.0,
                   balance_fn=lambda a, _r: fake[a])
    assert len(alerts) == 1 and alerts[0]["label"] == "stranded", alerts
    # Registry validation: zero address and missing key flag must be rejected
    for bad in (
        {"wallets": [{"address": ZERO_ADDRESS, "key_in_vault": True}]},
        {"wallets": [{"address": "0x1111111111111111111111111111111111111111"}]},
    ):
        p = Path(__file__).with_name(".selftest-wallets.json")
        p.write_text(json.dumps(bad))
        try:
            load_registry(p)
            raise AssertionError(f"bad registry accepted: {bad}")
        except ValueError:
            pass
        finally:
            p.unlink(missing_ok=True)
    print("[balance-alert] self-test PASSED")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Audit declared wallets for stranded funds.")
    ap.add_argument("--config", default=os.environ.get(
        "WALLETS_CONFIG", str(Path(__file__).resolve().parent / "wallets.json")))
    ap.add_argument("--rpc", default=os.environ.get("BASE_RPC_URL", DEFAULT_RPC))
    ap.add_argument("--threshold-usd", type=float,
                    default=float(os.environ.get("ALERT_THRESHOLD_USD", "5")))
    ap.add_argument("--eth-price", type=float, default=None,
                    help="skip the price lookup and use this ETH/USD price")
    ap.add_argument("--log", default=os.environ.get(
        "ALERT_LOG", str(Path(__file__).resolve().parent / "alerts.jsonl")))
    ap.add_argument("--self-test", action="store_true",
                    help="run offline tests with fake balances and exit")
    args = ap.parse_args(argv)

    if args.self_test:
        return self_test()

    try:
        wallets = load_registry(Path(args.config))
    except ValueError as e:
        print(f"[balance-alert] ERROR: {e}", file=sys.stderr)
        return 1

    eth_price = get_eth_price_usd(args.eth_price)
    alerts = audit(wallets, args.rpc, args.threshold_usd, eth_price)

    if alerts:
        log_path = Path(args.log)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a") as fh:
            for alert in alerts:
                fh.write(json.dumps(alert) + "\n")
    print(f"[balance-alert] Done. {len(alerts)} alert(s). Log: {args.log}")
    return 2 if alerts else 0


if __name__ == "__main__":
    sys.exit(main())
