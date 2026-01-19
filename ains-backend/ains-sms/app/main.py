from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import os

from dotenv import load_dotenv

# ✅ Load .env BEFORE importing anything that reads environment variables
load_dotenv()

from app.security import decode_session_token, cookie_max_age
from app.routes import auth, contacts, dashboard, messaging, reports, rules, settings
from app.services.auto_reply_worker import start_auto_reply_worker

API_KEY = (os.getenv("API_KEY") or "").strip()
COOKIE_NAME = "ains_session"

PUBLIC_PREFIXES = (
    "/",
    "/docs",
    "/openapi.json",
    "/auth/login",
    "/auth/signup",
    "/auth/forgot-password",
)

app = FastAPI(title="AINS Backend", version="1.0.0")

allowed = [o.strip() for o in (os.getenv("ALLOWED_ORIGINS") or "").split(",") if o.strip()]
if not allowed:
    allowed = ["http://localhost:3000"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def verify_key_and_session(request: Request, call_next):
    if request.method == "OPTIONS":
        return await call_next(request)

    if API_KEY:
        key = request.headers.get("X-API-Key") or ""
        if key.strip() != API_KEY:
            return JSONResponse(status_code=401, content={"detail": "Invalid API key"})

    path = request.url.path or "/"

    if path == "/" or path.startswith(PUBLIC_PREFIXES):
        return await call_next(request)

    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return JSONResponse(status_code=401, content={"detail": "Not logged in"})

    try:
        decode_session_token(token)
    except Exception:
        return JSONResponse(status_code=401, content={"detail": "Invalid session"})

    return await call_next(request)


@app.get("/")
def root():
    return {"ok": True, "service": "ains-backend"}


app.include_router(auth.router)
app.include_router(contacts.router)
app.include_router(dashboard.router)
app.include_router(messaging.router)
app.include_router(reports.router)
app.include_router(rules.router)
app.include_router(settings.router)


@app.on_event("startup")
async def _startup():
    try:
        messaging.start_scheduler()
    except Exception as e:
        print("Scheduler startup error:", e)

    try:
        start_auto_reply_worker()
    except Exception as e:
        print("Auto-reply startup error:", e)
