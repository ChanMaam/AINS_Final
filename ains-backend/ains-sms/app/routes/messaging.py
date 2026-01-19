from fastapi import APIRouter, HTTPException, BackgroundTasks
from pydantic import BaseModel, Field
from typing import Literal, List, Optional

from app.database import get_db

import os
import smtplib
from email.message import EmailMessage
from datetime import datetime
import asyncio
import html
import time
import concurrent.futures
import threading

from app.services.sms import SmsError, send_sms_wait, set_delivery_callback

router = APIRouter(prefix="/messaging", tags=["messaging"])

Channel = Literal["SMS", "Gmail", "Both"]

# ✅ now includes delivered (because SIM900A +CDS can confirm delivery)
Status = Literal["queued", "sending", "sent", "failed", "delivered"]


class SendMessageRequest(BaseModel):
    channel: Channel
    content: str
    recipients: List[str] = Field(default_factory=list)
    subject: Optional[str] = None


class ScheduleMessageRequest(SendMessageRequest):
    scheduled_for: str = Field(..., alias="scheduledFor")


class MessageOut(BaseModel):
    id: int
    clientId: str
    channel: Channel
    content: str
    createdAt: str
    status: str | None = None


SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASS = os.getenv("SMTP_PASS")
FROM_EMAIL = os.getenv("FROM_EMAIL") or SMTP_USER

EMAIL_SUBJECT_TEMPLATE = os.getenv("EMAIL_SUBJECT_TEMPLATE", "AINS Notification")
SMS_THROTTLE_MS = int(os.getenv("SMS_THROTTLE_MS", "1200"))

# ✅ per-recipient time limits
SMS_SEND_TIMEOUT_SECONDS = int(os.getenv("SMS_SEND_TIMEOUT_SECONDS", "25"))
EMAIL_SEND_TIMEOUT_SECONDS = int(os.getenv("EMAIL_SEND_TIMEOUT_SECONDS", "25"))

EMAIL_TEXT_TEMPLATE = (
    "Good day {client_name},\n\n"
    "{message}\n\n"
    "Client ID: {client_code}\n"
    "Parole and Probation Administration - Misamis Oriental\n"
    "Automated Inquiry and Notification System (AINS)\n\n"
    "This is an automated message. Please do not reply."
)

EMAIL_HTML_TEMPLATE = """
<html>
  <body style="margin:0; padding:0; background:#f3f5f9; font-family: Arial, sans-serif; line-height: 1.5; color: #0C1D40;">
    <div style="max-width: 680px; margin: 0 auto; padding: 24px;">
      <div style="border-radius: 16px; overflow: hidden; box-shadow: 0 10px 25px rgba(0,0,0,0.08); background: #ffffff;">
        <div style="background:#0C1D40; padding: 18px 22px;">
          <div style="color:#E8B86D; font-size: 22px; font-weight: 800; letter-spacing: .5px;">
            AINS Notification
          </div>
          <div style="color:#d6deee; font-size: 13px; margin-top: 2px;">
            Parole and Probation Administration – Misamis Oriental
          </div>
        </div>

        <div style="padding: 22px;">
          <div style="font-size: 18px; margin-bottom: 14px;">
            Good day <strong>{client_name}</strong>,
          </div>

          <div style="background:#f6f9ff; border: 1px solid #e3ecff; border-radius: 14px; padding: 16px;">
            <div style="font-size: 15px; color:#0C1D40; text-align:left; line-height:1.6;">
              {message_html}
            </div>
          </div>

          <div style="margin-top: 18px; font-size: 14px; color:#2b3b5c;">
            <strong>Client ID:</strong> {client_code}<br/>
            Automated Inquiry and Notification System (AINS)
          </div>

          <div style="margin-top: 18px; font-size: 12px; color:#6f7f9b;">
            This is an automated message from the PPA Office system. Please do not reply to this email.
          </div>
        </div>
      </div>
    </div>
  </body>
</html>
"""


