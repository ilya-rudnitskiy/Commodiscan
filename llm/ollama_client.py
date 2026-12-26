import requests

OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "gemma4:e4b"
TIMEOUT_SECONDS = 30
KEEP_MODEL_LOADED = "30m"  # Ollama's default of 5 minutes means slow reloads between scores


def query_ollama(prompt, system_prompt, timeout=TIMEOUT_SECONDS):
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        "keep_alive": KEEP_MODEL_LOADED,
        "options": {"temperature": 0.0},
    }

    try:
        response = requests.post(OLLAMA_URL, json=payload, timeout=timeout)
    except requests.exceptions.ConnectionError:
        print(
            "Could not connect to Ollama at localhost:11434. "
            "Make sure Ollama is running (`ollama serve`, or open the Ollama app), then try again."
        )
        return None
    except requests.exceptions.Timeout:
        print(
            f"Ollama request timed out after {timeout} seconds. "
            "The model may be overloaded or your machine may be too slow to run it. "
            "Try again, or switch to a smaller/faster model."
        )
        return None

    if response.status_code == 404:
        print(
            f"Model '{MODEL}' is not installed in Ollama. "
            f"Run `ollama pull {MODEL}` to install it, then try again."
        )
        return None

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as e:
        print(f"Ollama returned an unexpected error: {e}")
        return None

    data = response.json()
    return data.get("message", {}).get("content")


if __name__ == "__main__":
    result = query_ollama("Say hello in exactly one word.", "You are a helpful assistant.")
    print(result)
