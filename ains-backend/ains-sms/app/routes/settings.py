# app/routes/settings.py
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr
from app.database import get_db
import os
import secrets
import hashlib
import hmac
import base64

from app.security import create_session_token, decode_session_token, cookie_max_age

# pyserial (already installed in your venv)
try:
    import serial  # type: ignore
except ImportError:
    serial = None

router = APIRouter(prefix="/settings", tags=["settings"])

COOKIE_NAME = "ains_session"

# These are used by your auth.py for the single .env admin login
ADMIN_EMAIL = (os.getenv("ADMIN_EMAIL") or "").strip().lower()
ADMIN_PASSWORD = (os.getenv("ADMIN_PASSWORD") or "").strip()

PBKDF2_ITERS = 200_000


# ----- Models -----

class GsmStatus(BaseModel):
    connected: bool
    signal: str | None = None
    port: str | None = None
    baud: int | None = None
    network: str | None = None


class EmailSettings(BaseModel):
    admin_email: EmailStr
    email_alerts: bool


class AccountDetails(BaseModel):
    email: EmailStr
    full_name: str | None = None


class ChangePasswordPayload(BaseModel):
    current_password: str
    new_password: str


# ----- Helpers -----

def _ensure_auth_users_table(db):
    # match your auth.py table definition (no is_admin column)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS auth_users (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          email TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL,
          full_name TEXT,
          created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
        )
        """
    )


def _default_admin_email() -> str:
    """
    Prefer ADMIN_EMAIL from .env, else fallback to SMTP_USER,
    else use a generic placeholder.
    """
    return (
        os.getenv("ADMIN_EMAIL")
        or os.getenv("SMTP_USER")
        or "admin@example.com"
    )


def _ensure_email_settings_table(db):
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS email_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            admin_email TEXT NOT NULL,
            email_alerts INTEGER NOT NULL DEFAULT 1
        )
        """
    )


def _get_current_session(request: Request) -> dict | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        return decode_session_token(token)
    except Exception:
        return None


def _require_session(request: Request) -> dict:
    s = _get_current_session(request)
    if not s:
        raise HTTPException(status_code=401, detail="Not logged in")
    return s


def _set_session_cookie(response: Response, *, email: str, role: str) -> None:
    token = create_session_token(email=email, role=role)
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        secure=False,   # set True when on HTTPS
        samesite="lax",
        max_age=cookie_max_age(),
        path="/",
    )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERS)
    return base64.b64encode(salt + dk).decode("utf-8")


def verify_password(password: str, stored: str) -> bool:
    try:
        raw = base64.b64decode(stored.encode("utf-8"))
        salt = raw[:16]
        old = raw[16:]
        new = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERS)
        return hmac.compare_digest(old, new)
    except Exception:
        return False


def _get_user_row_by_email(db, email: str):
    _ensure_auth_users_table(db)
    return db.execute(
        "SELECT id, email, full_name, password_hash FROM auth_users WHERE email = ?",
        (email,),
    ).fetchone()


# ----- GSM / system status -----

@router.get("/status", response_model=GsmStatus)
def get_status():
    """
    Return real GSM connectivity based on SERIAL_PORT / BAUD in .env.
    If the port can't be opened (or pyserial is missing), we say disconnected.
    """
    port = os.getenv("SERIAL_PORT") or ""
    baud = int(os.getenv("BAUD", "9600"))

    connected = False

    if port and serial is not None:
        try:
            with serial.Serial(port, baudrate=baud, timeout=1):
                connected = True
        except Exception:
            connected = False

    return GsmStatus(
        connected=connected,
        signal=None,
        port=port or None,
        baud=baud,
        network=None,
    )


@router.post("/test-connection")
def test_connection():
    status = get_status()
    if status.connected:
        return {"ok": True, "message": "GSM module is connected.", "status": status}
    return {"ok": False, "message": "GSM module is NOT connected.", "status": status}


# ----- Email settings (kept — so nothing breaks) -----

