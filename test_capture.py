"""Offline contract tests. From this directory run python -m unittest -v test_capture.

The Hummingbot base classes, logger and feed are doubles. No network is used.
"""

import importlib.util
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import compare


def load_script():
    path = Path(__file__).with_name("capture_sol_bids.py")
    spec = importlib.util.spec_from_file_location(path.stem, path)
    script = importlib.util.module_from_spec(spec)
    bases = SimpleNamespace(StrategyV2Base=object, StrategyV2ConfigBase=object)
    with patch.dict("sys.modules", {"hummingbot.strategy.strategy_v2_base": bases}):
        spec.loader.exec_module(script)
    return script


capture = load_script()


def rows(*levels):
    return (SimpleNamespace(price=p, amount=a) for p, a in levels)


class TestCapture(unittest.TestCase):
    def setUp(self):
        # A local user may have opted in outside this test run.
        env = patch.dict(os.environ, {"BITPONT_BOOK_DIR": ""})
        env.start()
        self.addCleanup(env.stop)
        self.book = SimpleNamespace()
        self.exchange = SimpleNamespace(ready=True, get_order_book=Mock(return_value=self.book))
        self.script = capture.CaptureSolBids()
        self.script.connectors = {"binance_paper_trade": self.exchange}
        self.log = Mock()
        self.script.logger = lambda: self.log

    def snapshot(self):
        self.log.info.assert_called_once()
        line, = self.log.info.call_args.args
        self.assertNotIn("\n", line)
        return json.loads(line)

    def test_only_paper_market_and_no_controllers(self):
        config = capture.CaptureSolBidsConfig()
        self.assertEqual(config.script_file_name, "capture_sol_bids.py")
        self.assertEqual(config.update_markets({}), {"binance_paper_trade": {"SOL-USDC"}})
        self.assertEqual(config.load_controller_configs(), [])
        config.controllers_config = ["unwanted.yml"]
        with self.assertRaises(ValueError):
            config.load_controller_configs()

    def test_underlying_bids_once_and_full_last_level(self):
        self.book.bid_entries = Mock(side_effect=AssertionError("Simulated depth used"))
        self.book.original_bid_entries = lambda: rows((100.5, 0.1), (100, 11), (99, 2))
        self.script.on_tick()
        self.script.on_tick()
        self.exchange.get_order_book.assert_called_once_with("SOL-USDC")
        data = self.snapshot()
        self.assertEqual(set(data), {"pair", "venue", "observed_at", "bids"})
        self.assertEqual(data["pair"], "SOL-USDC")
        self.assertEqual(data["venue"], "binance_paper_trade")
        self.assertTrue(data["observed_at"].endswith("Z"))
        datetime.fromisoformat(data["observed_at"].replace("Z", "+00:00"))
        self.assertEqual(data["bids"], [["100.5", "0.1"], ["100", "11"]])

    def test_wait_for_valid_data_then_stop_at_exact_depth(self):
        self.exchange.ready = False
        self.script.on_tick()
        self.exchange.get_order_book.assert_not_called()
        self.exchange.ready = True
        self.exchange.get_order_book.side_effect = [KeyError(), ValueError(), self.book, self.book, self.book]
        self.book.bid_entries = Mock(side_effect=[
            rows(), rows((99, 1), (100, 2)), rows((101, 0.1), (100, 9.9), (99, 12))
        ])
        for _ in range(4):
            self.script.on_tick()
        self.log.info.assert_not_called()
        self.script.on_tick()
        self.assertEqual(self.snapshot()["bids"], [["101", "0.1"], ["100", "9.9"]])

    def test_cap_even_if_depth_is_short(self):
        self.book.bid_entries = lambda: rows(*[(100 - i, 0.01) for i in range(60)])
        self.script.on_tick()
        bids = self.snapshot()["bids"]
        self.assertEqual(len(bids), 50)
        self.assertEqual(bids[-1], ["51", "0.01"])

    def test_log_only_by_default(self):
        os.environ.pop("BITPONT_BOOK_DIR")
        self.book.bid_entries = lambda: rows((100, 10))
        with patch.object(capture, "export_book") as export:
            self.script.on_tick()
        export.assert_not_called()
        self.assertEqual(self.snapshot()["bids"], [["100", "10"]])

    @patch("compare.fetch_quote")
    def test_export_matches_log_and_feeds_comparison(self, fetch):
        with TemporaryDirectory() as directory:
            os.environ["BITPONT_BOOK_DIR"] = directory
            self.book.bid_entries = lambda: rows((100, 10))
            self.script.on_tick()
            self.script.on_tick()
            book = Path(directory) / "book.json"
            self.assertEqual(list(Path(directory).iterdir()), [book])
            self.assertEqual(book.read_text(encoding="utf-8"), self.log.info.call_args_list[0].args[0] + "\n")
            self.assertIn("Saved book.json", self.log.info.call_args.args[0])
            self.log.warning.assert_not_called()
            self.exchange.get_order_book.assert_called_once()
            observed = json.loads(book.read_text(encoding="utf-8"))["observed_at"]
            fetch.side_effect = [
                {"sol": str(n), "observed_at": observed, "out_usdc": str(99 * n),
                 "min_usdc": str(98 * n), "fee_note": "fixture"} for n in (1, 10)
            ]
            argv = ["compare.py", "--book", str(book), "--taker-bps", "10"]
            with patch("sys.argv", argv), redirect_stdout(io.StringIO()) as output:
                compare.main()
            self.assertEqual(fetch.call_args_list, [call(1), call(10)])
            self.assertEqual(output.getvalue().count("Quoted output minus"), 2)

    def test_existing_book_preserved_and_no_automatic_retry(self):
        with TemporaryDirectory() as directory:
            os.environ["BITPONT_BOOK_DIR"] = directory
            book = Path(directory) / "book.json"
            book.write_bytes(b"earlier capture")
            self.book.bid_entries = lambda: rows((100, 10))
            self.script.on_tick()
            self.script.on_tick()
            self.assertEqual(book.read_bytes(), b"earlier capture")
            self.assertEqual(list(Path(directory).iterdir()), [book])
            self.log.warning.assert_called_once()
            self.assertIn("left unchanged", self.log.warning.call_args.args[0])
            self.assertEqual(self.snapshot()["bids"], [["100", "10"]])
            self.exchange.get_order_book.assert_called_once()

    def test_export_only_after_valid_bids_and_cleanup_on_link_failure(self):
        with TemporaryDirectory() as directory:
            os.environ["BITPONT_BOOK_DIR"] = directory
            self.book.bid_entries = Mock(side_effect=[rows(), rows((100, 1))])
            with patch.object(capture.os, "link", side_effect=PermissionError("private path")) as link:
                self.script.on_tick()
                link.assert_not_called()
                self.script.on_tick()
                link.assert_called_once()
            self.assertEqual(list(Path(directory).iterdir()), [])
            self.assertEqual(self.snapshot()["bids"], [["100", "1"]])
            self.log.warning.assert_called_once()
            self.assertNotIn("private path", self.log.warning.call_args.args[0])

    def test_reject_relative_path_and_do_not_create_missing_directory(self):
        with patch.object(capture, "NamedTemporaryFile") as temporary:
            with self.assertRaisesRegex(ValueError, "absolute"):
                capture.export_book("relative", "{}")
            temporary.assert_not_called()
        with TemporaryDirectory() as directory:
            missing = Path(directory) / "missing"
            os.environ["BITPONT_BOOK_DIR"] = str(missing)
            self.book.bid_entries = lambda: rows((100, 2))
            self.script.on_tick()
            self.assertFalse(missing.exists())
            self.log.warning.assert_called_once()
            self.assertEqual(self.snapshot()["bids"], [["100", "2"]])


if __name__ == "__main__":
    unittest.main()
