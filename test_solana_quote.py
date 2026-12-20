"""Offline checks for the public quote client. No network access required."""

import io
import json
from http.client import HTTPResponse
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from solana_quote import MAX_BYTES, SOL, USDC, fetch_quote


class QuoteTest(unittest.TestCase):
    def setUp(self):
        mock = patch("solana_quote.HTTPSConnection")
        self.connect = mock.start()
        self.addCleanup(mock.stop)
        self.conn = self.connect.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.length = 0
        self.data = {
            "inputMint": SOL, "outputMint": USDC, "amount": "1000000000", "slippageBps": 50,
            "submitted": False, "outAmount": "120000001", "minOut": "119400000", "feeReady": True,
            "fee": {"amount": "481927", "side": "output", "mint": USDC, "amountSource": "provider",
                    "feeBps": 40, "bps": 40, "recipient": "Dy1rNjNSqYNtdCj2YqKFLp4uytBXEUW712PGatynn74H",
                    "account": "3jxYbKdyyVvnucTBMnUEXGiK6BCJvFHuDUcJx9qUCptA", "collectionAccountState": "ready"},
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
        self.assertIn("0.481927 USDC", quote["fee_note"])
        self.assertTrue(quote["observed_at"].endswith("Z"))
        self.conn.close.assert_called_once()

    def test_ten_sol_input_fee(self):
        self.data.update(amount="10000000000", feeReady=False)
        self.data["fee"].update(side="input", mint=SOL, amount="40000000", amountSource="input-estimate",
                                collectionAccountState="unavailable", account=None)
        quote = fetch_quote(10)
        self.assertEqual(quote["sol"], "10")
        self.assertEqual(quote["fee_note"], "0.040000000 SOL (input, input-estimate, collection not ready)")

    def test_ready_fee_requires_matching_terms_and_account_evidence(self):
        for key, value in (("feeBps", 0), ("bps", 39), ("recipient", "B" * 44),
                           ("amountSource", "input-estimate"), ("mint", SOL), ("amount", "0"),
                           ("account", "B" * 44), ("amount", "480000"),
                           ("amount", str(2**64)), ("account", None), ("account", "invalid"),
                           ("collectionAccountState", "invalid"), ("collectionAccountState", "missing"),
                           ("collectionAccountState", "unavailable")):
            with self.subTest(key=key, value=value), patch.dict(self.data["fee"], {key: value}):
                with self.assertRaises(ValueError):
                    fetch_quote(1)
        for key in ("feeBps", "bps", "recipient", "account", "collectionAccountState"):
            with self.subTest(missing=key), patch.dict(self.data["fee"]):
                del self.data["fee"][key]
                with self.assertRaises(ValueError):
                    fetch_quote(1)

    def test_minimum_one_unit_below_rounded_tolerance(self):
        self.data["minOut"] = "119399999"
        with self.assertRaisesRegex(ValueError, "tolerance"):
            fetch_quote(1)

    def test_explicit_stale_freshness_overrides_available_state(self):
        self.envelope["freshness"] = "stale"
        with self.assertRaisesRegex(ValueError, "available"):
            fetch_quote(1)
        self.envelope["freshness"] = "unknown"
        self.assertEqual(fetch_quote(1)["out_usdc"], "120.000001")

    def test_fee_rounding_only_on_net_output(self):
        for amount in ("481926", "481928"):
            with patch.dict(self.data["fee"], amount=amount):
                fetch_quote(1)
        for amount in ("481925", "481929"):
            with patch.dict(self.data["fee"], amount=amount), self.assertRaisesRegex(ValueError, "fee amount"):
                fetch_quote(1)
        with patch.dict(self.data["fee"], side="input", mint=SOL, account="B3HiHN6tDz2frTVYCn29fcS8n1qV1jmR3Q27PPhvqrzh", amount="3999999"):
            with self.assertRaisesRegex(ValueError, "fee amount"):
                fetch_quote(1)
        with patch.dict(self.data, feeReady=False), self.assertRaisesRegex(ValueError, "collection"):
            fetch_quote(1)

    def test_required_input_and_request_id(self):
        for request_id in (None, " ", 1):
            with patch.dict(self.envelope, requestId=request_id), self.assertRaises(ValueError):
                fetch_quote(1)
        for key in ("amount", "inputMint", "outputMint", "slippageBps", "submitted", "feeReady"):
            with self.subTest(key=key), patch.dict(self.data):
                del self.data[key]
                with self.assertRaises(ValueError):
                    fetch_quote(1)

    @patch("solana_quote.datetime")
    def test_rejects_bad_markers_on_either_layer(self, clock):
        now = 1_800_000_000_000
        clock.now.return_value = datetime.fromtimestamp(now / 1000, timezone.utc)
        with patch.dict(self.envelope, servedAt=now - 19999, expiresAt=now + 1):
            fetch_quote(1)
        markers = (
            {"error": {}}, {"error": ""}, {"available": False}, {"state": "partial"}, {"status": "pending"},
            {"freshness": "expired"}, {"partial": True}, {"isPartial": True}, {"degraded": True},
            {"stale": True}, {"expired": True}, {"executable": True}, {"submitted": True},
            {"servedAt": now - 20_000}, {"servedAt": now + 30_001}, {"expiresAt": now},
            {"servedAt": now + 100, "expiresAt": now + 90}, {"expiresAt": "unknown"},
        )
        for layer in (self.envelope, self.data):
            for flag in markers:
                with self.subTest(flag=flag), patch.dict(layer, flag), self.assertRaises(ValueError):
                    fetch_quote(1)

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

    def test_matching_wrapped_sol_collection_account_required(self):
        self.data["fee"].update(side="input", mint=SOL, amount="4000000", amountSource="input-estimate")
        for bad in (self.data["fee"]["account"], "1" * 32):
            with patch.dict(self.data["fee"], account=bad), self.assertRaisesRegex(ValueError, "account"):
                fetch_quote(1)
        self.data["fee"]["account"] = "B3HiHN6tDz2frTVYCn29fcS8n1qV1jmR3Q27PPhvqrzh"
        self.assertIn("0.004000000 SOL", fetch_quote(1)["fee_note"])

    def test_truncated_200_even_with_parseable_quote(self):
        raw = json.dumps(self.envelope).encode()
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(
            f"HTTP/1.1 200 OK\r\nContent-Length: {len(raw) + 1}\r\n\r\n".encode() + raw)
        response = HTTPResponse(sock)
        response.begin()
        self.conn.getresponse.return_value = response
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            fetch_quote(1)
        self.conn.close.assert_called_once()

    @patch("solana_quote.datetime")
    def test_shortest_live_deadline_wins(self, clock):
        now = 1_800_000_000_000
        clock.now.return_value = datetime.fromtimestamp(now / 1000, timezone.utc)
        self.envelope.update(servedAt=now - 50, expiresAt=now + 10_000)
        self.data.update(expiresAt=now + 5_000)
        self.assertEqual(fetch_quote(1)["review_until_ms"], now + 5_000)
        self.envelope["servedAt"] = now - 19_999
        self.assertEqual(fetch_quote(1)["review_until_ms"], now + 1)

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
