"""Log one read-only SOL-USDC bid snapshot in Hummingbot v2.18.0.

Copy this file to scripts/ before starting the paper client. If the client
is already open, restart it after copying the file. In Hummingbot, run
`create --v2-config capture_sol_bids`, then `start --v2 <saved_config.yml>`.
Use an empty controllers_config. Copy the JSON object from the INFO log,
omitting the log prefix, then run `stop`. Restart to sample again.

observed_at is the local UTC observation time. Each [price, amount] is a
full bid level in USDC per SOL and SOL. The last level may exceed the target.
If the recorded levels cover less than 10 SOL, reject unsupported sizes.
"""

import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from itertools import islice

from hummingbot.strategy.strategy_v2_base import StrategyV2Base, StrategyV2ConfigBase

VENUE = "binance_paper_trade"
PAIR = "SOL-USDC"
TARGET_SOL = Decimal("10")
MAX_LEVELS = 50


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
        self.logger().info(json.dumps(snapshot, separators=(",", ":")))
        self._captured = True
