from __future__ import annotations

import os
import time
import threading

from app.services.sms import SmsModem, SmsError
from app.services.auto_reply import (
    ensure_auto_reply_tables,
    find_client_by_phone,
    match_rule,
    render_template,
)
from app.database import get_db


_worker_started = False
_lock = threading.Lock()

# ✅ prevent multiple processes from running the worker (reload / multiple uvicorn)
_worker_lock_fp = None
_WORKER_LOCK_PATH = os.getenv("AUTO_REPLY_LOCK_PATH", "/tmp/ains_auto_reply_worker.lock")


def _try_single_instance_lock() -> bool:
    global _worker_lock_fp
    try:
        import fcntl  # type: ignore

        fp = open(_WORKER_LOCK_PATH, "a+")
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fp.seek(0)
        fp.truncate()
        fp.write(f"pid={os.getpid()}\n")
        fp.write(f"ts={time.time()}\n")
        fp.flush()
        _worker_lock_fp = fp
        return True
    except BlockingIOError:
        return False
    except Exception:
        # if fcntl not available, just run
        return True


def _env_true(name: str, default: str = "0") -> bool:
    v = (os.getenv(name) or default).strip().lower()
    return v in ("1", "true", "yes", "y", "on")


def _cfg_int(name: str, default: int) -> int:
    try:
        return int((os.getenv(name) or str(default)).strip())
    except Exception:
        return default


def _cfg_list(name: str) -> list[str]:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return []
    return [x.strip() for x in raw.split(",") if x.strip()]


def _is_ignored_sender(sender: str, ignored: list[str]) -> bool:
    s = (sender or "").strip()
    if not s:
        return True
    su = s.upper()
    for ig in ignored:
        if su == ig.upper():
            return True
    return False


def _log_incoming(
    sender_phone: str,
    client_code: str | None,
    message: str,
    rule_id: str | None,
    reply_text: str | None,
    status: str,
    error: str | None,
):
    """
    Match schema.sql columns:

    incoming_messages(
      from_number, client_code, body, received_at,
      matched_rule_id, reply_sent, reply_text, error
    )
    """
    with get_db() as db:
        db.execute(
            """
            INSERT INTO incoming_messages
              (from_number, client_code, body, received_at, matched_rule_id, reply_sent, reply_text, error)
            VALUES (?, ?, ?, (strftime('%Y-%m-%dT%H:%M:%SZ','now')), ?, ?, ?, ?)
            """,
            (
                sender_phone,
                client_code,
                message,
                rule_id,
                1 if status == "replied" and (error is None) else 0,
                reply_text,
                error,
            ),
        )
        db.commit()


def _auto_reply_loop():
    ensure_auto_reply_tables()

    poll = _cfg_int("AUTO_REPLY_POLL_SECONDS", 5)
    delete_after = _env_true("AUTO_REPLY_DELETE_AFTER_READ", "1")
    ignored = _cfg_list("AUTO_REPLY_IGNORE_SENDERS")

    print(f"[auto-reply] enabled (poll={poll}s, delete_after={delete_after})")
    print("[auto-reply] worker loop started")

    while True:
        try:
            # ✅ SHORT lock timeout so auto-reply never blocks the app
            with SmsModem(owner="auto-reply", lock_timeout=2.0) as modem:
                msgs = modem.list_unread()

            for m in msgs:
                idx = int(m["index"])
                sender = str(m["sender"] or "").strip()
                text = str(m.get("text") or "").strip()

                if not text:
                    if delete_after:
                        try:
                            with SmsModem(owner="auto-reply", lock_timeout=2.0) as modem:
                                modem.delete(idx)
                        except Exception:
                            pass
                    continue

                if _is_ignored_sender(sender, ignored):
                    _log_incoming(sender, None, text, None, None, "ignored", None)
                    if delete_after:
                        try:
                            with SmsModem(owner="auto-reply", lock_timeout=2.0) as modem:
                                modem.delete(idx)
                        except Exception:
                            pass
                    continue

                client_code, client_name = find_client_by_phone(sender)
                rule_id, template = match_rule(client_code=client_code, incoming_text=text)

                if not rule_id or not template:
                    _log_incoming(sender, client_code, text, None, None, "no_match", None)
                    if delete_after:
                        try:
                            with SmsModem(owner="auto-reply", lock_timeout=2.0) as modem:
                                modem.delete(idx)
                        except Exception:
                            pass
                    continue

                reply_text = render_template(
                    template,
                    client_name=client_name,
                    client_code=client_code,
                    incoming=text,
                )

                if not reply_text:
                    _log_incoming(sender, client_code, text, rule_id, "", "empty_reply", None)
                    if delete_after:
                        try:
                            with SmsModem(owner="auto-reply", lock_timeout=2.0) as modem:
                                modem.delete(idx)
                        except Exception:
                            pass
                    continue

                # ✅ Send + delete using short locks; if busy, skip and next poll will catch it
                try:
                    with SmsModem(owner="auto-reply", lock_timeout=5.0) as modem:
                        modem.send(sender, reply_text)
                        if delete_after:
                            try:
                                modem.delete(idx)
                            except Exception:
                                pass
                    _log_incoming(sender, client_code, text, rule_id, reply_text, "replied", None)
                except SmsError as e:
                    # busy or transient modem issue → don't kill the loop
                    _log_incoming(sender, client_code, text, rule_id, reply_text, "error", str(e)[:500])
                except Exception as e:
                    _log_incoming(sender, client_code, text, rule_id, reply_text, "error", str(e)[:500])

        except SmsError as e:
            # ✅ if busy, just continue after sleep
            s = str(e)
            if "busy" in s.lower():
                # don't spam logs
                pass
            else:
                print("[auto-reply] modem error:", s)
        except Exception as e:
            print("[auto-reply] loop error:", str(e))

        time.sleep(max(1, poll))


def start_auto_reply_worker():
    """
    Call once during FastAPI startup.
    Enable via AUTO_REPLY_ENABLED=1 in .env
    """
    global _worker_started
    if not _env_true("AUTO_REPLY_ENABLED", "0"):
        print("[auto-reply] disabled (set AUTO_REPLY_ENABLED=1)")
        return

    # ✅ prevent multiple workers across processes
    if not _try_single_instance_lock():
        print("[auto-reply] worker already running (lock active)")
        return

    with _lock:
        if _worker_started:
            return
        _worker_started = True

        t = threading.Thread(target=_auto_reply_loop, name="auto-reply-worker", daemon=True)
        t.start()