def build_email_bodies(client_name: str, client_code: str, message: str) -> tuple[str, str]:
    text_body = EMAIL_TEXT_TEMPLATE.format(
        client_name=client_name,
        client_code=client_code,
        message=message,
    )

    safe_client_name = html.escape(client_name or "")
    safe_client_code = html.escape(client_code or "")

    safe_msg = html.escape(message or "").replace("\r\n", "\n").replace("\r", "\n")
    message_html = safe_msg.replace("\n", "<br/>")

    html_body = EMAIL_HTML_TEMPLATE.format(
        client_name=safe_client_name,
        client_code=safe_client_code,
        message_html=message_html,
    )

    return text_body, html_body


def send_email(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str | None = None,
    smtp: smtplib.SMTP | None = None,
) -> None:
    if not (SMTP_USER and SMTP_PASS):
        raise RuntimeError("SMTP_USER / SMTP_PASS not configured in .env")

    msg = EmailMessage()
    msg["From"] = FROM_EMAIL
    msg["To"] = to_email
    msg["Subject"] = subject

    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    if smtp is not None:
        smtp.send_message(msg)
        return

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)


def _normalize_phone(p: str | None) -> str | None:
    if not p:
        return None
    phone = str(p).strip().replace(" ", "").replace("-", "")
    if phone.startswith("09") and len(phone) == 11:
        return "+63" + phone[1:]

    # ✅ FIX: +6309xxxxxxxxx -> +639xxxxxxxxx
    if phone.startswith("+6309") and len(phone) == 14:
        return "+63" + phone[3:]

    return phone


def _fetch_clients(recipients: list[str]) -> dict:
    if not recipients:
        return {}

    placeholders = ",".join("?" for _ in recipients)

    with get_db() as db:
        rows = db.execute(
            f"""
            SELECT client_code, name, email, phone
            FROM clients
            WHERE client_code IN ({placeholders})
            """,
            recipients,
        ).fetchall()

    return {r["client_code"]: dict(r) for r in rows}


def _insert_log(
    *,
    client_code: str,
    channel: str,
    email: str | None,
    phone: str | None,
    content: str,
    status: str,
    error: str | None,
) -> int:
    with get_db() as db:
        cur = db.execute(
            """
            INSERT INTO messages_sent
              (client_code, channel, email, phone, content, status, error)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (client_code, channel, email, phone, content, status, error),
        )
        db.commit()
        return int(cur.lastrowid)


def _update_log(*, log_id: int, status: str, error: str | None) -> None:
    with get_db() as db:
        db.execute(
            """
            UPDATE messages_sent
            SET status = ?, error = ?
            WHERE id = ?
            """,
            (status, error, log_id),
        )
        db.commit()


# -------------------------------------------------------------------
# ✅ MR->Log mapping (no DB changes needed, accurate delivered updates)
# -------------------------------------------------------------------
_MR_TO_LOG: dict[int, int] = {}
_MR_LOCK = threading.Lock()

def _remember_mr(mr: int | None, log_id: int) -> None:
    if mr is None:
        return
    with _MR_LOCK:
        _MR_TO_LOG[int(mr)] = int(log_id)

def _pop_log_by_mr(mr: int | None) -> int | None:
    if mr is None:
        return None
    with _MR_LOCK:
        return _MR_TO_LOG.pop(int(mr), None)


def _delivery_callback_from_sms(cds: dict) -> None:
    """
    cds example:
      {"mr":103, "to":"+639...", "tp_st":0, "delivered":True, ...}
    Update that message row to delivered.
    """
    try:
        if not cds:
            return

        delivered = bool(cds.get("delivered"))
        if not delivered:
            return

        mr = cds.get("mr")
        phone = cds.get("to") or None

        # 1) Prefer exact match by MR -> log_id (best)
        log_id = _pop_log_by_mr(mr)
        if log_id:
            _update_log(log_id=log_id, status="delivered", error=None)
            return

        # 2) Fallback match: latest sent row by phone
        if phone:
            with get_db() as db:
                row = db.execute(
                    """
                    SELECT id
                    FROM messages_sent
                    WHERE phone = ?
                      AND status = 'sent'
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (phone,),
                ).fetchone()
                if row:
                    db.execute(
                        """
                        UPDATE messages_sent
                        SET status='delivered', error=NULL
                        WHERE id=?
                        """,
                        (row["id"],),
                    )
                    db.commit()

    except Exception as e:
        print("Delivery callback error:", e)


