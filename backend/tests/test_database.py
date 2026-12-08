import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from backend.app.db import database, repositories


class DatabaseRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path_patcher = patch.object(
            database,
            "DATABASE_PATH",
            Path(self.temporary_directory.name) / "test_costwise.db",
        )
        self.database_path_patcher.start()
        database.initialize_database()

    def tearDown(self) -> None:
        self.database_path_patcher.stop()
        self.temporary_directory.cleanup()

    def test_initialization_creates_tables_and_indexes(self) -> None:
        with database.get_connection() as connection:
            table_names = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            index_names = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                )
            }
            journal_mode = connection.execute(
                "PRAGMA journal_mode"
            ).fetchone()[0]

        self.assertTrue(
            {"conversations", "messages", "policy_rules", "cost_events"}
            <= table_names
        )
        self.assertIn("idx_messages_session_created", index_names)
        self.assertIn("idx_cost_events_session_turn", index_names)
        self.assertIn("idx_policy_rules_lookup", index_names)
        self.assertEqual(journal_mode.lower(), "wal")

    def test_conversation_creation_and_message_history(self) -> None:
        repositories.create_conversation("session-1")
        message_id = repositories.save_message(
            "session-1",
            "user",
            "How much can I claim?",
            {"channel": "chat", "attempt": 1},
        )

        history = repositories.get_conversation_history("session-1")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["message_id"], message_id)
        self.assertEqual(history[0]["content"], "How much can I claim?")
        self.assertEqual(
            history[0]["metadata"],
            {"channel": "chat", "attempt": 1},
        )
        self.assertEqual(repositories.get_conversation_history("missing"), [])

    def test_sql_like_input_is_stored_as_data(self) -> None:
        session_id = "session'; DROP TABLE conversations; --"
        repositories.create_conversation(session_id)
        repositories.save_message(session_id, "user", "Still safe")

        self.assertEqual(
            repositories.get_conversation_history(session_id)[0]["content"],
            "Still safe",
        )
        with database.get_connection() as connection:
            table = connection.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table' AND name = 'conversations'
                """
            ).fetchone()
        self.assertIsNotNone(table)

    def test_foreign_keys_reject_messages_and_events_without_conversations(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            repositories.save_message("missing", "user", "No parent")

        with self.assertRaises(sqlite3.IntegrityError):
            repositories.save_cost_event(
                session_id="missing",
                stage="retrieval",
                config_id="config-1",
            )

    def test_policy_rule_round_trip_preserves_decimal_amounts(self) -> None:
        rule_id = repositories.save_policy_rule(
            policy_id="travel",
            policy_version="2026.1",
            category="flight",
            employee_grade="G5",
            effective_from="2026-01-01",
            city_tier="tier-1",
            limit_amount=Decimal("125000.2300"),
            currency_code="USD",
            receipt_threshold_amount="750.050",
            claim_deadline_days=30,
            source_clause_id="clause-4",
        )

        rule = repositories.get_policy_rule(rule_id)
        self.assertIsNotNone(rule)
        assert rule is not None
        self.assertEqual(rule["limit_amount"], "125000.2300")
        self.assertEqual(rule["receipt_threshold_amount"], "750.050")
        self.assertEqual(rule["currency_code"], "USD")
        self.assertIsNone(repositories.get_policy_rule(-1))

    def test_cost_event_insertion_and_currency_separated_aggregation(self) -> None:
        repositories.create_conversation("session-cost")
        first_event_id = repositories.save_cost_event(
            session_id="session-cost",
            turn_id="turn-1",
            stage="generation",
            config_id="config-1",
            cost_amount=Decimal("0.10000000000000000001"),
            currency_code="USD",
            tokens_in=12,
            tokens_out=8,
            cache_hit=True,
            metadata={"model": "sample"},
        )
        repositories.save_cost_event(
            session_id="session-cost",
            turn_id="turn-1",
            stage="generation",
            config_id="config-1",
            cost_amount="0.20000000000000000002",
            currency_code="USD",
        )
        repositories.save_cost_event(
            session_id="session-cost",
            stage="retrieval",
            config_id="config-1",
            cost_amount="10.00",
            currency_code="EUR",
        )

        with database.get_connection() as connection:
            event = connection.execute(
                "SELECT * FROM cost_events WHERE event_id = ?",
                (first_event_id,),
            ).fetchone()

        self.assertEqual(event["cost_amount"], "0.10000000000000000001")
        self.assertEqual(
            event["metadata_json"],
            '{"model": "sample"}',
        )
        self.assertEqual(
            repositories.get_conversation_cost("session-cost"),
            {
                "USD": Decimal("0.30000000000000000003"),
                "EUR": Decimal("10.00"),
            },
        )
        self.assertEqual(
            repositories.get_conversation_cost("session-cost", "USD"),
            {"USD": Decimal("0.30000000000000000003")},
        )
        self.assertEqual(repositories.get_conversation_cost("missing"), {})

    def test_reporting_currency_can_be_configured(self) -> None:
        repositories.create_conversation("session-currency")
        with patch.dict("os.environ", {"COSTWISE_REPORTING_CURRENCY": "CAD"}):
            repositories.save_cost_event(
                session_id="session-currency",
                stage="generation",
                config_id="config-1",
                cost_amount="1.25",
            )

        self.assertEqual(
            repositories.get_conversation_cost("session-currency"),
            {"CAD": Decimal("1.25")},
        )

    def test_reporting_currency_defaults_to_inr(self) -> None:
        repositories.create_conversation("session-default-currency")
        with patch.dict("os.environ", {}, clear=True):
            repositories.save_cost_event(
                session_id="session-default-currency",
                stage="generation",
                config_id="config-1",
                cost_amount="1.25",
            )

        self.assertEqual(
            repositories.get_conversation_cost("session-default-currency"),
            {"INR": Decimal("1.25")},
        )

    def test_cost_aggregation_does_not_round_large_and_small_values(self) -> None:
        repositories.create_conversation("session-precision")
        for amount in ("1E+60", "1E-60"):
            repositories.save_cost_event(
                session_id="session-precision",
                stage="generation",
                config_id="config-1",
                cost_amount=amount,
                currency_code="USD",
            )

        expected = Decimal(f'{"1" + "0" * 60}.{"0" * 59}1')
        self.assertEqual(
            repositories.get_conversation_cost("session-precision"),
            {"USD": expected},
        )

    def test_connection_context_rolls_back_on_exception(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "force rollback"):
            with database.get_connection() as connection:
                connection.execute(
                    "INSERT INTO conversations (session_id) VALUES (?)",
                    ("rolled-back",),
                )
                raise RuntimeError("force rollback")

        with database.get_connection() as connection:
            row = connection.execute(
                "SELECT session_id FROM conversations WHERE session_id = ?",
                ("rolled-back",),
            ).fetchone()
        self.assertIsNone(row)


if __name__ == "__main__":
    unittest.main()
