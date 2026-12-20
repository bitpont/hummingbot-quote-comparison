"""Offline behavior checks for the two-size comparison."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import call, patch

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

    def test_stale_quote_with_insufficient_depth_reports_both_reasons(self):
        self.book["bids"] = [["100", "3"]]
        self.quotes[1]["observed_at"] = "2026-01-01T11:59:33Z"
        result = self.render()
        self.assertIn("Stale observation (over 30s). Insufficient recorded bids. Difference withheld.", result)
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

    def test_first_quote_expires_while_waiting_for_second(self):
        now = int(self.now.timestamp() * 1000)
        self.quotes[0]["review_until_ms"] = now
        self.quotes[1]["review_until_ms"] = now + 1
        result = self.render()
        self.assertEqual(result.count("Quoted output minus"), 1)
        self.assertIn("Quote expired. Difference withheld.", result)
        self.assertNotIn("-0.050000 USDC", result)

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

    @patch("compare.fetch_quote")
    def test_book_expiring_between_requests_skips_second_quote(self, fetch):
        observed = compare.timestamp(self.book["observed_at"])
        fetch.return_value = self.quotes[0]
        with patch("sys.argv", ["compare.py", "--book", "book.json", "--taker-bps", "10"]), \
                patch.object(Path, "read_text", return_value=json.dumps(self.book)), \
                patch("compare.datetime", wraps=datetime) as clock, \
                redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as failure:
            clock.now.side_effect = [observed + timedelta(seconds=29), observed + timedelta(seconds=31)]
            compare.main()
        self.assertEqual(failure.exception.code, 2)
        self.assertIn("Remaining quotes skipped.", errors.getvalue())
        fetch.assert_called_once_with(1)

    @patch("compare.fetch_quote")
    def test_book_at_cutoff_allows_both_requests_but_can_expire_during_second(self, fetch):
        observed = compare.timestamp(self.book["observed_at"])
        fetch.side_effect = self.quotes
        with patch("sys.argv", ["compare.py", "--book", "book.json", "--taker-bps", "10"]), \
                patch.object(Path, "read_text", return_value=json.dumps(self.book)), \
                patch("compare.datetime", wraps=datetime) as clock, redirect_stdout(io.StringIO()) as output:
            clock.now.side_effect = [observed + timedelta(seconds=s) for s in (29, 30, 31)]
            compare.main()
        self.assertEqual(fetch.call_args_list, [call(1), call(10)])
        self.assertEqual(output.getvalue().count("Stale observation"), 2)
        self.assertNotIn("Quoted output minus", output.getvalue())


if __name__ == "__main__":
    unittest.main()