@router.get("/email", response_model=EmailSettings)
def get_email_settings():
    default_email = _default_admin_email()

    with get_db() as db:
        _ensure_email_settings_table(db)

        row = db.execute(
            "SELECT admin_email, email_alerts FROM email_settings WHERE id = 1"
        ).fetchone()

        if not row:
            return EmailSettings(admin_email=default_email, email_alerts=True)

        return EmailSettings(
            admin_email=row["admin_email"],
            email_alerts=bool(row["email_alerts"]),
        )


@router.post("/email", response_model=EmailSettings)
def save_email_settings(payload: EmailSettings):
    with get_db() as db:
        _ensure_email_settings_table(db)
        db.execute(
            """
            INSERT INTO email_settings (id, admin_email, email_alerts)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              admin_email = excluded.admin_email,
              email_alerts = excluded.email_alerts
            """,
            (payload.admin_email, int(payload.email_alerts)),
        )
        db.commit()
    return payload


# ✅ ----- Account Settings (CURRENT LOGGED-IN USER) -----

@router.get("/account", response_model=AccountDetails)
def get_account(request: Request):
    s = _require_session(request)
    email = str(s.get("sub") or "").strip().lower()
    role = str(s.get("role") or "user")

    # If logged in as .env admin, show it (read-only here)
    if role == "admin" and ADMIN_EMAIL and email == ADMIN_EMAIL:
        return AccountDetails(email=email, full_name=None)

    with get_db() as db:
        row = _get_user_row_by_email(db, email)
        if not row:
            raise HTTPException(status_code=404, detail="User not found.")

        return AccountDetails(
            email=row["email"],
            full_name=row["full_name"],
        )


@router.post("/account", response_model=AccountDetails)
def save_account(payload: AccountDetails, request: Request, response: Response):
    s = _require_session(request)
    session_email = str(s.get("sub") or "").strip().lower()
    role = str(s.get("role") or "user")

    # Prevent editing the .env admin from the UI (otherwise login won't match .env)
    if role == "admin" and ADMIN_EMAIL and session_email == ADMIN_EMAIL:
        raise HTTPException(
            status_code=403,
            detail="This admin account is configured in .env and cannot be edited here.",
        )

    new_email = str(payload.email).strip().lower()
    new_name = (payload.full_name or "").strip() or None

    with get_db() as db:
        row = _get_user_row_by_email(db, session_email)
        if not row:
            raise HTTPException(status_code=404, detail="User not found.")

        user_id = int(row["id"])

        # prevent duplicate email
        exists = db.execute(
            "SELECT id FROM auth_users WHERE email = ? AND id != ?",
            (new_email, user_id),
        ).fetchone()
        if exists:
            raise HTTPException(status_code=400, detail="Email is already used by another account.")

        db.execute(
            "UPDATE auth_users SET email = ?, full_name = ? WHERE id = ?",
            (new_email, new_name, user_id),
        )
        db.commit()

    # ✅ refresh session cookie if email changed (so /me matches new email)
    if new_email != session_email:
        _set_session_cookie(response, email=new_email, role=role)

    return AccountDetails(email=new_email, full_name=new_name)


@router.post("/account/password")
def change_password(payload: ChangePasswordPayload, request: Request):
    if len(payload.new_password or "") < 6:
        raise HTTPException(status_code=400, detail="New password must be at least 6 characters.")

    s = _require_session(request)
    email = str(s.get("sub") or "").strip().lower()
    role = str(s.get("role") or "user")

    # Prevent changing .env admin password here (login uses .env)
    if role == "admin" and ADMIN_EMAIL and email == ADMIN_EMAIL:
        raise HTTPException(
            status_code=403,
            detail="This admin account is configured in .env and cannot be changed here.",
        )

    with get_db() as db:
        row = _get_user_row_by_email(db, email)
        if not row:
            raise HTTPException(status_code=404, detail="User not found.")

        user_id = int(row["id"])
        current_hash = (row["password_hash"] or "").strip()

        if not verify_password(payload.current_password, current_hash):
            raise HTTPException(status_code=400, detail="Current password is incorrect.")

        new_hash = hash_password(payload.new_password)

        db.execute(
            "UPDATE auth_users SET password_hash = ? WHERE id = ?",
            (new_hash, user_id),
        )
        db.commit()

    return {"ok": True, "message": "Password updated successfully."}
