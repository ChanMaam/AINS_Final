# app/routes/dashboard.py
from fastapi import APIRouter
from pydantic import BaseModel
from typing import List, Literal
from app.database import get_db

# ✅ make sure incoming_messages exists (auto-reply tables)
from app.services.auto_reply import ensure_auto_reply_tables  # type: ignore

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

StatusLiteral = Literal["success", "error", "info"]


class DashboardCounts(BaseModel):
    scheduled: int
    totalSent: int
    receivedToday: int
    failed: int


class ActivityItem(BaseModel):
    time: str
    action: str
    status: StatusLiteral


class SystemStatus(BaseModel):
    gsmConnected: bool
    gsmSignal: str | None = None
    dbOk: bool
    queueStatus: str


class DashboardSummary(BaseModel):
    counts: DashboardCounts
    recent: List[ActivityItem]
    system: SystemStatus


@router.get("/summary", response_model=DashboardSummary)
def get_dashboard_summary():
    with get_db() as db:
        # ✅ make sure auto-reply tables (incl. incoming_messages) exist
        ensure_auto_reply_tables()

        # ---- scheduled messages ----
        try:
            row = db.execute(
                "SELECT COUNT(*) AS c FROM scheduled_messages WHERE status = 'scheduled'"
            ).fetchone()
            scheduled = int(row["c"] or 0)
        except Exception:
            scheduled = 0

        # ---- total sent / failed ----
        row = db.execute(
            "SELECT COUNT(*) AS c FROM messages_sent WHERE status = 'sent'"
        ).fetchone()
        total_sent = int(row["c"] or 0)

        row = db.execute(
            "SELECT COUNT(*) AS c FROM messages_sent WHERE status = 'error'"
        ).fetchone()
        failed = int(row["c"] or 0)

        # ---- messages received today (from incoming_messages, UTC-based) ----
        try:
            row = db.execute(
                """
                SELECT COUNT(*) AS c
                FROM incoming_messages
                WHERE strftime('%Y-%m-%d', received_at) = strftime('%Y-%m-%d','now')
                """
            ).fetchone()
            received_today = int(row["c"] or 0)
        except Exception:
            received_today = 0

        # ---- recent activity from messages_sent ----
        rows = db.execute(
            """
            SELECT id, client_code, channel, content, status, created_at
            FROM messages_sent
            ORDER BY id DESC
            LIMIT 50
            """
        ).fetchall()

        recent: List[ActivityItem] = []
        for r in rows:
            raw_status = str(r["status"] or "").lower()

            if raw_status == "sent":
                status: StatusLiteral = "success"
            elif raw_status == "error":
                status = "error"
            else:
                status = "info"

            channel = str(r["channel"] or "SMS")
            client_code = str(r["client_code"] or "Unknown")
            action = f"Message via {channel} to {client_code}"

            recent.append(
                ActivityItem(
                    time=str(r["created_at"]),
                    action=action,
                    status=status,
                )
            )

        # ---- system status (stub) ----
        system = SystemStatus(
            gsmConnected=True,
            gsmSignal="Unknown",
            dbOk=True,
            queueStatus="Idle",
        )

        counts = DashboardCounts(
            scheduled=scheduled,
            totalSent=total_sent,
            receivedToday=received_today,
            failed=failed,
        )

        return DashboardSummary(counts=counts, recent=recent, system=system)
