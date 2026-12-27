import json
import sys
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parent.parent))

from data.database import (
    get_connection,
    get_latest_sentiment,
    init_db,
    insert_headline,
)
from llm.analyser import analyse_commodity
from llm.prompt_builder import build_commodity_prompt
from llm.response_parser import DEFAULT_RESPONSE, parse_llm_response


class TestResponseParser(unittest.TestCase):
    def test_valid_json_parses_correctly(self):
        raw = json.dumps(
            {
                "sentiment": "bullish",
                "confidence": 0.75,
                "reasoning": "Strong demand outlook.",
                "key_factors": ["Demand growth", "Supply tightness"],
            }
        )
        result = parse_llm_response(raw, "Gold")
        self.assertEqual(
            result,
            {
                "sentiment": "bullish",
                "confidence": 0.75,
                "reasoning": "Strong demand outlook.",
                "key_factors": ["Demand growth", "Supply tightness"],
            },
        )

    def test_key_factors_never_cost_us_the_sentiment(self):
        for factors, kept in (
            (["a", "b", "c", "d"], ["a", "b", "c"]), ([], []), (None, []), (["a", 5, " "], ["a"]),
        ):
            raw = json.dumps({"sentiment": "bullish", "confidence": 0.85, "reasoning": "r",
                              "key_factors": factors})
            result = parse_llm_response(raw, "Natural Gas")
            self.assertEqual((result["sentiment"], result["confidence"]), ("bullish", 0.85))
            self.assertEqual(result["key_factors"], kept)

    def test_malformed_json_returns_neutral_default(self):
        raw = "{sentiment: bullish, confidence: 0.9"
        result = parse_llm_response(raw, "Gold")
        self.assertEqual(result, DEFAULT_RESPONSE)

    def test_confidence_out_of_range_is_rejected(self):
        raw = json.dumps(
            {
                "sentiment": "bullish",
                "confidence": 1.5,
                "reasoning": "Too confident.",
                "key_factors": ["x"],
            }
        )
        result = parse_llm_response(raw, "Gold")
        self.assertEqual(result, DEFAULT_RESPONSE)


class TestPromptBuilder(unittest.TestCase):
    def test_returns_non_empty_system_and_user_prompt(self):
        headlines = [
            {
                "headline": "Copper demand rises",
                "source": "Reuters",
                "published_at": "2026-07-10T12:00:00Z",
            },
        ]
        system_prompt, user_prompt = build_commodity_prompt("Copper", headlines)
        self.assertIsInstance(system_prompt, str)
        self.assertIsInstance(user_prompt, str)
        self.assertTrue(system_prompt.strip())
        self.assertTrue(user_prompt.strip())
        self.assertIn("Copper", user_prompt)


class TestDatabaseSentimentStorage(unittest.TestCase):
    def setUp(self):
        init_db()
        self.commodity = "__TEST_COMMODITY__"
        self.ticker = "TEST=F"

    def tearDown(self):
        with get_connection() as conn:
            conn.execute("DELETE FROM headlines WHERE commodity = ?", (self.commodity,))
            conn.execute(
                "DELETE FROM sentiment_results WHERE commodity = ?", (self.commodity,)
            )

    def test_stores_and_retrieves_sentiment_result(self):
        published_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for i in range(5):
            insert_headline(
                commodity=self.commodity,
                headline=f"Test headline {i}",
                source="Test Source",
                url=f"http://example.com/test-{uuid.uuid4()}",
                published_at=published_at,
                collected_at="2026-01-01T00:00:00Z",
            )

        mock_response = json.dumps(
            {
                "sentiment": "bearish",
                "confidence": 0.6,
                "reasoning": "Test reasoning.",
                "key_factors": ["Test factor"],
            }
        )

        with patch("llm.analyser.query_ollama", return_value=mock_response) as mock_query:
            result = analyse_commodity(self.commodity, self.ticker)
            mock_query.assert_called_once()

        self.assertEqual(result["sentiment"], "bearish")

        stored = get_latest_sentiment(self.commodity)
        self.assertIsNotNone(stored)
        self.assertEqual(stored["commodity"], self.commodity)
        self.assertEqual(stored["ticker"], self.ticker)
        self.assertEqual(stored["sentiment"], "bearish")
        self.assertEqual(stored["confidence"], 0.6)
        self.assertEqual(stored["reasoning"], "Test reasoning.")
        self.assertEqual(stored["key_factors"], ["Test factor"])


if __name__ == "__main__":
    unittest.main()