# ✅ register callback ONCE at import
set_delivery_callback(_delivery_callback_from_sms)


# ---------- timeout wrappers ----------

def _sms_send_once(phone: str, content: str) -> int | None:
    # ✅ uses persistent modem worker so +CDS is captured
    return send_sms_wait(phone, content, timeout_s=SMS_SEND_TIMEOUT_SECONDS)


def _send_sms_with_timeout(phone: str, content: str, timeout_s: int) -> int | None:
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(_sms_send_once, phone, content)
        try:
            return fut.result(timeout=timeout_s)
        except concurrent.futures.TimeoutError:
            raise SmsError(f"SMS send timeout after {timeout_s}s")
        except Exception as e:
            raise SmsError(str(e))


def _send_email_with_timeout(
    smtp: smtplib.SMTP,
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    timeout_s: int,
) -> None:
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(send_email, to_email, subject, text_body, html_body, smtp)
        try:
            fut.result(timeout=timeout_s)
        except concurrent.futures.TimeoutError:
            raise RuntimeError(f"Email send timeout after {timeout_s}s")


def _send_bulk_now(*, channel: Channel, content: str, recipients: list[str], subject: str | None):
    clients_by_id = _fetch_clients(recipients)

    needs_sms = channel in ("SMS", "Both")
    needs_email = channel in ("Gmail", "Both")

    smtp: smtplib.SMTP | None = None
    smtp_error: str | None = None

    if needs_email:
        try:
            if not (SMTP_USER and SMTP_PASS):
                raise RuntimeError("SMTP_USER / SMTP_PASS not configured in .env")
            smtp = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15)
            smtp.ehlo()
            smtp.starttls()
            smtp.ehlo()
            smtp.login(SMTP_USER, SMTP_PASS)
        except Exception as e:
            smtp_error = str(e)[:500]
            smtp = None

    try:
        for cid in recipients:
            client = clients_by_id.get(cid)

            if not client:
                _insert_log(
                    client_code=cid,
                    channel=channel,
                    email=None,
                    phone=None,
                    content=content,
                    status="failed",
                    error="Unknown client ID",
                )
                continue

            email = (client.get("email") or None)
            phone = _normalize_phone(client.get("phone"))
            client_name = (client.get("name") or cid)

            # log immediately
            log_id = _insert_log(
                client_code=cid,
                channel=channel,
                email=email,
                phone=phone,
                content=content,
                status="queued",
                error=None,
            )

            _update_log(log_id=log_id, status="sending", error=None)

            status = "sent"
            err: str | None = None

            try:
                subject_template = subject or EMAIL_SUBJECT_TEMPLATE
                final_subject = subject_template.format(client_name=client_name, client_code=cid)

                # SMS
                if needs_sms and phone:
                    mr = _send_sms_with_timeout(phone, content, SMS_SEND_TIMEOUT_SECONDS)
                    _remember_mr(mr, log_id)  # ✅ so +CDS updates the exact row

                    if SMS_THROTTLE_MS > 0:
                        time.sleep(SMS_THROTTLE_MS / 1000.0)

                # Email
                if needs_email and email:
                    if smtp_error or not smtp:
                        raise RuntimeError(smtp_error or "SMTP not available")
                    text_body, html_body = build_email_bodies(client_name, cid, content)
                    _send_email_with_timeout(
                        smtp, email, final_subject, text_body, html_body, EMAIL_SEND_TIMEOUT_SECONDS
                    )

            except (SmsError, Exception) as e:
                status = "failed"
                err = str(e)[:500]

            _update_log(log_id=log_id, status=status, error=err)

    finally:
        try:
            if smtp:
                smtp.quit()
        except Exception:
            pass


