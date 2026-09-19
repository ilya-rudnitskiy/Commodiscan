import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parent.parent))

from signals.calibration import rescale_confidence
from signals.cooldown import is_on_cooldown
from signals.sizer import calculate_position_size


class TestConfidenceRescaler(unittest.TestCase):
    def test_compresses_values_above_080(self):
        # 0.80 + (0.95 - 0.80) * 0.4 = 0.86; mixed sentiments so no unanimity penalty applies
        result = rescale_confidence(
            0.95, "bullish", ["bullish", "bearish", "neutral", "bullish"]
        )
        self.assertEqual(result, 0.86)

    def test_does_not_compress_at_or_below_080(self):
        result = rescale_confidence(
            0.75, "bullish", ["bullish", "bearish", "neutral", "bullish"]
        )
        self.assertEqual(result, 0.75)

    def test_applies_unanimous_signal_penalty(self):
        # Compressed to 0.86, then all four commodities agree (bullish) -> * 0.85 = 0.731
        result = rescale_confidence(
            0.95, "bullish", ["bullish", "bullish", "bullish", "bullish"]
        )
        self.assertEqual(result, 0.731)

    def test_no_unanimity_penalty_when_signals_are_mixed(self):
        result = rescale_confidence(
            0.95, "bullish", ["bullish", "bearish", "bullish", "bearish"]
        )
        self.assertEqual(result, 0.86)


class TestKellySizer(unittest.TestCase):
    def test_allocation_is_capped_at_15_percent_not_rejected(self):
        # NOTE: the 15% constraint clamps the allocation down; it does not reject the
        # trade. A high-confidence signal on a fresh portfolio should still succeed,
        # just capped at 15% of total_value rather than the larger Kelly-implied size.
        state = {"cash": 10000.0, "positions": [], "total_value": 10000.0, "deployment_pct": 0.0}
        result = calculate_position_size(0.95, "bullish", state, "Gold")

        self.assertIsInstance(result, dict)
        self.assertEqual(result["recommended_allocation_usd"], 1500.0)
        self.assertEqual(result["recommended_allocation_pct"], 15.0)

    def test_returns_none_when_deployment_would_exceed_60_percent(self):
        # Deliberately inconsistent state (cash + position value != total_value) so the
        # liquidity check (constraint 2) passes and the total-deployment check
        # (constraint 4) is the one that fails, in isolation.
        state = {
            "cash": 8000.0,
            "positions": [{"commodity": "Copper", "position_value_usd": 4600.0}],
            "total_value": 10000.0,
            "deployment_pct": 46.0,
        }
        result = calculate_position_size(0.95, "bullish", state, "Gold")

        self.assertIsInstance(result, tuple)
        none_value, reason = result
        self.assertIsNone(none_value)
        self.assertIn("60%", reason)


class TestCooldownChecker(unittest.TestCase):
    @patch("signals.cooldown.init_db")
    @patch("signals.cooldown.get_last_trade_completion")
    def test_identifies_commodity_traded_12_hours_ago_as_on_cooldown(
        self, mock_get_last_trade_completion, mock_init_db
    ):
        twelve_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
        mock_get_last_trade_completion.return_value = twelve_hours_ago

        on_cooldown, reason = is_on_cooldown("Gold")

        self.assertTrue(on_cooldown)
        self.assertIn("Gold", reason)
        mock_get_last_trade_completion.assert_called_once_with("Gold")

    @patch("signals.cooldown.init_db")
    @patch("signals.cooldown.get_last_trade_completion")
    def test_clears_commodity_traded_25_hours_ago(
        self, mock_get_last_trade_completion, mock_init_db
    ):
        twenty_five_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
        mock_get_last_trade_completion.return_value = twenty_five_hours_ago

        on_cooldown, reason = is_on_cooldown("Gold")

        self.assertFalse(on_cooldown)
        self.assertIn("expired", reason)


if __name__ == "__main__":
    unittest.main()
