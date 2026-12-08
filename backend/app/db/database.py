import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator


DATABASE_PATH = Path(__file__).resolve().parents[2] / "data" / "costwise.db"


@contextmanager
def get_connection() -> Generator[sqlite3.Connection, None, None]:
    """Yield a configured connection and commit or roll back its transaction."""
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")

    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database() -> None:
    """Create the database schema and enable persistent write-ahead logging."""
    with get_connection() as connection:
        # WAL allows readers and a writer to make progress concurrently.
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                session_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS messages (
                message_id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL
                    CHECK (role IN ('user', 'assistant', 'system')),
                content TEXT NOT NULL,
                metadata_json TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (session_id)
                    REFERENCES conversations(session_id)
                    ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS policy_rules (
                rule_id INTEGER PRIMARY KEY AUTOINCREMENT,
                policy_id TEXT NOT NULL,
                policy_version TEXT NOT NULL,
                category TEXT NOT NULL,
                employee_grade TEXT NOT NULL,
                city_tier TEXT,
                limit_amount TEXT,
                currency_code TEXT NOT NULL,
                receipt_threshold_amount TEXT,
                claim_deadline_days INTEGER
                    CHECK (claim_deadline_days IS NULL OR claim_deadline_days >= 0),
                effective_from TEXT NOT NULL,
                effective_to TEXT,
                is_active INTEGER NOT NULL DEFAULT 1
                    CHECK (is_active IN (0, 1)),
                source_clause_id TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS cost_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT,
                turn_id TEXT,
                stage TEXT NOT NULL,
                tokens_in INTEGER NOT NULL DEFAULT 0 CHECK (tokens_in >= 0),
                tokens_out INTEGER NOT NULL DEFAULT 0 CHECK (tokens_out >= 0),
                cpu_ms REAL NOT NULL DEFAULT 0 CHECK (cpu_ms >= 0),
                cost_amount TEXT NOT NULL,
                currency_code TEXT NOT NULL,
                cache_hit INTEGER NOT NULL DEFAULT 0
                    CHECK (cache_hit IN (0, 1)),
                config_id TEXT NOT NULL,
                metadata_json TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (session_id)
                    REFERENCES conversations(session_id)
                    ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_messages_session_created
                ON messages(session_id, created_at, message_id);
            CREATE INDEX IF NOT EXISTS idx_cost_events_session_turn
                ON cost_events(session_id, turn_id);
            CREATE INDEX IF NOT EXISTS idx_policy_rules_lookup
                ON policy_rules(category, employee_grade, city_tier, is_active);
            CREATE INDEX IF NOT EXISTS idx_policy_rules_policy_version
                ON policy_rules(policy_id, policy_version);
            """
        )
