# app/routes/reports.py

from fastapi import APIRouter, Query, HTTPException
from pydantic import BaseModel
from typing import List, Optional, Tuple
from app.database import get_db

import os
import smtplib
from email.message import EmailMessage

# ✅ reuse your SMS sender (already stable in your project)
from app.services.sms import send_sms, SmsError  # type: ignore

# ✅ ensure incoming_messages / rules tables exist for auto-reply stats
from app.services.auto_reply import ensure_auto_reply_tables  # type: ignore

router = APIRouter(prefix="/reports", tags=["reports"])


# ---------- Pydantic models ----------

class ReportSummary(BaseModel):
    totalSent: int
    deliveryRate: float
    autoReplyRate: float
    failedCount: int


class FailedLog(BaseModel):
    id: int
    clientId: str
    channel: str
    email: str
    phone: str
    message: str
    reason: str
    timestamp: str


class MessageLog(BaseModel):
    id: int
    clientId: str
    channel: str
    email: Optional[str] = None
    phone: Optional[str] = None
    message: str
    status: Optional[str] = None
    reason: Optional[str] = None
    timestamp: str


class RetryResult(BaseModel):
    ok: bool
    retriedFromId: int
    newLogId: int
    channel: str
    error: Optional[str] = None


# ---------- Helpers ----------

def _month_totals(db) -> Tuple[int, int]:
    row = db.execute(
        """
        SELECT
          COUNT(*) AS total,
          SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS failed
        FROM messages_sent
        WHERE strftime('%Y-%m', created_at) = strftime('%Y-%m','now')
        """
    ).fetchone()

    total = row["total"] or 0
    failed = row["failed"] or 0
    return int(total), int(failed)


def _month_auto_reply(db) -> Tuple[int, int]:
    """
    Returns (received_count, auto_replied_count) for the current month
    based on incoming_messages.reply_sent flag.
    """
    row = db.execute(
        """
        SELECT
          COUNT(*) AS total,
          SUM(CASE WHEN reply_sent = 1 THEN 1 ELSE 0 END) AS replied
        FROM incoming_messages
        WHERE strftime('%Y-%m', received_at) = strftime('%Y-%m','now')
        """
    ).fetchone()

    total = row["total"] or 0
    replied = row["replied"] or 0
    return int(total), int(replied)


def _smtp_send(to_email: str, subject: str, body: str) -> None:
    """
    Simple SMTP sender so Gmail retry works too (if SMTP env is configured).
    Env expected:
      SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SMTP_FROM (optional), SMTP_TLS (optional)
    """
    host = (os.getenv("SMTP_HOST") or "").strip()
    port = int((os.getenv("SMTP_PORT") or "587").strip())
    user = (os.getenv("SMTP_USER") or "").strip()
    pwd = (os.getenv("SMTP_PASS") or "").strip()
    use_tls = (os.getenv("SMTP_TLS") or "1").strip().lower() in ("1", "true", "yes", "y", "on")
    from_addr = (os.getenv("SMTP_FROM") or user).strip()

    if not host or not user or not pwd or not from_addr:
        raise RuntimeError("SMTP is not configured (.env SMTP_HOST/SMTP_USER/SMTP_PASS/SMTP_FROM)")

    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = to_email
    msg["Subject"] = subject or "AINS Notification"
    msg.set_content(body or "")

    with smtplib.SMTP(host, port, timeout=20) as s:
        s.ehlo()
        if use_tls:
            s.starttls()
            s.ehlo()
        s.login(user, pwd)
        s.send_message(msg)


