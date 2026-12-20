"""Read-only comparison of a Hummingbot bid snapshot and two SOL quotes."""

import argparse
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from solana_quote import fetch_quote

MAX_AGE = 30  # Local observation age in seconds, not a quote validity period.
SIZES = (1, 10)


def number(value, *, allow_zero=False):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,12})?", value):
        raise ValueError("Use unsigned decimal strings with up to 12 digits on either side")
    result = Decimal(value)
    if not allow_zero and result == 0:
        raise ValueError("Expected a positive amount")
    return result


def timestamp(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("Expected an ISO 8601 UTC timestamp ending in Z")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def age(record, now):
    seconds = (now - timestamp(record["observed_at"])).total_seconds()
    if seconds < 0:
        raise ValueError("Observation is in the future, check the clock")
    return seconds


def levels(book):
    if book["pair"] != "SOL-USDC" or book["venue"] != "binance_paper_trade":
        raise ValueError("Expected a binance_paper_trade SOL-USDC snapshot")
    rows = book["bids"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 50:
        raise ValueError("Expected 1 to 50 bid levels")
    bids = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError("Expected [price, size] for each bid")
        price, amount = map(number, row)
        if bids and price >= bids[-1][0]:
            raise ValueError("Bids must be in strictly descending price order")
        bids.append((price, amount))
    return bids


def walk(bids, size):
    remaining = Decimal(size)
    fills = []
    for price, available in bids:
        used = min(remaining, available)
        fills.append((price, used))
        remaining -= used
        if not remaining:
            return fills
    return None  # Never extrapolate, even for the final fraction.


def fee_rate(raw):
    bps = number(raw, allow_zero=True)
    if bps >= 10000:
        raise ValueError("Taker fee must be below 10000 basis points")
    return bps / 10000


def report(book, quotes, taker_bps, now):
    bids = levels(book)
    book_age = age(book, now)
    rate = fee_rate(taker_bps)
    if not isinstance(quotes, list) or len(quotes) != 2 or [q["sol"] for q in quotes] != ["1", "10"]:
        raise ValueError("Expected one quote for 1 SOL followed by one for 10 SOL")
    lines = [f"Binance paper book at {book['observed_at']} (age {book_age:.3f}s). "
             f"Assumed taker fee {taker_bps} bps in USDC."]
    for size, quote in zip(SIZES, quotes):
        quote_age = age(quote, now)
        out, floor = number(quote["out_usdc"]), number(quote["min_usdc"])
        if floor > out:
            raise ValueError("Quote minimum exceeds expected output")
        lines.extend(["", f"{size} SOL | Bitpont at {quote['observed_at']} (age {quote_age:.3f}s)",
                      f"  Quoted {out:.6f} USDC, minOut {floor:.6f} USDC",
                      f"  Reported fee: {quote['fee_note']}"])
        reasons = []
        # The first live quote can expire while we wait for the second one.
        deadline = quote.get("review_until_ms")
        if deadline is not None and int(now.timestamp() * 1000) >= deadline:
            reasons.append("Quote expired.")
        if max(book_age, quote_age) > MAX_AGE:
            reasons.append(f"Stale observation (over {MAX_AGE}s).")
        fills = walk(bids, size)
        if fills is None:
            reasons.append("Insufficient recorded bids.")
        else:
            gross = sum(price * amount for price, amount in fills)
            fee = gross * rate
            lines.append("  Bids used (SOL @ USDC): " + ", ".join(f"{a:f} @ {p:f}" for p, a in fills))
            lines.append(f"  Gross {gross:.6f} - taker fee {fee:.6f} = {gross - fee:.6f} USDC")
            if not reasons:
                lines.append(f"  Quoted output minus book after fee: {out - (gross - fee):+.6f} USDC")
        if reasons:
            lines.append("  " + " ".join(reasons) + " Difference withheld.")
    lines.extend(["", "Estimates only. Network, transfer and account costs are excluded.",
                  "Observation times are local. Quotes and fills are not guaranteed."])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", type=Path, help="Local JSON fixture, no network")
    mode.add_argument("--book", type=Path, help="Hummingbot snapshot. Requests two Bitpont quotes")
    parser.add_argument("--taker-bps", help="Assumed fee in basis points, required with --book")
    args = parser.parse_args()
    try:
        if args.replay:
            if args.taker_bps is not None:
                parser.error("Set taker_bps inside the replay file")
            data = json.loads(args.replay.read_text(encoding="utf-8"))
            result = report(data["book"], data["quotes"], data["taker_bps"], timestamp(data["as_of"]))
            print("OFFLINE REPLAY as of", data["as_of"])
        else:
            if args.taker_bps is None:
                parser.error("--book requires --taker-bps")
            fee_rate(args.taker_bps)
            book = json.loads(args.book.read_text(encoding="utf-8"))
            levels(book)
            quotes = []
            for size in SIZES:
                if age(book, datetime.now(timezone.utc)) > MAX_AGE:
                    skipped = "Remaining quotes skipped." if quotes else "No quotes requested."
                    parser.error(f"Book older than {MAX_AGE}s. Capture a new snapshot. {skipped}")
                quotes.append(fetch_quote(size))
            result = report(book, quotes, args.taker_bps, datetime.now(timezone.utc))
        print(result)
    except (OSError, KeyError, ValueError, TypeError, RecursionError) as exc:
        parser.error(f"Cannot compare: {exc}")


if __name__ == "__main__":
    main()
