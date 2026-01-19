# app/routes/rules.py
from typing import List, Optional
import sqlite3
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.database import get_db

router = APIRouter(prefix="/rules", tags=["rules"])


# --------- Models (aligned with lib/types/api.ts) ---------

class Match(BaseModel):
    clientId: Optional[str] = None
    channel: Optional[str] = None  # ignored for now (SMS only)
    contains: Optional[str] = None


class Reply(BaseModel):
    template: Optional[str] = None
    channel: Optional[str] = None  # ignored for now (SMS only)


class Rule(BaseModel):
    id: str
    name: str
    enabled: bool = True
    match: Match
    reply: Reply


class RulePartial(BaseModel):
    name: Optional[str] = None
    enabled: Optional[bool] = None
    match: Optional[Match] = None
    reply: Optional[Reply] = None


# --------- Helpers ---------

def _ensure_table(db):
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS auto_reply_rules (
          id TEXT PRIMARY KEY,
          name TEXT NOT NULL,
          enabled INTEGER NOT NULL DEFAULT 1,
          match_client_id TEXT,
          match_contains TEXT,
          reply_template TEXT NOT NULL,
          updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
        )
        """
    )


def _row_to_dict(row: sqlite3.Row) -> dict:
    # sqlite3.Row -> dict with keys (so .get works)
    return {k: row[k] for k in row.keys()}


def _clean_opt(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    v = str(s).strip()
    return v if v != "" else None


def _row_to_rule(row: dict) -> Rule:
    return Rule(
        id=str(row["id"]),
        name=str(row["name"]),
        enabled=bool(int(row["enabled"])),
        match=Match(
            clientId=row.get("match_client_id"),
            contains=row.get("match_contains"),
            channel="SMS",
        ),
        reply=Reply(
            template=row.get("reply_template"),
            channel="SMS",
        ),
    )


# --------- Endpoints ---------

@router.get("", response_model=List[Rule])
def list_rules():
    with get_db() as db:
        _ensure_table(db)
        rows = db.execute(
            """
            SELECT id, name, enabled, match_client_id, match_contains, reply_template
            FROM auto_reply_rules
            ORDER BY id
            """
        ).fetchall()

    return [_row_to_rule(_row_to_dict(r)) for r in rows]


@router.get("/{rule_id}", response_model=Rule)
def get_rule(rule_id: str):
    with get_db() as db:
        _ensure_table(db)
        row = db.execute(
            """
            SELECT id, name, enabled, match_client_id, match_contains, reply_template
            FROM auto_reply_rules
            WHERE id = ?
            """,
            (rule_id,),
        ).fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Rule not found")

    return _row_to_rule(_row_to_dict(row))


@router.post("", status_code=201)
def create_rule(rule: Rule):
    if not rule.reply or not rule.reply.template:
        raise HTTPException(status_code=400, detail="Reply template is required.")

    rid = (rule.id or "").strip()
    if not rid:
        rid = str(uuid4())

    name = (rule.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Rule name is required.")

    enabled = 1 if bool(rule.enabled) else 0

    match_client_id = _clean_opt(rule.match.clientId if rule.match else None)
    match_contains = _clean_opt(rule.match.contains if rule.match else None)
    reply_template = (rule.reply.template or "").strip()

    if not reply_template:
        raise HTTPException(status_code=400, detail="Reply template is required.")

    with get_db() as db:
        _ensure_table(db)
        try:
            db.execute(
                """
                INSERT INTO auto_reply_rules
                  (id, name, enabled, match_client_id, match_contains, reply_template, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                """,
                (
                    rid,
                    name,
                    enabled,
                    match_client_id,
                    match_contains,
                    reply_template,
                ),
            )
            db.commit()
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="Rule with this ID already exists.")

    return {"ok": True}


@router.patch("/{rule_id}")
def update_rule(rule_id: str, patch: RulePartial):
    with get_db() as db:
        _ensure_table(db)

        row = db.execute(
            "SELECT * FROM auto_reply_rules WHERE id = ?", (rule_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Rule not found")

        # keep sqlite row access, but normalize values safely
        current = _row_to_dict(row)

        name = patch.name.strip() if patch.name is not None else str(current["name"]).strip()
        if not name:
            raise HTTPException(status_code=400, detail="Rule name is required.")

        enabled = (1 if patch.enabled else 0) if patch.enabled is not None else int(current["enabled"])

        match_client_id = (
            _clean_opt(patch.match.clientId)
            if patch.match and patch.match.clientId is not None
            else _clean_opt(current.get("match_client_id"))
        )
        match_contains = (
            _clean_opt(patch.match.contains)
            if patch.match and patch.match.contains is not None
            else _clean_opt(current.get("match_contains"))
        )
        reply_template = (
            (patch.reply.template or "").strip()
            if patch.reply and patch.reply.template is not None
            else str(current.get("reply_template") or "").strip()
        )

        if not reply_template:
            raise HTTPException(status_code=400, detail="Reply template is required.")

        db.execute(
            """
            UPDATE auto_reply_rules
            SET name = ?,
                enabled = ?,
                match_client_id = ?,
                match_contains = ?,
                reply_template = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now')
            WHERE id = ?
            """,
            (name, enabled, match_client_id, match_contains, reply_template, rule_id),
        )
        db.commit()

    return {"ok": True}


@router.delete("/{rule_id}", status_code=204)
def delete_rule(rule_id: str):
    with get_db() as db:
        _ensure_table(db)

        # 🔹 Clear FK references in incoming_messages so delete is allowed
        db.execute(
            """
            UPDATE incoming_messages
            SET matched_rule_id = NULL
            WHERE matched_rule_id = ?
            """,
            (rule_id,),
        )

        # 🔹 Now delete the rule itself
        cur = db.execute(
            "DELETE FROM auto_reply_rules WHERE id = ?",
            (rule_id,),
        )
        db.commit()

    if (cur.rowcount or 0) == 0:
        raise HTTPException(status_code=404, detail="Rule not found")
    # 204 = no body
