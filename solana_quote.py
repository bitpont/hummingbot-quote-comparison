"""Fetch one walletless SOL to USDC estimate using Bitpont's solQuote API."""

import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPException, HTTPSConnection

SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
PATH = "/api/v1/agent/swap/solana/quote"
MAX_BYTES = 65_536
# The hosted solQuote schema fixes the fee rate and treasury authority for this pair.
TREASURY = "Dy1rNjNSqYNtdCj2YqKFLp4uytBXEUW712PGatynn74H"
SOL_ACCOUNT = "B3HiHN6tDz2frTVYCn29fcS8n1qV1jmR3Q27PPhvqrzh"
USDC_ACCOUNT = "3jxYbKdyyVvnucTBMnUEXGiK6BCJvFHuDUcJx9qUCptA"
FEE_BPS = 40
SLIPPAGE_BPS = 50


def _units(raw, decimals):
    if not isinstance(raw, str) or not re.fullmatch(r"0|[1-9][0-9]{0,19}", raw):
        raise ValueError("Invalid token base units")
    if int(raw) >= 2**64:
        raise ValueError("Token amount exceeds the SPL unsigned 64-bit range")
    return Decimal(raw).scaleb(-decimals)


def _fee_note(data):
    fee = data.get("fee")
    if not isinstance(fee, dict) or type(data.get("feeReady")) is not bool:
        raise ValueError("Missing quote fee information")
    side = fee.get("side")
    source = fee.get("amountSource")
    if fee.get("recipient") != TREASURY or any(
        type(fee.get(key)) is not int or fee[key] != FEE_BPS for key in ("feeBps", "bps")
    ):
        raise ValueError("Unexpected Bitpont fee terms")
    if side not in ("input", "output") or source not in ("provider", f"{side}-estimate"):
        raise ValueError("Invalid fee side or source")
    mint, symbol, decimals = (SOL, "SOL", 9) if side == "input" else (USDC, "USDC", 6)
    if fee.get("mint") != mint:
        raise ValueError("Fee mint does not match the reported side")
    amount = _units(fee.get("amount"), decimals)
    state = fee.get("collectionAccountState")
    account = fee.get("account")
    if state not in ("ready", "missing", "invalid", "unavailable") or "account" not in fee:
        raise ValueError("Missing or invalid fee collection details")
    expected_account = SOL_ACCOUNT if side == "input" else USDC_ACCOUNT
    if account is not None and account != expected_account:
        raise ValueError("Invalid collection account")
    if (state == "ready" and not account) or data["feeReady"] != (state == "ready" and amount > 0):
        raise ValueError("Inconsistent fee collection status")
    # outAmount is net. Only output-side rounding can vary by one base unit.
    if side == "input":
        expected = int(data["amount"]) * FEE_BPS // 10_000
    else:
        expected = int(data["outAmount"]) * FEE_BPS // (10_000 - FEE_BPS)
    if abs(int(fee["amount"]) - expected) > (0 if side == "input" else 1):
        raise ValueError("Invalid fee amount")
    status = "ready" if data["feeReady"] else "not ready"
    return f"{amount:f} {symbol} ({side}, {source}, collection {status})"


def _check_current(item, now_ms):
    unavailable = ("degraded", "partial", "stale", "expired", "unavailable", "error", "pending")
    flags = ("stale", "partial", "isPartial", "degraded", "expired", "submitted", "executable")
    if (item.get("error") is not None or item.get("state", "available") != "available"
            or item.get("available") is False or item.get("status") in unavailable
            or item.get("freshness") in unavailable or any(item.get(k) for k in flags)):
        raise ValueError("Expected an available quote. Capture a fresh book before trying again.")
    # Local policy for this live comparison. Allow for clock skew ahead of the client.
    served, expiry = item.get("servedAt"), item.get("expiresAt")
    if served is not None and (type(served) is not int or not now_ms - 20_000 < served <= now_ms + 30_000):
        raise ValueError("Invalid quote time")
    if expiry is not None and (type(expiry) is not int or expiry <= max(now_ms, served or 0)):
        raise ValueError("Expired quote")
    deadline = min(now_ms, served if served is not None else now_ms) + 20_000
    return min(deadline, expiry) if expiry is not None else deadline


def fetch_quote(size: int) -> dict:
    """Return one observed estimate or raise ValueError. Never sign, prepare or submit."""
    if type(size) is not int or size not in (1, 10):
        raise ValueError("Expected 1 or 10 SOL")
    params = {"inputMint": SOL, "outputMint": USDC, "amount": str(size * 10**9), "slippageBps": SLIPPAGE_BPS}
    conn = HTTPSConnection("www.bitpont.com", timeout=10)
    try:
        # http.client never follows redirects. Only this fixed quote endpoint is called.
        conn.request("POST", PATH, json.dumps(params), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"Bitpont quote returned HTTP {response.status}")
        raw = response.read(MAX_BYTES + 1)
        observed = datetime.now(timezone.utc)
        if len(raw) > MAX_BYTES:
            raise ValueError("Oversized quote response")
        # A bounded read may return valid JSON before the declared HTTP body is complete.
        if response.length:
            raise ValueError("Incomplete quote response")
        result = json.loads(raw)
    except (OSError, HTTPException, json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise ValueError(f"Bitpont quote failed ({type(exc).__name__})") from exc
    finally:
        conn.close()

    if (not isinstance(result, dict) or result.get("state") != "available"
            or not isinstance(result.get("requestId"), str) or not result["requestId"].strip()):
        raise ValueError("Expected an available quote with a request ID")
    data = result.get("data")
    if not isinstance(data, dict) or data.get("submitted") is not False:
        raise ValueError("Expected an unsubmitted quote")
    now_ms = int(observed.timestamp() * 1000)
    review_until = min(_check_current(result, now_ms), _check_current(data, now_ms))
    if type(data.get("slippageBps")) is not int or any(data.get(k) != v for k, v in params.items()):
        raise ValueError("Quote differs from requested pair, size or slippage")
    expected = _units(data.get("outAmount"), 6)
    minimum = _units(data.get("minOut"), 6)
    if not 0 < minimum <= expected:
        raise ValueError("Invalid quote amounts")
    # The quoted minimum may round down to the next whole USDC base unit.
    if int(data["minOut"]) < int(data["outAmount"]) * (10_000 - SLIPPAGE_BPS) // 10_000:
        raise ValueError("Quote minimum below the requested tolerance")
    return {
        "sol": str(size),
        "review_until_ms": review_until,
        "observed_at": observed.isoformat().replace("+00:00", "Z"),
        "out_usdc": format(expected, "f"),
        "min_usdc": format(minimum, "f"),
        "fee_note": _fee_note(data),
    }