@router.post("/send", status_code=202)
def send_message(payload: SendMessageRequest, background: BackgroundTasks):
    if not payload.recipients:
        raise HTTPException(status_code=400, detail="No recipients provided")

    background.add_task(
        _send_bulk_now,
        channel=payload.channel,
        content=payload.content,
        recipients=payload.recipients,
        subject=payload.subject,
    )

    return {"ok": True, "queued": True, "count": len(payload.recipients)}


@router.post("/schedule", status_code=202)
def schedule_message(payload: ScheduleMessageRequest):
    if not payload.recipients:
        raise HTTPException(status_code=400, detail="No recipients provided")

    try:
        datetime.fromisoformat(payload.scheduled_for)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid scheduled_for format")

    with get_db() as db:
        db.execute(
            """
            INSERT INTO scheduled_messages
              (channel, content, subject, recipients, scheduled_for, status)
            VALUES (?, ?, ?, ?, ?, 'scheduled')
            """,
            (
                payload.channel,
                payload.content,
                payload.subject,
                ",".join(payload.recipients),
                payload.scheduled_for,
            ),
        )
        db.commit()

    return {"ok": True}


@router.get("/recent", response_model=list[MessageOut])
def recent_messages(limit: int = 200):
    if limit < 1:
        limit = 1
    if limit > 500:
        limit = 500

    with get_db() as db:
        rows = db.execute(
            """
            SELECT id, client_code, channel, content, created_at, status
            FROM messages_sent
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    return [
        MessageOut(
            id=row["id"],
            clientId=row["client_code"],
            channel=row["channel"],
            content=row["content"],
            createdAt=row["created_at"],
            status=row["status"],
        )
        for row in rows
    ]


@router.delete("/recent")
def clear_recent_messages():
    with get_db() as db:
        row = db.execute("SELECT COUNT(*) AS c FROM messages_sent").fetchone()
        deleted = int(row["c"] if row else 0)
        db.execute("DELETE FROM messages_sent")
        db.commit()

    return {"ok": True, "deleted": deleted}


_scheduler_started = False


async def _scheduler_loop():
    while True:
        try:
            now_iso = datetime.now().isoformat(timespec="minutes")

            with get_db() as db:
                rows = db.execute(
                    """
                    SELECT id, channel, content, subject, recipients, scheduled_for
                    FROM scheduled_messages
                    WHERE status = 'scheduled'
                      AND scheduled_for <= ?
                    ORDER BY scheduled_for ASC
                    LIMIT 20
                    """,
                    (now_iso,),
                ).fetchall()

                ids = [r["id"] for r in rows]
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    db.execute(
                        f"UPDATE scheduled_messages SET status='sending' WHERE id IN ({placeholders})",
                        ids,
                    )
                    db.commit()

            for row in rows:
                recips = [r.strip() for r in (row["recipients"] or "").split(",") if r.strip()]
                try:
                    _send_bulk_now(
                        channel=row["channel"],
                        content=row["content"],
                        recipients=recips,
                        subject=row["subject"],
                    )
                    with get_db() as db:
                        db.execute(
                            """
                            UPDATE scheduled_messages
                            SET status='sent',
                                sent_at=(strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                                error=NULL
                            WHERE id=?
                            """,
                            (row["id"],),
                        )
                        db.commit()
                except Exception as e:
                    with get_db() as db:
                        db.execute(
                            """
                            UPDATE scheduled_messages
                            SET status='failed',
                                error=?
                            WHERE id=?
                            """,
                            (str(e)[:500], row["id"]),
                        )
                        db.commit()

        except Exception as e:
            print("Scheduler error:", e)

        await asyncio.sleep(30)


def start_scheduler():
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True
    loop = asyncio.get_event_loop()
    loop.create_task(_scheduler_loop())
