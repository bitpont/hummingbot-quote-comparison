# Comparing SOL quotes with a Hummingbot order book

How much USDC would a sale of 1 SOL or 10 SOL return at the bids you can see? This example walks the same Hummingbot snapshot twice, applies a taker fee you specify and compares each result with the corresponding [Bitpont](https://www.bitpont.com/swap/sol/usdc/) estimate on Solana.

The scripts read market data and can optionally save a local snapshot. They never accept keys, connect a wallet, post an order, build a transaction or sign one. The included replay runs entirely offline.

To review the inputs before running the comparison, [open the Solana quote example](https://www.bitpont.com/help/ai-agents/swaps-and-limit-orders/#field-example) on Bitpont.com. In [hosted Bitpont MCP](https://www.bitpont.com/help/ai-agents/connect-bitpont-mcp/), use `bitpont_getTool` to inspect `bitpont_solQuote`. Check the two mint addresses, amount in lamports and slippage in basis points. This lookup does not request a quote or send your order book.

## Try it in a minute

Use Python 3.10 or later in this directory. The replay and tests need only the standard library.

```sh
python3 compare.py --replay example.json
python3 -m unittest -v
```

All figures below are **synthetic**. The first two SOL have bids at 100.00. The next three have bids at 99.90. A sale of ten needs five more at 99.70. Taking the best bid for all ten would overstate gross proceeds by 1.80 USDC.

| SOL sold | Book gross | Assumed fee (10 bps) | Book after fee | Quote output | Quote minus book after fee |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 100.0000 | 0.1000 | 99.9000 | 99.8500 | −0.0500 |
| 10 | 998.2000 | 0.9982 | 997.2018 | 997.5000 | +0.2982 |

The sign changes because the larger hypothetical sale consumes deeper bids. Each size starts from the original book. Neither row predicts an actual fill. To see the depth check, remove the last bid in a copy of [example.json](example.json) and replay it. Only the smaller sale will have a difference.

## Use your own observation

The book must be at most 30 seconds old when each quote request starts. To save time, prepare the comparison command in a second terminal and enable direct export before starting Hummingbot.

### Choose where the snapshot goes

By default the capture script logs a single JSON object. For **direct export**, run this command in the comparison repository, then launch the paper client from the same shell so it inherits the setting.

```sh
export BITPONT_BOOK_DIR="$PWD"
```

In PowerShell use `$env:BITPONT_BOOK_DIR = (Get-Location).Path`. You can also set the variable to another existing, writable absolute directory. For a container, set it inside the container to a directory mounted on the host. Pass the corresponding host path to `--book`.

The script writes the snapshot to a temporary file, closes it and creates `book.json` using a hard link. It never replaces an existing file. If the directory is missing, hard links are unsupported or the name is taken, check the warning and use the logged JSON instead. Treat any existing `book.json` as an older observation. There are no automatic retries.

### Capture and compare

1. In a clean [Hummingbot v2.18.0](https://github.com/hummingbot/hummingbot/tree/v2.18.0) paper instance, copy only [capture_sol_bids.py](capture_sol_bids.py) into `scripts/` before starting the client. Restart an already running client to pick up the script and environment. Leave Binance in the paper trading settings. Public SOL-USDC data must be available.
2. Run `create --v2-config capture_sol_bids` in Hummingbot. Keep the controller list empty. Save the configuration, then run `start --v2 <saved_config.yml>` using the saved filename.
3. Wait for `Saved book.json` if you enabled export. For manual capture, copy only the JSON object from the INFO log into a fresh file. The shape matches the inner `book` object in the example.
4. Run the command below promptly in the comparison repository, using your snapshot path and assumed taker fee in basis points. Run `stop` in Hummingbot after capture. For another export, move the earlier snapshot aside or choose a fresh directory before restarting.

```sh
python3 compare.py --book book.json --taker-bps 10
```

The comparison requests 1 SOL and 10 SOL quotes in sequence from the public [Bitpont API](https://www.bitpont.com/developers/api-reference/) using only the two mints, the input size in lamports and 50 bps slippage. It sends no order-book data. The client calls only `POST /api/v1/agent/swap/solana/quote`. A failure, rate limit or unexpected response ends the run without retries.

The script checks the book's age before **each** request. If the first request starts at 29 seconds and finishes at 31 seconds, the script skips the second request and asks for a fresh snapshot. An HTTP 200 response must also have [state](https://www.bitpont.com/developers/errors/) `available`. The client rejects partial, stale or missing states even when the response contains an amount.

For live quotes, the client checks the [Bitpont fee terms](https://www.bitpont.com/fees/), including the 40 bps rate, treasury authority, fee mint, collection account for wrapped SOL or USDC and reported fee amount. An output fee can differ by one base unit due to rounding. When the service supplies a timestamp, this example requires a quote served less than 20 seconds ago and allows up to 30 seconds of forward clock skew. It rejects a ready flag without a positive fee and a ready collection account. It also checks the minimum against 50 bps slippage, rounding down to a whole USDC base unit. At comparison time the script checks both live quotes again. It withholds a difference once the earlier of the service deadline or the local 20-second review window has passed. The paper taker fee is a separate assumption.

## Reading the result

- **Depth.** The paper connector supplies a Binance spot snapshot. Capture stops at 10 SOL of cumulative bids or 50 levels. The last fill uses only the amount needed. Insufficient depth suppresses the difference for that size.
- **Time.** UTC timestamps reflect the local read of the bids and receipt of each response. They cannot establish exchange feed freshness. Keep the clocks aligned. If either observation is over 30 seconds old at comparison time, the script withholds the difference and reports any missing depth as well. This is an example cutoff. Replay uses the fixture’s fixed `as_of` clock.
- **Units.** The bids use USDC per SOL and SOL. The API takes 1,000,000,000 base units per SOL. USDC output uses 1,000,000 base units per USDC. The script compares the expected `outAmount` and prints the separate slippage threshold `minOut`.
- **Costs.** The book assumes a proportional fee charged in USDC. The [reported swap fee](https://www.bitpont.com/fees/) is shown in its own asset without a second deduction. Collection readiness does not guarantee execution. Network fees, token account rent, withdrawal and other transfer costs are outside the calculation. A balance on an exchange and tokens in a wallet have different settlement conditions.

The included tests use doubles for the [Hummingbot strategy](https://github.com/hummingbot/hummingbot/blob/v2.18.0/hummingbot/strategy/strategy_v2_base.py) and quote service. They exercise calculation, capture and response validation offline. They do not establish live connectivity or certify a trading integration.

Maintained by [Bitpont](https://www.bitpont.com/developers/). This independent community example has no execution component.
