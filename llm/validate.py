import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

import requests

from llm.analyser import analyse_commodity
from llm.ollama_client import MODEL, OLLAMA_URL
from llm.response_parser import DEFAULT_RESPONSE
from scrapers.price_fetcher import TICKERS

OLLAMA_TAGS_URL = OLLAMA_URL.replace("/api/chat", "/api/tags")


def check_ollama():
    print("Checking Ollama availability...")
    try:
        response = requests.get(OLLAMA_TAGS_URL, timeout=5)
        response.raise_for_status()
    except requests.exceptions.ConnectionError:
        print(
            "  FAIL: Could not connect to Ollama at localhost:11434. "
            "Start it with `ollama serve` (or open the Ollama app) and try again."
        )
        return False
    except requests.exceptions.RequestException as e:
        print(f"  FAIL: Unexpected error contacting Ollama: {e}")
        return False

    models = [
        m.get("model") or m.get("name") for m in response.json().get("models", [])
    ]
    if MODEL not in models:
        print(
            f"  FAIL: Model '{MODEL}' is not installed. "
            f"Run `ollama pull {MODEL}` and try again."
        )
        return False

    print(f"  OK: Ollama is running and '{MODEL}' is available.")
    return True


def print_result(commodity, ticker, result):
    print(f"\n=== {commodity} ({ticker}) ===")

    if result is None:
        print("  INVALID: not enough headlines to analyse (need at least 5).")
        return False

    if result == DEFAULT_RESPONSE:
        print("  INVALID: LLM response could not be parsed (parse error).")
        return False

    print(f"  Sentiment:  {result['sentiment']}")
    print(f"  Confidence: {result['confidence']}")
    print(f"  Reasoning:  {result['reasoning']}")
    print("  Key factors:")
    for factor in result["key_factors"]:
        print(f"    - {factor}")
    return True


def main():
    if not check_ollama():
        print("\nAborting: fix the Ollama issue above before running validation.")
        return

    total = len(TICKERS)
    valid_count = 0

    for ticker, commodity in TICKERS.items():
        result = analyse_commodity(commodity, ticker)
        if print_result(commodity, ticker, result):
            valid_count += 1

    print("\n" + "=" * 40)
    print(f"Summary: {valid_count}/{total} commodities produced valid sentiment output.")
    print("=" * 40)


if __name__ == "__main__":
    main()
