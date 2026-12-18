"""Offline checks for the public quote client. No network access required."""

import json
import unittest
from unittest.mock import patch

from solana_quote import MAX_BYTES, SOL, USDC, fetch_quote


class QuoteTest(unittest.TestCase):
    def setUp(self):
        mock = patch("solana_quote.HTTPSConnection")
        self.connect = mock.start()
        self.addCleanup(mock.stop)
        self.conn = self.connect.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.data = {
            "inputMint": SOL, "outputMint": USDC, "amount": "1000000000", "slippageBps": 50,
            "submitted": False, "outAmount": "120000001", "minOut": "119400000", "feeReady": True,
            "fee": {"amount": "480000", "side": "output", "mint": USDC, "amountSource": "provider"},
        }
        self.envelope = {"requestId": "test", "state": "available", "data": self.data}
        self.response.read.side_effect = lambda limit: json.dumps(self.envelope).encode()

    def test_exact_quote_only(self):
        quote = fetch_quote(1)
        self.connect.assert_called_once_with("www.bitpont.com", timeout=10)
        verb, path, body, headers = self.conn.request.call_args.args
        self.assertEqual((verb, path), ("POST", "/api/v1/agent/swap/solana/quote"))
        self.assertEqual(json.loads(body), {"inputMint": SOL, "outputMint": USDC,
                                            "amount": "1000000000", "slippageBps": 50})
        self.assertEqual(headers, {"Content-Type": "application/json"})
        self.assertEqual(quote["out_usdc"], "120.000001")
        self.assertEqual(quote["min_usdc"], "119.400000")
        self.assertIn("0.480000 USDC", quote["fee_note"])
        self.assertTrue(quote["observed_at"].endswith("Z"))
        self.conn.close.assert_called_once()

    def test_ten_sol_input_fee(self):
        self.data.update(amount="10000000000", feeReady=False)
        self.data["fee"].update(side="input", mint=SOL, amount="40000000", amountSource="input-estimate")
        quote = fetch_quote(10)
        self.assertEqual(quote["sol"], "10")
        self.assertEqual(quote["fee_note"], "0.040000000 SOL (input, input-estimate, collection not ready)")

    def test_invalid_size_never_connects(self):
        for size in (True, 1.0, "10", -1, 0, 100):
            with self.assertRaises(ValueError):
                fetch_quote(size)
        self.connect.assert_not_called()

    def test_mismatched_or_invalid_response(self):
        for key, value in (("submitted", True), ("submitted", None), ("amount", "1"),
                           ("inputMint", USDC), ("outputMint", SOL), ("slippageBps", 100),
                           ("outAmount", "NaN"), ("minOut", "0"), ("minOut", "120000002"),
                           ("outAmount", "1.5"), ("fee", None), ("feeReady", 1)):
            with self.subTest(key=key), patch.dict(self.data, {key: value}), self.assertRaises(ValueError):
                fetch_quote(1)

    def test_no_retry_or_redirect(self):
        for status in (301, 307, 400, 429, 503):
            self.response.status = status
            self.conn.request.reset_mock()
            with self.assertRaisesRegex(ValueError, str(status)):
                fetch_quote(1)
            self.conn.request.assert_called_once()
        self.response.read.assert_not_called()

    def test_only_available_quote_can_enter_comparison(self):
        for state in ("stale", "partial", "unavailable", "unknown", None):
            with self.subTest(state=state):
                if state is None:
                    self.envelope.pop("state")
                else:
                    self.envelope["state"] = state
                with self.assertRaisesRegex(ValueError, "available"):
                    fetch_quote(1)

    def test_unusable_body(self):
        self.response.read.side_effect = [b"{}", b"invalid", b" " * (MAX_BYTES + 1), TimeoutError()]
        for _ in range(4):
            with self.assertRaises(ValueError):
                fetch_quote(1)


if __name__ == "__main__":
    unittest.main()
