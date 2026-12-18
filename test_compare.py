"""Offline behavior checks for the two-size comparison."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import compare


class TestComparison(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path(__file__).with_name("example.json").read_text())
        self.book = self.data["book"]
        self.quotes = self.data["quotes"]
        self.now = compare.timestamp(self.data["as_of"])

    def render(self):
        return compare.report(self.book, self.quotes, self.data["taker_bps"], self.now)

    def test_independent_sizes_partial_final_fill_and_fee(self):
        result = self.render()
        self.assertIn("1 @ 100", result)
        self.assertIn("2 @ 100, 3 @ 99.90, 5 @ 99.70", result)
        self.assertIn("998.200000 - taker fee 0.998200 = 997.201800", result)
        self.assertIn("-0.050000 USDC", result)
        self.assertIn("+0.298200 USDC", result)

    def test_insufficient_depth_does_not_extrapolate(self):
        self.book["bids"] = [["100", "9.9999"]]
        result = self.render()
        self.assertIn("Insufficient recorded bids", result)
        self.assertEqual(result.count("Quoted output minus"), 1)

    def test_check_pair_levels_and_values(self):
        for bad in ([], [["99", "2"], ["100", "1"]], [["99", "1"], ["99", "1"]],
                    [["NaN", "1"]], [["100", "-1"]], [["100", "0"]], [["100", 1]]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compare.levels(dict(self.book, bids=bad))
        with self.assertRaises(ValueError):
            compare.levels(dict(self.book, pair="SOL-USDT"))

    def test_quote_pairing_and_floor(self):
        self.quotes.reverse()
        with self.assertRaises(ValueError):
            self.render()
        self.quotes.reverse()
        self.quotes[1]["min_usdc"] = "9999"
        with self.assertRaises(ValueError):
            self.render()

    def test_age_is_per_observation(self):
        self.quotes[0]["observed_at"] = "2026-01-01T11:59:33Z"
        self.assertEqual(self.render().count("Stale observation"), 1)
        self.book["observed_at"] = "2026-01-01T11:59:30Z"
        self.assertNotIn("Quoted output minus", self.render())

    def test_reject_future_observation_or_missing_timezone(self):
        for value in ("2026-01-01T12:00:05Z", "2026-01-01T11:00:00"):
            self.book["observed_at"] = value
            with self.assertRaises(ValueError):
                self.render()

    def test_explicit_fee(self):
        self.assertEqual(compare.fee_rate("0"), 0)
        for value in ("-1", "10000", "NaN", "Infinity", "", None):
            with self.assertRaises(ValueError):
                compare.fee_rate(value)

    @patch("compare.fetch_quote")
    def test_no_network_for_replay_or_stale_book(self, fetch):
        example = Path(__file__).with_name("example.json")
        with patch("sys.argv", ["compare.py", "--replay", str(example)]), redirect_stdout(io.StringIO()):
            compare.main()
        self.book["observed_at"] = "2001-01-01T00:00:00Z"
        with patch("sys.argv", ["compare.py", "--book", "book.json", "--taker-bps", "10"]), \
                patch.object(Path, "read_text", return_value=json.dumps(self.book)), \
                redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit):
            compare.main()
        self.assertIn("Book older", errors.getvalue())
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
