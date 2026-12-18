"""Fetch one walletless SOL to USDC estimate using Bitpont's agentSolQuote API."""

import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPException, HTTPSConnection

SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
PATH = "/api/v1/agent/swap/solana/quote"
MAX_BYTES = 65_536


def _units(raw, decimals):
    if not isinstance(raw, str) or not re.fullmatch(r"0|[1-9][0-9]{0,19}", raw):
        raise ValueError("Invalid token base units")
    return Decimal(raw).scaleb(-decimals)


def _fee_note(data):
    fee = data.get("fee")
    if not isinstance(fee, dict) or type(data.get("feeReady")) is not bool:
        raise ValueError("Missing quote fee information")
    side = fee.get("side")
    source = fee.get("amountSource")
    if side not in ("input", "output") or source not in ("provider", "input-estimate", "output-estimate"):
        raise ValueError("Invalid fee side or source")
    mint, symbol, decimals = (SOL, "SOL", 9) if side == "input" else (USDC, "USDC", 6)
    if fee.get("mint") != mint:
        raise ValueError("Fee mint does not match the reported side")
    amount = _units(fee.get("amount"), decimals)
    status = "ready" if data["feeReady"] else "not ready"
    return f"{amount:f} {symbol} ({side}, {source}, collection {status})"


def fetch_quote(size: int) -> dict:
    """Return one observed estimate or raise ValueError. Never sign, prepare or submit."""
    if type(size) is not int or size not in (1, 10):
        raise ValueError("Expected 1 or 10 SOL")
    params = {"inputMint": SOL, "outputMint": USDC, "amount": str(size * 10**9), "slippageBps": 50}
    conn = HTTPSConnection("www.bitpont.com", timeout=10)
    try:
        # http.client never follows redirects. Only this fixed quote endpoint is called.
        conn.request("POST", PATH, json.dumps(params), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"Bitpont quote returned HTTP {response.status}")
        raw = response.read(MAX_BYTES + 1)
        observed = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        if len(raw) > MAX_BYTES:
            raise ValueError("Oversized quote response")
        result = json.loads(raw)
    except (OSError, HTTPException, json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise ValueError(f"Bitpont quote failed ({type(exc).__name__})") from exc
    finally:
        conn.close()

    if not isinstance(result, dict) or result.get("error") or not isinstance(result.get("requestId"), str):
        raise ValueError("Invalid quote response")
    # A recent local receipt time cannot make partial or stale data current.
    if result.get("state") != "available":
        raise ValueError("Expected an available quote. Capture a fresh book before trying again.")
    data = result.get("data")
    if not isinstance(data, dict) or data.get("submitted") is not False:
        raise ValueError("Expected an unsubmitted quote")
    if any(data.get(k) != v for k, v in params.items()):
        raise ValueError("Quote differs from requested pair, size or slippage")
    expected = _units(data.get("outAmount"), 6)
    minimum = _units(data.get("minOut"), 6)
    if not 0 < minimum <= expected:
        raise ValueError("Invalid quote amounts")
    return {
        "sol": str(size),
        "observed_at": observed,
        "out_usdc": format(expected, "f"),
        "min_usdc": format(minimum, "f"),
        "fee_note": _fee_note(data),
    }
