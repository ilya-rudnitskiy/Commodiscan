import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).parent / "commodiscan.db"


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS headlines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                commodity TEXT NOT NULL,
                headline TEXT NOT NULL,
                source TEXT,
                url TEXT,
                published_at DATETIME,
                collected_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS prices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                commodity TEXT NOT NULL,
                ticker TEXT NOT NULL,
                price REAL NOT NULL,
                timestamp DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sentiment_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                commodity TEXT NOT NULL,
                ticker TEXT NOT NULL,
                sentiment TEXT NOT NULL,
                confidence REAL NOT NULL,
                reasoning TEXT NOT NULL,
                key_factors TEXT NOT NULL,
                headlines_analysed INTEGER NOT NULL,
                analysed_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS portfolio (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                cash_balance REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                commodity TEXT NOT NULL UNIQUE,
                etf_ticker TEXT NOT NULL,
                entry_price REAL NOT NULL,
                current_price REAL NOT NULL,
                quantity REAL NOT NULL,
                opened_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cooldown_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                commodity TEXT NOT NULL,
                completed_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                commodity TEXT NOT NULL,
                etf_ticker TEXT NOT NULL,
                action TEXT NOT NULL,
                recommended_allocation_usd REAL NOT NULL,
                recommended_allocation_pct REAL NOT NULL,
                raw_confidence REAL NOT NULL,
                rescaled_confidence REAL NOT NULL,
                reasoning TEXT NOT NULL,
                key_factors TEXT NOT NULL,
                generated_at DATETIME NOT NULL
            )
            """
        )


def insert_headline(commodity, headline, source, url, published_at, collected_at):
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO headlines (commodity, headline, source, url, published_at, collected_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (commodity, headline, source, url, published_at, collected_at),
        )
        return cursor.lastrowid


def insert_price(commodity, ticker, price, timestamp):
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO prices (commodity, ticker, price, timestamp)
            VALUES (?, ?, ?, ?)
            """,
            (commodity, ticker, price, timestamp),
        )
        return cursor.lastrowid


def insert_sentiment_result(commodity, ticker, sentiment_dict, headline_count):
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO sentiment_results
                (commodity, ticker, sentiment, confidence, reasoning, key_factors, headlines_analysed, analysed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                commodity,
                ticker,
                sentiment_dict["sentiment"],
                sentiment_dict["confidence"],
                sentiment_dict["reasoning"],
                json.dumps(sentiment_dict["key_factors"]),
                headline_count,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        return cursor.lastrowid


def get_latest_sentiment(commodity):
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM sentiment_results
            WHERE commodity = ?
            ORDER BY analysed_at DESC
            LIMIT 1
            """,
            (commodity,),
        ).fetchone()

    if row is None:
        return None

    result = dict(row)
    result["key_factors"] = json.loads(result["key_factors"])
    return result


def get_cash_balance(default_starting_capital):
    with get_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO portfolio (id, cash_balance) VALUES (1, ?)",
            (default_starting_capital,),
        )
        row = conn.execute("SELECT cash_balance FROM portfolio WHERE id = 1").fetchone()
        return row["cash_balance"]


def set_cash_balance(new_balance):
    with get_connection() as conn:
        conn.execute("UPDATE portfolio SET cash_balance = ? WHERE id = 1", (new_balance,))


def get_open_positions():
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM positions").fetchall()
        return [dict(row) for row in rows]


def get_position(commodity):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM positions WHERE commodity = ?", (commodity,)
        ).fetchone()
        return dict(row) if row else None


def insert_position(commodity, etf_ticker, entry_price, current_price, quantity, opened_at):
    with get_connection() as conn:
        try:
            conn.execute(
                """
                INSERT INTO positions
                    (commodity, etf_ticker, entry_price, current_price, quantity, opened_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (commodity, etf_ticker, entry_price, current_price, quantity, opened_at),
            )
        except sqlite3.IntegrityError:
            raise ValueError(f"A position for {commodity} is already open")


def delete_position(commodity):
    with get_connection() as conn:
        conn.execute("DELETE FROM positions WHERE commodity = ?", (commodity,))


def update_position_current_price(commodity, current_price):
    with get_connection() as conn:
        conn.execute(
            "UPDATE positions SET current_price = ? WHERE commodity = ?",
            (current_price, commodity),
        )


def insert_cooldown_log(commodity, completed_at):
    with get_connection() as conn:
        cursor = conn.execute(
            "INSERT INTO cooldown_log (commodity, completed_at) VALUES (?, ?)",
            (commodity, completed_at),
        )
        return cursor.lastrowid


def get_last_trade_completion(commodity):
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT completed_at FROM cooldown_log
            WHERE commodity = ?
            ORDER BY completed_at DESC
            LIMIT 1
            """,
            (commodity,),
        ).fetchone()
        return row["completed_at"] if row else None


def insert_signal(signal):
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO signals
                (commodity, etf_ticker, action, recommended_allocation_usd, recommended_allocation_pct,
                 raw_confidence, rescaled_confidence, reasoning, key_factors, generated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                signal["commodity"],
                signal["etf_ticker"],
                signal["action"],
                signal["recommended_allocation_usd"],
                signal["recommended_allocation_pct"],
                signal["raw_confidence"],
                signal["rescaled_confidence"],
                signal["reasoning"],
                json.dumps(signal["key_factors"]),
                signal["generated_at"],
            ),
        )
        return cursor.lastrowid


def headline_exists(url):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM headlines WHERE url = ? LIMIT 1", (url,)
        ).fetchone()
        return row is not None


def get_last_headlines(commodity, n=10):
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM headlines
            WHERE commodity = ?
            ORDER BY published_at DESC
            LIMIT ?
            """,
            (commodity, n),
        ).fetchall()
        return [dict(row) for row in rows]


if __name__ == "__main__":
    init_db()
