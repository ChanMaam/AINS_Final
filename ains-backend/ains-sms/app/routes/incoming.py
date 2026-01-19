# app/routes/incoming.py

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel
from datetime import datetime

from app.database import get_db

# If later you create a real GSM helper (e.g. app/services/sms.py),
# you can import it here. For now we keep this stub import pattern.
try:  # type: ignore
    from app.services.sms import send_sms  # you can implement this later
except Exception:  # pragma: no cover
    send_sms = None  # auto-reply will be logged but not actually sent

router = APIRouter(prefix="/incoming", tags=["incoming"])


# ---------- Pydantic models ----------

class IncomingSms(BaseModel):
    """
    Payload coming from Raspberry Pi / GSM listener.
    """
    from_number: str          # sender phone number
    body: str                 # SMS text
    client_id: str | None = None  # optional client ID (PPA-00001, etc.)


class IncomingResult(BaseModel):
    ok: bool
    auto_replied: bool
    rule_id: str | None = None
    reply_text: str | None = None
    error: str | None = None


# ---------- Helpers ----------

def _create_incoming_table(db) -> None:
    """
    Make sure the incoming_messages table exists.

    **Must match schema.sql**:

      CREATE TABLE IF NOT EXISTS incoming_messages (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        from_number    TEXT NOT NULL,
        client_code    TEXT,
        body           TEXT NOT NULL,
        received_at    TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
        matched_rule_id TEXT,
        reply_sent     INTEGER NOT NULL DEFAULT 0,
        reply_text     TEXT,
        error          TEXT
      );
    """
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS incoming_messages (
          id              INTEGER PRIMARY KEY AUTOINCREMENT,
          from_number     TEXT NOT NULL,
          client_code     TEXT,
          body            TEXT NOT NULL,
          received_at     TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
          matched_rule_id TEXT,
          reply_sent      INTEGER NOT NULL DEFAULT 0,
          reply_text      TEXT,
          error           TEXT
        )
        """
    )


def _find_matching_rule(db, msg: IncomingSms):
    """
    Look up enabled rules from the SAME TABLE used by settings/Auto Replies:

      auto_reply_rules (
        id, name, enabled, match_client_id, match_contains, reply_template, ...
      )
    """
    rows = db.execute(
        """
        SELECT id,
               name,
               enabled,
               match_client_id,
               match_contains,
               reply_template
        FROM auto_reply_rules
        WHERE enabled = 1
        ORDER BY id
        """
    ).fetchall()

    text_lower = msg.body.lower()

    for row in rows:
        match_client = row.get("match_client_id")
        match_contains = row.get("match_contains")

        # --- clientId condition ---
        if match_client:
            if not msg.client_id:
                continue
            if msg.client_id.lower() != match_client.lower():
                continue

        # --- contains condition ---
        if match_contains:
            if match_contains.lower() not in text_lower:
                continue

        # If both checks pass (or both are empty) → this rule matches
        return row

    return None


def _render_reply(template: str, msg: IncomingSms) -> str:
    """
    Very small templating: supports {{clientId}} and {{from}}.
    """
    result = template.replace("{{clientId}}", msg.client_id or "")
    result = result.replace("{{from}}", msg.from_number)
    return result


# ---------- Route ----------

@router.post("/sms", response_model=IncomingResult)
def handle_incoming_sms(payload: IncomingSms) -> IncomingResult:
    """
    Called by Raspberry Pi (or Postman) when a new SMS arrives on the GSM.

    Flow:
      - ensure incoming_messages table exists
      - find an enabled auto_reply_rule that matches
      - (try to) send SMS auto-reply (if configured)
      - log everything into incoming_messages
    """

    auto_replied = False
    rule_id: str | None = None
    reply_text: str | None = None
    error: str | None = None

    with get_db() as db:
        _create_incoming_table(db)

        # 1) find a matching rule, if any
        rule = _find_matching_rule(db, payload)

        if rule is not None:
            rule_id = rule["id"]
            reply_text = _render_reply(rule["reply_template"], payload)

            # 2) try to send SMS via GSM helper (if available)
            if send_sms is None:
                # GSM integration not wired yet
                error = "send_sms helper not available (configure GSM integration)"
            else:
                try:
                    # assumes send_sms(to_number: str, text: str)
                    send_sms(payload.from_number, reply_text)
                    auto_replied = True
                except Exception as exc:  # pragma: no cover
                    error = f"Failed to send SMS: {exc}"

        # 3) log the incoming message (always)
        db.execute(
            """
            INSERT INTO incoming_messages (
              from_number,
              client_code,
              body,
              received_at,
              matched_rule_id,
              reply_sent,
              reply_text,
              error
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.from_number,
                payload.client_id,
                payload.body,
                datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
                rule_id,
                1 if auto_replied and error is None else 0,
                reply_text,
                error,
            ),
        )
        db.commit()

    return IncomingResult(
        ok=True,
        auto_replied=auto_replied,
        rule_id=rule_id,
        reply_text=reply_text,
        error=error,
    )