def _log_attempt(
    *,
    client_code: str,
    channel: str,
    email: str,
    phone: str,
    content: str,
    status: str,
    error: str,
) -> int:
    with get_db() as db:
        cur = db.execute(
            """
            INSERT INTO messages_sent (client_code, channel, email, phone, content, status, error)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (client_code, channel, email, phone, content, status, error),
        )
        db.commit()
        return int(cur.lastrowid)


# ---------- Endpoints ----------

@router.get("/summary", response_model=ReportSummary)
def get_summary():
    with get_db() as db:
        # make sure incoming_messages table exists before we query it
        ensure_auto_reply_tables()

        total, failed = _month_totals(db)
        recv_total, recv_replied = _month_auto_reply(db)

    # delivery %
    if total > 0:
        delivered = total - failed
        delivery_rate = round((delivered * 100.0) / total, 1)
    else:
        delivery_rate = 0.0

    # auto-reply %
    if recv_total > 0:
        auto_reply_rate = round((recv_replied * 100.0) / recv_total, 1)
    else:
        auto_reply_rate = 0.0

    return ReportSummary(
        totalSent=total,
        deliveryRate=delivery_rate,
        autoReplyRate=auto_reply_rate,
        failedCount=failed,
    )


@router.get("/failed", response_model=List[FailedLog])
def get_failed(limit: int = Query(50, ge=1, le=500)):
    with get_db() as db:
        rows = db.execute(
            """
            SELECT
              id,
              client_code,
              channel,
              COALESCE(email, '') AS email,
              COALESCE(phone, '') AS phone,
              content,
              COALESCE(error, 'Unknown error') AS reason,
              created_at
            FROM messages_sent
            WHERE status = 'error'
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    return [
        FailedLog(
            id=row["id"],
            clientId=row["client_code"],
            channel=row["channel"],
            email=row["email"],
            phone=row["phone"],
            message=row["content"],
            reason=row["reason"],
            timestamp=row["created_at"],
        )
        for row in rows
    ]


@router.get("/logs", response_model=List[MessageLog])
def get_logs(limit: int = Query(200, ge=1, le=2000)):
    with get_db() as db:
        rows = db.execute(
            """
            SELECT
              id,
              client_code,
              channel,
              email,
              phone,
              content,
              status,
              error,
              created_at
            FROM messages_sent
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    return [
        MessageLog(
            id=row["id"],
            clientId=row["client_code"],
            channel=row["channel"],
            email=row["email"],
            phone=row["phone"],
            message=row["content"],
            status=row["status"],
            reason=(row["error"] or None),
            timestamp=row["created_at"],
        )
        for row in rows
    ]


@router.post("/retry/{message_id}", response_model=RetryResult)
def retry_message(message_id: int):
    """
    ✅ REAL RETRY:
    - pulls original row from messages_sent
    - resends using stored channel + email/phone + content
    - logs a NEW row as the retry attempt
    - if successful, original failed row is marked resolved so it disappears
      from the Failed Message Logs list.
    """
    with get_db() as db:
        row = db.execute(
            """
            SELECT id, client_code, channel,
                   COALESCE(email,'') AS email,
                   COALESCE(phone,'') AS phone,
                   content
            FROM messages_sent
            WHERE id = ?
            """,
            (message_id,),
        ).fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Message log not found")

    client_code = row["client_code"]
    channel = (row["channel"] or "").strip()
    email = (row["email"] or "").strip()
    phone = (row["phone"] or "").strip()
    content = (row["content"] or "").strip()

    if not content:
        raise HTTPException(status_code=400, detail="Message content is empty")

    # Try resend
    err = ""
    status = "sent"

    try:
        if channel in ("SMS", "Both"):
            if not phone:
                raise RuntimeError("No phone saved for this message log")
            send_sms(phone, content)

        if channel in ("Gmail", "Both"):
            if not email:
                raise RuntimeError("No email saved for this message log")
            # subject is not stored per row in schema; keep simple
            _smtp_send(email, "AINS Notification", content)

    except (SmsError, Exception) as e:
        status = "error"
        err = str(e)[:500]

    # log the retry attempt as a new row
    new_id = _log_attempt(
        client_code=client_code,
        channel=channel if channel else "SMS",
        email=email,
        phone=phone,
        content=content,
        status=status,
        error=err,
    )

    # ✅ If retry succeeded, mark the original failed row as resolved
    #    so it no longer appears in /reports/failed (status='error' only).
    if status != "error":
        with get_db() as db:
            db.execute(
                "UPDATE messages_sent SET status = 'resolved' WHERE id = ? AND status = 'error'",
                (message_id,),
            )
            db.commit()

    return RetryResult(
        ok=(status != "error"),
        retriedFromId=message_id,
        newLogId=new_id,
        channel=channel,
        error=(err or None),
    )


@router.delete("/failed")
def clear_failed():
    """
    ✅ Mark all failed messages (status='error') as 'resolved'
    so they no longer appear in the Failed logs table,
    but remain in the full message logs for history.
    """
    with get_db() as db:
        row = db.execute(
            "SELECT COUNT(*) AS c FROM messages_sent WHERE status = 'error'"
        ).fetchone()
        count = int(row["c"] or 0)

        db.execute(
            "UPDATE messages_sent SET status = 'resolved' WHERE status = 'error'"
        )
        db.commit()

    return {"ok": True, "cleared": count}
