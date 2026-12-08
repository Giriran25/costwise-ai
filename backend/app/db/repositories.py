import json
import os
import sqlite3
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation, localcontext
from typing import TypeAlias

from .database import get_connection


MonetaryValue: TypeAlias = Decimal | str | int
Metadata: TypeAlias = Mapping[str, object] | None


def _currency_code(currency_code: str | None) -> str:
    """Resolve a missing currency from configuration without converting amounts."""
    resolved_code = (
        currency_code
        if currency_code is not None
        else os.getenv("COSTWISE_REPORTING_CURRENCY", "INR")
    )
    if not resolved_code.strip():
        raise ValueError("currency_code must not be empty")
    return resolved_code


def _decimal_string(amount: MonetaryValue) -> str:
    """Return a fixed-point decimal string without passing through float."""
    if isinstance(amount, bool) or isinstance(amount, float):
        raise TypeError("Monetary values must be Decimal, str, or int")
    try:
        decimal_amount = Decimal(amount)
    except (InvalidOperation, ValueError) as error:
        raise ValueError(f"Invalid monetary amount: {amount!r}") from error
    if not decimal_amount.is_finite():
        raise ValueError("Monetary values must be finite")
    return format(decimal_amount, "f")


def _serialize_metadata(metadata: Metadata) -> str | None:
    return json.dumps(metadata) if metadata is not None else None


def _inserted_id(cursor: sqlite3.Cursor) -> int:
    if cursor.lastrowid is None:
        raise sqlite3.DatabaseError("SQLite did not return an inserted row ID")
    return cursor.lastrowid


def create_conversation(session_id: str) -> None:
    """Create a conversation; duplicate session IDs raise an integrity error."""
    with get_connection() as connection:
        connection.execute(
            "INSERT INTO conversations (session_id) VALUES (?)",
            (session_id,),
        )


def save_message(
    session_id: str,
    role: str,
    content: str,
    metadata: Metadata = None,
) -> int:
    """Store a message and return its generated message ID."""
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO messages (session_id, role, content, metadata_json)
            VALUES (?, ?, ?, ?)
            """,
            (session_id, role, content, _serialize_metadata(metadata)),
        )
        return _inserted_id(cursor)


def get_conversation_history(session_id: str) -> list[dict[str, object]]:
    """Return messages in chronological order, or an empty list if none exist."""
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT message_id, session_id, role, content, metadata_json, created_at
            FROM messages
            WHERE session_id = ?
            ORDER BY created_at, message_id
            """,
            (session_id,),
        ).fetchall()

    history: list[dict[str, object]] = []
    for row in rows:
        message = dict(row)
        metadata_json = message.pop("metadata_json")
        message["metadata"] = (
            json.loads(metadata_json) if metadata_json is not None else None
        )
        history.append(message)
    return history


def save_policy_rule(
    *,
    policy_id: str,
    policy_version: str,
    category: str,
    employee_grade: str,
    effective_from: str,
    city_tier: str | None = None,
    limit_amount: MonetaryValue | None = None,
    currency_code: str | None = None,
    receipt_threshold_amount: MonetaryValue | None = None,
    claim_deadline_days: int | None = None,
    effective_to: str | None = None,
    is_active: bool = True,
    source_clause_id: str | None = None,
) -> int:
    """Store a policy rule and return its generated rule ID."""
    values = (
        policy_id,
        policy_version,
        category,
        employee_grade,
        city_tier,
        _decimal_string(limit_amount) if limit_amount is not None else None,
        _currency_code(currency_code),
        (
            _decimal_string(receipt_threshold_amount)
            if receipt_threshold_amount is not None
            else None
        ),
        claim_deadline_days,
        effective_from,
        effective_to,
        int(is_active),
        source_clause_id,
    )
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO policy_rules (
                policy_id, policy_version, category, employee_grade, city_tier,
                limit_amount, currency_code, receipt_threshold_amount,
                claim_deadline_days, effective_from, effective_to, is_active,
                source_clause_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        return _inserted_id(cursor)


def get_policy_rule(rule_id: int) -> dict[str, object] | None:
    """Fetch a rule by ID, returning None when it does not exist."""
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM policy_rules WHERE rule_id = ?",
            (rule_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def save_cost_event(
    *,
    stage: str,
    config_id: str,
    cost_amount: MonetaryValue = Decimal("0"),
    session_id: str | None = None,
    turn_id: str | None = None,
    tokens_in: int = 0,
    tokens_out: int = 0,
    cpu_ms: float = 0,
    currency_code: str | None = None,
    cache_hit: bool = False,
    metadata: Metadata = None,
) -> int:
    """Store a cost event and return its generated event ID."""
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO cost_events (
                session_id, turn_id, stage, tokens_in, tokens_out, cpu_ms,
                cost_amount, currency_code, cache_hit, config_id, metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                turn_id,
                stage,
                tokens_in,
                tokens_out,
                cpu_ms,
                _decimal_string(cost_amount),
                _currency_code(currency_code),
                int(cache_hit),
                config_id,
                _serialize_metadata(metadata),
            ),
        )
        return _inserted_id(cursor)


def get_conversation_cost(
    session_id: str,
    currency_code: str | None = None,
) -> dict[str, Decimal]:
    """Sum a conversation's costs exactly, keeping different currencies separate."""
    query = """
        SELECT currency_code, cost_amount
        FROM cost_events
        WHERE session_id = ?
    """
    parameters: tuple[str, ...] = (session_id,)
    if currency_code is not None:
        query += " AND currency_code = ?"
        parameters = (session_id, currency_code)

    with get_connection() as connection:
        rows = connection.execute(query, parameters).fetchall()

    amounts_by_currency: dict[str, list[Decimal]] = {}
    for row in rows:
        amounts_by_currency.setdefault(row["currency_code"], []).append(
            Decimal(row["cost_amount"])
        )

    # Size the context so summing many large amounts cannot round at Decimal's
    # default precision.
    precision = max(
        (
            max(amount.adjusted() for amount in amounts)
            - min(amount.as_tuple().exponent for amount in amounts)
            + len(str(len(amounts)))
            + 1
            for amounts in amounts_by_currency.values()
        ),
        default=28,
    )
    with localcontext() as context:
        context.prec = max(28, precision)
        return {
            currency: sum(amounts, Decimal("0"))
            for currency, amounts in amounts_by_currency.items()
        }
