from __future__ import annotations

import re
from typing import Optional, Tuple

from app.database import get_db


def ensure_auto_reply_tables() -> None:
    # matches your schema.sql (no extra columns)
    with get_db() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS auto_reply_rules (
              id              TEXT PRIMARY KEY,
              name            TEXT NOT NULL,
              enabled         INTEGER NOT NULL DEFAULT 1,
              match_client_id TEXT,
              match_contains  TEXT,
              reply_template  TEXT NOT NULL,
              created_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
              updated_at      TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            )
            """
        )

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS incoming_messages (
              id              INTEGER PRIMARY KEY AUTOINCREMENT,
              from_number     TEXT NOT NULL,
              client_code     TEXT,
              body            TEXT NOT NULL,
              received_at     TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),\
              matched_rule_id TEXT,
              reply_sent      INTEGER NOT NULL DEFAULT 0,
              reply_text      TEXT,
              error           TEXT,
              FOREIGN KEY (client_code) REFERENCES clients(client_code),
              FOREIGN KEY (matched_rule_id) REFERENCES auto_reply_rules(id)
            )
            """
        )

        db.execute("CREATE INDEX IF NOT EXISTS idx_rules_enabled ON auto_reply_rules(enabled)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_incoming_from_number ON incoming_messages(from_number)")
        db.commit()


def _normalize_phone(p: str) -> str:
    s = (p or "").strip()
    s = s.replace(" ", "").replace("-", "")
    # make comparable:
    if s.startswith("09") and len(s) == 11:
        return "+63" + s[1:]
    return s


def _looks_like_phone(sender: str) -> bool:
    s = (sender or "").strip()
    if s.startswith("+") and s[1:].isdigit() and len(s) >= 10:
        return True
    if s.startswith("09") and s.isdigit() and len(s) == 11:
        return True
    # allow numeric short codes but we don't want to auto reply to those:
    return False


def find_client_by_phone(sender_phone: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Returns (client_code, client_name) or (None, None)
    """
    n = _normalize_phone(sender_phone)

    with get_db() as db:
        rows = db.execute("SELECT client_code, name, phone FROM clients").fetchall()

    for r in rows:
        ph = r["phone"]
        if not ph:
            continue
        if _normalize_phone(ph) == n:
            return r["client_code"], r["name"]

    return None, None


def match_rule(*, client_code: str | None, incoming_text: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Finds first enabled rule that matches.
    Rule match logic:
      - if match_client_id is set: must equal client_code
      - if match_contains is set: ANY of the comma-separated keywords
        must be substring of incoming_text (case-insensitive)
      - ignores rules with no conditions (prevents replying to everything)

    Examples for match_contains field:
      "requirement"
      "requirement, requirements"
      "schedule, appointment, sched"
    """
    text = (incoming_text or "").strip().lower()

    with get_db() as db:
        rows = db.execute(
            """
            SELECT id, match_client_id, match_contains, reply_template
            FROM auto_reply_rules
            WHERE enabled = 1
            ORDER BY id
            """
        ).fetchall()

    for r in rows:
        match_client = (r["match_client_id"] or "").strip()
        raw_contains = (r["match_contains"] or "").strip()

        # Skip dangerous "match everything"
        if not match_client and not raw_contains:
            continue

        # 1) client ID exact match (if specified)
        if match_client:
            if not client_code:
                continue
            if client_code.strip().lower() != match_client.lower():
                continue

        # 2) text contains ANY of the comma-separated keywords (if specified)
        if raw_contains:
            # split by comma, trim spaces, lowercase, remove empties
            needles = [
                part.strip().lower()
                for part in raw_contains.split(",")
                if part.strip()
            ]

            # if nothing usable after cleaning, skip this rule
            if not needles:
                continue

            # require that at least ONE keyword appears in the incoming text
            if not any(needle in text for needle in needles):
                continue

        # If we get here, this rule matches
        return str(r["id"]), str(r["reply_template"])

    return None, None


def render_template(template: str, *, client_name: str | None, client_code: str | None, incoming: str) -> str:
    """
    Supported tokens:
      {{clientName}} {{clientId}} {{clientCode}} {{incoming}}
    """
    t = template or ""
    t = t.replace("{{clientName}}", client_name or "")
    t = t.replace("{{clientId}}", client_code or "")
    t = t.replace("{{clientCode}}", client_code or "")
    t = t.replace("{{incoming}}", incoming or "")
    return t.strip()
