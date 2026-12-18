"""Log one read-only SOL-USDC bid snapshot in Hummingbot v2.18.0.

Copy this file to scripts/ before starting the paper client. If the client
is already open, restart it after copying the file. In Hummingbot, run
`create --v2-config capture_sol_bids`, then `start --v2 <saved_config.yml>`.
Use an empty controllers_config. Set BITPONT_BOOK_DIR before starting the
client to export book.json in an existing absolute directory. Otherwise
copy the JSON object from the INFO log. Run `stop` and restart to sample again.

observed_at is the local UTC observation time. Each [price, amount] is a
full bid level in USDC per SOL and SOL. The last level may exceed the target.
If the recorded levels cover less than 10 SOL, reject unsupported sizes.
"""

import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

from hummingbot.strategy.strategy_v2_base import StrategyV2Base, StrategyV2ConfigBase

VENUE = "binance_paper_trade"
PAIR = "SOL-USDC"
TARGET_SOL = Decimal("10")
MAX_LEVELS = 50


def export_book(directory, line):
    """Publish a complete file without replacing an earlier observation."""
    directory = Path(directory)
    if not directory.is_absolute():
        raise ValueError("BITPONT_BOOK_DIR must be an absolute directory.")
    staged = NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                prefix=".bitpont-book-", delete=False)
    try:
        with staged:
            staged.write(line + "\n")
        # A hard link publishes the closed file in one step and fails if
        # book.json already exists, even if another capture just created it.
        os.link(staged.name, directory / "book.json")
    finally:
        Path(staged.name).unlink(missing_ok=True)


class CaptureSolBidsConfig(StrategyV2ConfigBase):
    script_file_name: str = os.path.basename(__file__)
    controllers_config: list[str] = []

    def load_controller_configs(self):
        if self.controllers_config:
            raise ValueError("This read-only script requires an empty controllers_config.")
        return []

    def update_markets(self, markets):
        markets[VENUE] = {PAIR}
        return markets


class CaptureSolBids(StrategyV2Base):
    _captured = False

    def on_tick(self):
        if self._captured:
            return
        exchange = self.connectors[VENUE]
        if not exchange.ready:
            return
        try:
            book = exchange.get_order_book(PAIR)
        except (KeyError, ValueError):
            # The book can disappear temporarily during a reconnect.
            return

        # Paper trading's CompositeOrderBook can subtract simulated fills.
        # Read the underlying market levels when that accessor is available.
        read_bids = getattr(book, "original_bid_entries", None) or book.bid_entries
        observed_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        bids = []
        total = Decimal(0)
        previous = Decimal("Infinity")
        for row in islice(read_bids(), MAX_LEVELS):
            price, amount = Decimal(str(row.price)), Decimal(str(row.amount))
            if not (price.is_finite() and amount.is_finite() and 0 < price < previous and amount > 0):
                return  # Discard this sample and retry on the next tick.
            bids.append([format(price, "f"), format(amount, "f")])
            previous = price
            total += amount
            if total >= TARGET_SOL:
                break
        if not bids:
            return

        snapshot = {
            "pair": PAIR,
            "observed_at": observed_at.replace("+00:00", "Z"),
            "bids": bids,
            "venue": VENUE,
        }
        line = json.dumps(snapshot, separators=(",", ":"))
        self.logger().info(line)
        self._captured = True
        directory = os.environ.get("BITPONT_BOOK_DIR")
        if not directory:
            return
        try:
            export_book(directory, line)
        except FileExistsError:
            self.logger().warning("Existing book.json left unchanged. Use the logged snapshot.")
        except (OSError, ValueError) as exc:
            self.logger().warning(
                f"Cannot confirm book.json export ({type(exc).__name__}). "
                "Check BITPONT_BOOK_DIR and use the logged snapshot."
            )
        else:
            self.logger().info("Saved book.json in BITPONT_BOOK_DIR.")
