# app/security.py
import os
import time
import jwt
from jwt import PyJWTError

SESSION_SECRET = (os.getenv("SESSION_SECRET") or "").strip()
if not SESSION_SECRET:
    # fallback so dev doesn't crash, but you SHOULD set SESSION_SECRET in .env
    SESSION_SECRET = (os.getenv("API_KEY") or "dev-secret").strip()

SESSION_DAYS = int(os.getenv("SESSION_DAYS", "7"))
JWT_ALG = "HS256"

def _ttl_seconds() -> int:
    return max(1, SESSION_DAYS) * 24 * 60 * 60

def create_session_token(email: str, role: str) -> str:
    now = int(time.time())
    payload = {
        "sub": email,
        "role": role,
        "iat": now,
        "exp": now + _ttl_seconds(),
    }
    return jwt.encode(payload, SESSION_SECRET, algorithm=JWT_ALG)

def decode_session_token(token: str) -> dict:
    return jwt.decode(token, SESSION_SECRET, algorithms=[JWT_ALG])

def is_valid_session(token: str) -> bool:
    try:
        decode_session_token(token)
        return True
    except PyJWTError:
        return False

def cookie_max_age() -> int:
    return _ttl_seconds()
