from fastapi import APIRouter, Query, HTTPException
from pydantic import BaseModel
from typing import List, Optional
from app.database import get_db
import re
import sqlite3

router = APIRouter(prefix="/contacts", tags=["contacts"])

# ---------- Models ----------

class ContactBase(BaseModel):
    id: Optional[str] = None
    name: str
    phone: Optional[str] = None
    email: Optional[str] = None
    # keep status stored in DB, but UI create can omit it (defaults to active)
    status: Optional[str] = None


class ContactOut(ContactBase):
    id: str
    status: str


class ImportPayload(BaseModel):
    items: List[ContactBase]


# ---------- ID generation helpers ----------

ID_PREFIX = "PPA-"
ID_WIDTH = 5
ID_PATTERN = re.compile(r"^PPA-(\d+)$")


def _next_client_id(db) -> str:
    row = db.execute(
        """
        SELECT client_code
        FROM clients
        WHERE client_code LIKE 'PPA-%'
        ORDER BY client_code DESC
        LIMIT 1
        """
    ).fetchone()

    last_num = 0
    if row:
        last_code = row["client_code"]
        if last_code:
            m = ID_PATTERN.match(last_code)
            if m:
                last_num = int(m.group(1))

    next_num = last_num + 1
    return f"{ID_PREFIX}{next_num:0{ID_WIDTH}d}"


# ---------- Schema guard: ensure status column exists safely ----------

def _ensure_status_column():
    with get_db() as db:
        cols = db.execute("PRAGMA table_info(clients)").fetchall()
        names = {str(c["name"]).lower() for c in cols}
        if "status" not in names:
            db.execute("ALTER TABLE clients ADD COLUMN status TEXT DEFAULT 'active'")
            db.commit()


def _normalize_status(s: str | None) -> str:
    v = (s or "").strip().lower()
    return "inactive" if v == "inactive" else "active"


def _normalize_phone(p: str | None) -> str | None:
    if not p:
        return None
    phone = str(p).strip().replace(" ", "").replace("-", "")

    # 09xxxxxxxxx -> +639xxxxxxxxx
    if phone.startswith("09") and len(phone) == 11:
        return "+63" + phone[1:]

    # ✅ FIX: +6309xxxxxxxxx -> +639xxxxxxxxx
    if phone.startswith("+6309") and len(phone) == 14:
        return "+63" + phone[3:]

    return phone


# ---------- Routes ----------

@router.get("", response_model=List[ContactOut])
def list_contacts():
    _ensure_status_column()

    with get_db() as db:
        rows = db.execute(
            """
            SELECT
              client_code AS id,
              name,
              phone,
              email,
              COALESCE(status, 'active') AS status
            FROM clients
            ORDER BY client_code
            """
        ).fetchall()

    return [
        ContactOut(
            id=str(r["id"]),
            name=str(r["name"]),
            phone=(str(r["phone"]) if r["phone"] is not None else None),
            email=(str(r["email"]) if r["email"] is not None else None),
            status=_normalize_status(r["status"]),
        )
        for r in rows
    ]


@router.post("/import")
def import_contacts(
    payload: ImportPayload,
    mode: str = Query("append", pattern="^(append|replace)$"),
):
    _ensure_status_column()

    items = payload.items or []
    if not items:
        return {"replaced": 0, "inserted": 0, "updated": 0}

    with get_db() as db:
        replaced = 0

        if mode == "replace":
            replaced = db.execute("SELECT COUNT(*) AS c FROM clients").fetchone()["c"]
            db.execute("DELETE FROM clients")

        inserted = 0
        updated = 0

        for item in items:
            cid = (item.id or "").strip()
            if not cid:
                cid = _next_client_id(db)

            exists = (
                db.execute("SELECT 1 FROM clients WHERE client_code = ?", (cid,)).fetchone()
                is not None
            )

            name = (item.name or "").strip()
            if not name:
                continue

            email = (item.email or "").strip() if item.email is not None else ""
            phone = _normalize_phone(item.phone) if item.phone else ""
            status = _normalize_status(item.status)  # if blank -> active

            db.execute(
                """
                INSERT INTO clients (client_code, name, phone, email, status)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(client_code) DO UPDATE SET
                  name   = excluded.name,
                  phone  = excluded.phone,
                  email  = excluded.email,
                  status = excluded.status
                """,
                (cid, name, phone, email, status),
            )

            updated += 1 if exists else 0
            inserted += 0 if exists else 1

        db.commit()

    if mode == "replace":
        return {"replaced": replaced, "inserted": inserted, "updated": updated}
    return {"inserted": inserted, "updated": updated}


class ContactCreate(BaseModel):
    id: Optional[str] = None
    name: str
    phone: Optional[str] = None
    email: Optional[str] = None
    # ✅ optional, default handled in code
    status: Optional[str] = None


@router.post("", response_model=ContactOut, status_code=201)
def create_contact(payload: ContactCreate):
    _ensure_status_column()

    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")

    cid = (payload.id or "").strip()
    email = (payload.email or "").strip() if payload.email is not None else ""
    phone = _normalize_phone(payload.phone) if payload.phone else ""
    status = _normalize_status(payload.status)  # ✅ default active if missing

    with get_db() as db:
        if not cid:
            cid = _next_client_id(db)

        db.execute(
            """
            INSERT INTO clients (client_code, name, phone, email, status)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(client_code) DO UPDATE SET
              name   = excluded.name,
              phone  = excluded.phone,
              email  = excluded.email,
              status = excluded.status
            """,
            (cid, name, phone, email, status),
        )
        db.commit()

    return ContactOut(id=cid, name=name, phone=phone, email=email, status=status)


class StatusPayload(BaseModel):
    status: str


@router.patch("/{client_id}/status")
def set_contact_status(client_id: str, payload: StatusPayload):
    _ensure_status_column()

    cid = (client_id or "").strip()
    if not cid:
        raise HTTPException(status_code=400, detail="Client ID is required")

    status = _normalize_status(payload.status)

    with get_db() as db:
        row = db.execute("SELECT 1 FROM clients WHERE client_code = ?", (cid,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Contact not found")

        db.execute("UPDATE clients SET status=? WHERE client_code=?", (status, cid))
        db.commit()

    return {"ok": True, "id": cid, "status": status}


@router.delete("/{client_id}")
def delete_contact(client_id: str):
    """
    ✅ Permanent delete that won't fail FK:
    - delete dependent rows first (messages_sent, incoming_messages)
    - then delete client
    """
    cid = (client_id or "").strip()
    if not cid:
        raise HTTPException(status_code=400, detail="Client ID is required")

    try:
        with get_db() as db:
            # delete children FIRST to satisfy FK constraints
            db.execute("DELETE FROM messages_sent WHERE client_code = ?", (cid,))
            db.execute("DELETE FROM incoming_messages WHERE client_code = ?", (cid,))

            cur = db.execute("DELETE FROM clients WHERE client_code = ?", (cid,))
            db.commit()

        deleted = cur.rowcount or 0
        return {"deleted": bool(deleted), "id": cid}

    except sqlite3.IntegrityError:
        # if any other FK exists in future
        raise HTTPException(
            status_code=409,
            detail="Cannot delete contact because related records exist.",
        )
