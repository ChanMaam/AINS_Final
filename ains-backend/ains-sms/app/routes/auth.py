from fastapi import APIRouter, HTTPException, Request, Response, BackgroundTasks
from pydantic import BaseModel, EmailStr
from typing import Optional, List
import os
import smtplib
from email.message import EmailMessage
import secrets
import hashlib
import hmac
import base64

from app.database import get_db
from app.security import create_session_token, decode_session_token, cookie_max_age

router = APIRouter(prefix="/auth", tags=["auth"])

ADMIN_CODE = (os.getenv("ADMIN_CODE") or "012317").strip()

ADMIN_EMAIL = (os.getenv("ADMIN_EMAIL") or "").strip().lower()
ADMIN_PASSWORD = (os.getenv("ADMIN_PASSWORD") or "").strip()

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASS = os.getenv("SMTP_PASS")
FROM_EMAIL = os.getenv("FROM_EMAIL") or SMTP_USER

PBKDF2_ITERS = 200_000
COOKIE_NAME = "ains_session"

# 👇 NEW: optional shared cookie domain, e.g. ".ains-system.com"
SESSION_COOKIE_DOMAIN = os.getenv("SESSION_COOKIE_DOMAIN")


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


def send_email(to_email: str, subject: str, body: str) -> None:
    if not (SMTP_USER and SMTP_PASS):
        raise RuntimeError("SMTP_USER / SMTP_PASS not configured in .env")

    msg = EmailMessage()
    msg["From"] = FROM_EMAIL
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)

    # ✅ add a timeout so SMTP can't hang forever
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)


class SignupRequest(BaseModel):
    adminCode: str
    email: EmailStr
    password: str
    fullName: Optional[str] = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class LoginResponse(BaseModel):
    ok: bool
    role: str
    email: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class MeResponse(BaseModel):
    ok: bool
    email: str
    role: str


class UserRow(BaseModel):
    id: int
    email: str
    full_name: Optional[str] = None
    created_at: str


def set_session_cookie(response: Response, *, email: str, role: str) -> None:
    token = create_session_token(email=email, role=role)

    # 👇 Build cookie options; domain is optional but allows sharing between
    #    ains-system.com and api.ains-system.com when set to ".ains-system.com"
    cookie_kwargs = {
        "key": COOKIE_NAME,
        "value": token,
        "httponly": True,
        "secure": True,          # we're serving via HTTPS (Cloudflare)
        "samesite": "lax",
        "max_age": cookie_max_age(),
        "path": "/",
    }

    if SESSION_COOKIE_DOMAIN:
        cookie_kwargs["domain"] = SESSION_COOKIE_DOMAIN

    response.set_cookie(**cookie_kwargs)


def clear_session_cookie(response: Response) -> None:
    # Delete using same key/path/domain as we used when setting it
    delete_kwargs = {
        "key": COOKIE_NAME,
        "path": "/",
    }

    if SESSION_COOKIE_DOMAIN:
        delete_kwargs["domain"] = SESSION_COOKIE_DOMAIN

    response.delete_cookie(**delete_kwargs)


def get_current_session(request: Request) -> Optional[dict]:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        return decode_session_token(token)
    except Exception:
        return None


def get_admin_session(request: Request) -> dict:
    s = get_current_session(request)
    if not s or s.get("role") != "admin":
        raise HTTPException(status_code=401, detail="Admin session required")
    return s


@router.post("/signup")
def signup(payload: SignupRequest):
    if (payload.adminCode or "").strip() != ADMIN_CODE:
        raise HTTPException(status_code=403, detail="Invalid admin code")

    pw = payload.password or ""
    if len(pw) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters")

    email = payload.email.lower().strip()
    full_name = (payload.fullName or "").strip() or None
    pw_hash = hash_password(pw)

    with get_db() as db:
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

        exists = db.execute("SELECT 1 FROM auth_users WHERE email = ?", (email,)).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="Email already registered")

        db.execute(
            "INSERT INTO auth_users (email, password_hash, full_name) VALUES (?, ?, ?)",
            (email, pw_hash, full_name),
        )
        db.commit()

    return {"ok": True}


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, response: Response):
    email = payload.email.lower().strip()
    password = payload.password or ""

    # ✅ ADMIN (single account from .env)
    if ADMIN_EMAIL and ADMIN_PASSWORD and email == ADMIN_EMAIL:
        if password != ADMIN_PASSWORD:
            raise HTTPException(status_code=401, detail="Invalid email or password")
        set_session_cookie(response, email=email, role="admin")
        return {"ok": True, "role": "admin", "email": email}

    # ✅ normal users
    with get_db() as db:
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

        row = db.execute(
            "SELECT email, password_hash FROM auth_users WHERE email = ?",
            (email,),
        ).fetchone()

        if not row or not verify_password(password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid email or password")

    set_session_cookie(response, email=email, role="user")
    return {"ok": True, "role": "user", "email": email}


@router.get("/me", response_model=MeResponse)
def me(request: Request):
    s = get_current_session(request)
    if not s:
        raise HTTPException(status_code=401, detail="Not logged in")
    return {"ok": True, "email": str(s.get("sub") or ""), "role": str(s.get("role") or "user")}


@router.post("/logout")
def logout(response: Response):
    clear_session_cookie(response)
    return {"ok": True}


@router.post("/forgot-password")
def forgot_password(payload: ForgotPasswordRequest, background_tasks: BackgroundTasks):
    email = payload.email.lower().strip()

    # don’t reset admin via email
    if ADMIN_EMAIL and email == ADMIN_EMAIL:
        return {"ok": True}

    with get_db() as db:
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

        row = db.execute("SELECT id, email FROM auth_users WHERE email = ?", (email,)).fetchone()
        if not row:
            # same response even if not found (to avoid leaking which emails exist)
            return {"ok": True}

        # generate temporary password & update hash
        temp_password = secrets.token_urlsafe(8)
        new_hash = hash_password(temp_password)

        db.execute("UPDATE auth_users SET password_hash = ? WHERE id = ?", (new_hash, row["id"]))
        db.commit()

    body = (
        "You requested password help for the AINS dashboard.\n\n"
        f"Email: {email}\n"
        f"Temporary password: {temp_password}\n\n"
        "After logging in, please change your password (feature can be added next).\n"
        "Keep this information inside the PPA office only."
    )

    # ✅ Send the email in the background so the HTTP request returns quickly
    background_tasks.add_task(
        send_email,
        to_email=email,
        subject="AINS – Temporary Password",
        body=body,
    )

    # Frontend gets a fast response; email continues sending after
    return {"ok": True}


@router.get("/users", response_model=List[UserRow])
def list_users(request: Request):
    get_admin_session(request)

    with get_db() as db:
        rows = db.execute(
            "SELECT id, email, full_name, created_at FROM auth_users ORDER BY id DESC"
        ).fetchall()

    return [
        UserRow(
            id=int(r["id"]),
            email=str(r["email"]),
            full_name=r["full_name"],
            created_at=str(r["created_at"]),
        )
        for r in rows
    ]


@router.delete("/users/{user_id}")
def delete_user(user_id: int, request: Request):
    get_admin_session(request)

    with get_db() as db:
        cur = db.execute("DELETE FROM auth_users WHERE id = ?", (user_id,))
        db.commit()

    if (cur.rowcount or 0) == 0:
        raise HTTPException(status_code=404, detail="User not found")

    return {"ok": True, "deleted": True}
