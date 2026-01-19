from __future__ import annotations

import os
import time
import threading
import queue
import csv
import io
from dataclasses import dataclass
from typing import Optional, Callable

from dotenv import load_dotenv

try:
    import serial  # type: ignore
except Exception:
    serial = None

# Always load .env (works for python -c, uvicorn, systemd)
load_dotenv()


class SmsError(Exception):
    pass


def _env(name: str, default: str | None = None) -> str | None:
    v = os.getenv(name)
    if v is None or str(v).strip() == "":
        return default
    return str(v).strip()


def _debug(msg: str) -> None:
    if (_env("SMS_DEBUG", "0") or "0").lower() in ("1", "true", "yes", "y", "on"):
        print(f"[sms] {msg}")


def _cfg_int(name: str, default: int) -> int:
    try:
        return int((_env(name, str(default)) or str(default)).strip())
    except Exception:
        return default


def _cfg_float(name: str, default: float) -> float:
    try:
        return float((_env(name, str(default)) or str(default)).strip())
    except Exception:
        return default


# ✅ Thread lock prevents same-process overlap
_thread_lock = threading.Lock()

# ✅ File lock prevents cross-process overlap (fixes uvicorn --reload / multiple workers)
_lock_fp = None
_LOCK_PATH = _env("SMS_LOCK_PATH", "/tmp/ains_sms_modem.lock") or "/tmp/ains_sms_modem.lock"


def _acquire_file_lock(timeout: float, owner: str) -> None:
    global _lock_fp
    start = time.time()

    fp = open(_LOCK_PATH, "a+")
    _lock_fp = fp

    try:
        import fcntl  # type: ignore
    except Exception:
        # if fcntl not available, skip file lock (thread lock still helps)
        return

    while True:
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                fp.seek(0)
                fp.truncate()
                fp.write(f"owner={owner}\n")
                fp.write(f"pid={os.getpid()}\n")
                fp.write(f"ts={time.time()}\n")
                fp.flush()
            except Exception:
                pass
            return
        except BlockingIOError:
            if timeout > 0 and (time.time() - start) >= timeout:
                raise SmsError(
                    f"GSM modem busy ({owner} waiting). Try again in a few seconds. "
                    f"(waited {timeout}s)"
                )
            time.sleep(0.2)


def _release_file_lock() -> None:
    global _lock_fp
    fp = _lock_fp
    _lock_fp = None
    if not fp:
        return
    try:
        import fcntl  # type: ignore

        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
    except Exception:
        pass
    try:
        fp.close()
    except Exception:
        pass


def _acquire_serial_lock(owner: str = "app", timeout: float | None = None) -> None:
    """
    Cross-process + cross-thread lock.
    timeout defaults to SMS_LOCK_TIMEOUT (15s).
    """
    if timeout is None:
        timeout = _cfg_float("SMS_LOCK_TIMEOUT", 15.0)

    # 1) thread lock first (fast)
    if timeout <= 0:
        _thread_lock.acquire()
    else:
        ok = _thread_lock.acquire(timeout=timeout)
        if not ok:
            raise SmsError(
                f"GSM modem busy (thread lock). Try again in a few seconds. (waited {timeout}s)"
            )

    # 2) file lock next (process-safe)
    try:
        _acquire_file_lock(timeout=float(timeout), owner=owner)
    except Exception:
        # release thread lock if file lock fails
        try:
            _thread_lock.release()
        except Exception:
            pass
        raise


def _release_serial_lock() -> None:
    try:
        _release_file_lock()
    finally:
        try:
            _thread_lock.release()
        except Exception:
            pass


# ---- Serial open / AT helpers ----

def _open_serial():
    if serial is None:
        raise SmsError("pyserial not installed. Run: pip install pyserial")

    port = _env("SERIAL_PORT")
    if not port:
        raise SmsError("SERIAL_PORT is not set in .env")

    baud = _cfg_int("BAUD", 115200)

    # ✅ forgiving defaults (helps URC reads)
    timeout = _cfg_float("SERIAL_TIMEOUT", 0.3)
    write_timeout = _cfg_float("SERIAL_WRITE_TIMEOUT", 3.0)

    try:
        # exclusive=True works on Linux/pyserial newer versions; ignore if unsupported
        try:
            ser = serial.Serial(
                port=port,
                baudrate=baud,
                timeout=timeout,
                write_timeout=write_timeout,
                rtscts=False,
                dsrdtr=False,
                exclusive=True,  # ✅ helps prevent double-open on Linux
            )
        except TypeError:
            ser = serial.Serial(
                port=port,
                baudrate=baud,
                timeout=timeout,
                write_timeout=write_timeout,
                rtscts=False,
                dsrdtr=False,
            )

        time.sleep(0.25)
        try:
            ser.reset_input_buffer()
            ser.reset_output_buffer()
        except Exception:
            pass
        _debug(f"Opened {port} @ {baud}")
        return ser
    except Exception as e:
        raise SmsError(f"Failed to open serial {port} @ {baud}: {e}")


def _read_until(ser, patterns: list[str], timeout_s: float) -> str:
    end = time.time() + timeout_s
    buf = b""

    while time.time() < end:
        try:
            n = getattr(ser, "in_waiting", 0) or 0
        except Exception:
            n = 0

        try:
            chunk = ser.read(n) if n and n > 0 else ser.read(1)
        except Exception:
            chunk = b""

        if chunk:
            buf += chunk
            txt = buf.decode(errors="ignore")
            for p in patterns:
                if p in txt:
                    return txt

        time.sleep(0.02)

    return buf.decode(errors="ignore")


def _send_cmd(ser, cmd: str, wait_patterns: list[str], timeout_s: float) -> str:
    def _once() -> str:
        _debug(f"> {cmd}")
        ser.write((cmd + "\r").encode())
        ser.flush()
        out = _read_until(ser, wait_patterns, timeout_s)
        _debug(f"< {out!r}")
        return out

    out = _once()
    if out.strip() == "":
        time.sleep(0.2)
        out = _once()
    return out


# ---- Delivery Report helpers (PDU parsing kept) ----

def _hex_clean(s: str) -> str:
    return "".join(ch for ch in (s or "") if ch.strip()).replace("\n", "").replace("\r", "").replace(" ", "").upper()


def _extract_sr_mr_and_status(pdu_hex: str) -> tuple[int, int] | None:
    """
    Extract (TP-MR, TP-ST) from an SMS-STATUS-REPORT PDU.
    Returns None if it's not a status report or can't parse.
    """
    h = _hex_clean(pdu_hex)
    if len(h) < 4:
        return None

    try:
        smsc_len = int(h[0:2], 16)  # in octets
        pos = 2 + smsc_len * 2
        if pos + 4 > len(h):
            return None

        first_octet = int(h[pos:pos + 2], 16)
        mti = first_octet & 0x03
        if mti != 0x02:  # 2 = status report
            return None
        pos += 2

        mr = int(h[pos:pos + 2], 16)
        pos += 2

        # TP-RA
        if pos + 4 > len(h):
            return None
        ra_len_digits = int(h[pos:pos + 2], 16)
        pos += 2
        pos += 2  # TOA
        ra_octets = (ra_len_digits + 1) // 2
        pos += ra_octets * 2

        # TP-SCTS (7 octets) + TP-DT (7 octets)
        pos += 14
        pos += 14

        if pos + 2 > len(h):
            return None
        tp_st = int(h[pos:pos + 2], 16)

        return mr, tp_st
    except Exception:
        return None


def _parse_cmgl_pdu_output(out: str) -> list[dict]:
    txt = (out or "").replace("\r", "")
    lines = [l for l in txt.split("\n") if l.strip() != ""]
    items: list[dict] = []

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("+CMGL:"):
            try:
                header = line.split(":", 1)[1].strip()
                parts = [p.strip() for p in header.split(",")]
                idx = int(parts[0])
                stat = parts[1] if len(parts) > 1 else ""
                pdu = ""
                if i + 1 < len(lines):
                    pdu = lines[i + 1].strip()
                if pdu:
                    items.append({"index": idx, "stat": stat, "pdu": pdu})
                i += 2
                continue
            except Exception:
                pass
        i += 1

    return items


# ---- +CDS (push delivery report) parsing ----

def _parse_cds_line(line: str) -> dict | None:
    """
    Parses:
      +CDS: 32,103,"+639....",145,"26/..","26/..",0

    Returns:
      {"mr":103, "to":"+639..", "tp_st":0, "delivered":True, "raw":line}
    """
    s = (line or "").strip()
    if not s.startswith("+CDS:"):
        return None

    try:
        payload = s.split(":", 1)[1].strip()
        reader = csv.reader(io.StringIO(payload), delimiter=",", quotechar='"', skipinitialspace=True)
        parts = next(reader, [])

        if len(parts) < 2:
            return None

        mr = int(parts[1])
        to = parts[2] if len(parts) > 2 else None

        tp_st = None
        try:
            tp_st = int(parts[-1])
        except Exception:
            tp_st = None

        if tp_st is None:
            return None

        delivered = (tp_st == 0)
        return {"mr": mr, "to": to, "tp_st": tp_st, "delivered": delivered, "raw": s}
    except Exception:
        return None


def _init_modem_push_delivery(ser) -> None:
    """
    This matches what worked in your minicom test:
      AT+CNMI=2,1,0,1,0  => ds=1 pushes +CDS: ...
    """
    _send_cmd(ser, "ATE0", ["OK", "ERROR"], 2.5)
    _send_cmd(ser, "AT", ["OK", "ERROR"], 2.5)
    _send_cmd(ser, "AT+CMEE=2", ["OK", "ERROR"], 2.5)

    _send_cmd(ser, "AT+CMGF=1", ["OK", "ERROR"], 2.5)
    _send_cmd(ser, 'AT+CSCS="GSM"', ["OK", "ERROR"], 2.5)

    # Request Delivery Reports for outgoing SMS (safe if supported)
    try:
        _send_cmd(ser, "AT+CSMP=49,167,0,0", ["OK", "ERROR"], 2.5)
    except Exception:
        pass

    # ✅ PUSH delivery reports as +CDS
    _send_cmd(ser, "AT+CNMI=2,1,0,1,0", ["OK", "ERROR"], 2.5)


def _send_sms_on_open_serial(ser, to_number: str, text: str) -> int | None:
    """
    Send one SMS on an already-open serial.
    Returns TP-MR (+CMGS reference) if available.
    """
    to = (to_number or "").strip()
    msg = (text or "").strip()
    if not to:
        raise SmsError("Recipient number is empty")
    if not msg:
        raise SmsError("Message text is empty")

    send_timeout = _cfg_float("SMS_SEND_TIMEOUT", 25.0)

    r = _send_cmd(ser, "AT", ["OK", "ERROR"], 2.5)
    if "OK" not in r:
        raise SmsError(f"Modem not responding to AT. Got: {r!r}")

    _send_cmd(ser, "AT+CMEE=2", ["OK", "ERROR"], 2.5)

    r = _send_cmd(ser, "AT+CMGF=1", ["OK", "ERROR"], 2.5)
    if "OK" not in r:
        raise SmsError(f"Failed AT+CMGF=1. Got: {r!r}")

    _send_cmd(ser, 'AT+CSCS="GSM"', ["OK", "ERROR"], 2.5)

    # ✅ request SMS Status Report (Delivery Report)
    try:
        _send_cmd(ser, "AT+CSMP=49,167,0,0", ["OK", "ERROR"], 2.5)
    except Exception:
        pass

    r = _send_cmd(ser, f'AT+CMGS="{to}"', [">", "ERROR", "+CMS ERROR"], 10.0)
    if ">" not in r:
        raise SmsError(f"No '>' prompt from modem. Got: {r!r}")

    _debug("> [message body] + CTRL+Z")
    ser.write(msg.encode(errors="ignore"))
    ser.write(b"\x1A")
    ser.flush()

    final = _read_until(ser, ["OK", "ERROR", "+CMS ERROR", "+CMGS:"], send_timeout)
    _debug(f"< final: {final!r}")

    if "+CMS ERROR" in final or "ERROR" in final:
        raise SmsError(f"SMS send failed. Got: {final!r}")
    if "OK" not in final:
        raise SmsError(f"SMS send may not have completed. Got: {final!r}")

    mr: int | None = None
    try:
        if "+CMGS:" in final:
            after = final.split("+CMGS:", 1)[1]
            num = ""
            for ch in after:
                if ch.isdigit():
                    num += ch
                elif num:
                    break
            if num:
                mr = int(num)
    except Exception:
        mr = None

    return mr


def _send_sms_blocking(to_number: str, text: str) -> int | None:
    ser = _open_serial()
    try:
        _init_modem_push_delivery(ser)
        return _send_sms_on_open_serial(ser, to_number, text)
    finally:
        try:
            ser.close()
        except Exception:
            pass


# ---- Bulk-friendly modem session (kept) ----

class SmsModem:
    """
    Context-managed GSM modem session.
    - holds the serial port open
    - initializes to TEXT mode
    - forces CNMI to store SMS to SIM + notifications
    - provides list_unread(), delete(), send()
    - provides poll_delivery_reports() for delivered status (SIM storage)
    """

    def __init__(self, owner: str = "app", lock_timeout: float | None = None):
        self.ser = None
        self._locked = False
        self.owner = owner
        self.lock_timeout = lock_timeout

    def __enter__(self) -> "SmsModem":
        _acquire_serial_lock(owner=self.owner, timeout=self.lock_timeout)
        self._locked = True
        self.ser = _open_serial()
        self._init_modem()
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.ser:
                try:
                    self.ser.close()
                except Exception:
                    pass
        finally:
            self.ser = None
            if self._locked:
                self._locked = False
                _release_serial_lock()

    def _cmd(self, cmd: str, wait: list[str] | None = None, timeout: float = 2.5) -> str:
        if not self.ser:
            raise SmsError("Modem not open")
        if wait is None:
            wait = ["OK", "ERROR", "+CMS ERROR"]
        return _send_cmd(self.ser, cmd, wait, timeout)

    def _init_modem(self) -> None:
        self._cmd("ATE0", ["OK", "ERROR"], 2.5)
        self._cmd("AT", ["OK", "ERROR"], 2.5)
        self._cmd("AT+CMEE=2", ["OK", "ERROR"], 2.5)

        self._cmd("AT+CMGF=1", ["OK", "ERROR"], 2.5)
        self._cmd('AT+CSCS="GSM"', ["OK", "ERROR"], 2.5)

        # Request Delivery Reports for outgoing SMS (safe if supported)
        try:
            self._cmd("AT+CSMP=49,167,0,0", ["OK", "ERROR"], 2.5)
        except Exception:
            pass

        # store messages in SIM memory
        self._cmd('AT+CPMS="SM","SM","SM"', ["OK", "ERROR", "+CPMS:"], 4.0)

        # CNMI: store incoming SMS to SIM + notify (+CMTI)
        # ds=0 means status report stored (polled later)
        self._cmd("AT+CNMI=2,1,0,0,0", ["OK", "ERROR"], 2.5)

    def send(self, to_number: str, text: str) -> int | None:
        if not self.ser:
            raise SmsError("Modem not open")
        return _send_sms_on_open_serial(self.ser, to_number, text)

    def delete(self, index: int) -> None:
        self._cmd(f"AT+CMGD={int(index)}", ["OK", "ERROR", "+CMS ERROR"], 5.0)

    def list_unread(self) -> list[dict]:
        if not self.ser:
            raise SmsError("Modem not open")

        out = self._cmd('AT+CMGL="REC UNREAD"', ["OK", "ERROR", "+CMS ERROR", "+CMGL:"], 10.0)

        if out.strip() == "":
            return []

        if "OK" not in out and "+CMGL:" not in out:
            return []

        lines = out.replace("\r", "").split("\n")

        msgs: list[dict] = []
        current = None
        body_lines: list[str] = []

        def flush():
            nonlocal current, body_lines
            if current is not None:
                txt = "\n".join([l for l in body_lines if l is not None]).strip()
                current["text"] = txt
                msgs.append(current)
            current = None
            body_lines = []

        for line in lines:
            line = line.rstrip("\n")
            if line.startswith("+CMGL:"):
                flush()
                try:
                    header = line.split(":", 1)[1].strip()
                    idx_part, rest = header.split(",", 1)
                    idx = int(idx_part.strip())

                    parts = []
                    buf = ""
                    in_q = False
                    for ch in rest:
                        if ch == '"':
                            in_q = not in_q
                            buf += ch
                        elif ch == "," and not in_q:
                            parts.append(buf.strip())
                            buf = ""
                        else:
                            buf += ch
                    if buf:
                        parts.append(buf.strip())

                    sender = ""
                    if len(parts) >= 2:
                        sender = parts[1].strip().strip('"')

                    current = {"index": idx, "sender": sender, "text": ""}

                except Exception:
                    current = None
                    body_lines = []
            else:
                if current is not None and line not in ("OK", ""):
                    body_lines.append(line)

        flush()
        return msgs

    def poll_delivery_reports(self, delete_after: bool = True) -> list[dict]:
        """
        Poll SIM storage for SMS-STATUS-REPORT messages (delivery reports).
        (This is the older storage-based method, kept.)
        """
        if not self.ser:
            raise SmsError("Modem not open")

        self._cmd("AT+CMGF=0", ["OK", "ERROR"], 2.5)
        out = self._cmd("AT+CMGL=4", ["OK", "ERROR", "+CMS ERROR", "+CMGL:"], 12.0)

        items = _parse_cmgl_pdu_output(out)
        found: list[dict] = []

        for it in items:
            pdu = it.get("pdu") or ""
            idx = int(it.get("index") or 0)
            parsed = _extract_sr_mr_and_status(pdu)
            if not parsed:
                continue
            mr, tp_st = parsed
            delivered = (tp_st == 0x00)

            found.append({"mr": mr, "tp_st": tp_st, "delivered": delivered, "index": idx})

            if delete_after and idx > 0:
                try:
                    self.delete(idx)
                except Exception:
                    pass

        self._cmd("AT+CMGF=1", ["OK", "ERROR"], 2.5)
        return found


# ---- Persistent Worker for +CDS (needed for live "sent -> delivered") ----

DeliveryCallback = Callable[[dict], None]
_delivery_callback: Optional[DeliveryCallback] = None

def set_delivery_callback(cb: Optional[DeliveryCallback]) -> None:
    global _delivery_callback
    _delivery_callback = cb


@dataclass
class _SmsJob:
    job_id: str
    to_number: str
    text: str
    done: threading.Event
    mr: int | None = None
    error: str | None = None


_jobs: "queue.Queue[_SmsJob]" = queue.Queue()
_worker_thread: Optional[threading.Thread] = None
_worker_started = False
_worker_lock = threading.Lock()


def start_modem_worker() -> None:
    global _worker_started, _worker_thread
    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True
        t = threading.Thread(target=_worker_loop, name="sms-modem-worker", daemon=True)
        _worker_thread = t
        t.start()
        _debug("Modem worker started")


def send_sms_wait(to_number: str, text: str, timeout_s: float = 25.0) -> int | None:
    """
    Sends through the persistent worker, so +CDS delivery reports can be captured.
    Returns MR if available.
    """
    start_modem_worker()
    job_id = f"{int(time.time()*1000)}-{os.getpid()}-{threading.get_ident()}"
    ev = threading.Event()
    job = _SmsJob(job_id=job_id, to_number=to_number, text=text, done=ev)
    _jobs.put(job)

    ok = ev.wait(timeout=timeout_s)
    if not ok:
        raise SmsError(f"SMS send timeout after {timeout_s}s (worker)")
    if job.error:
        raise SmsError(job.error)
    return job.mr


def _worker_loop() -> None:
    ser = None
    locked = False

    while True:
        try:
            if ser is None:
                _acquire_serial_lock(owner="modem_worker", timeout=_cfg_float("SMS_LOCK_TIMEOUT", 15.0))
                locked = True
                ser = _open_serial()
                _init_modem_push_delivery(ser)
                _debug("Worker modem initialized for +CDS push delivery")

            # ✅ always read URCs
            try:
                raw = ser.readline() if ser else b""
                line = raw.decode(errors="ignore").strip()
            except Exception:
                line = ""

            if line:
                _debug(f"URC: {line}")
                cds = _parse_cds_line(line)
                if cds and _delivery_callback:
                    try:
                        _delivery_callback(cds)
                    except Exception as e:
                        _debug(f"delivery_callback error: {e}")

            # pick a job but keep URC reads alive
            try:
                job = _jobs.get(timeout=0.15)
            except queue.Empty:
                continue

            try:
                mr = _send_sms_on_open_serial(ser, job.to_number, job.text)
                job.mr = mr
                job.error = None
            except Exception as e:
                job.error = str(e)
            finally:
                job.done.set()
                try:
                    _jobs.task_done()
                except Exception:
                    pass

        except Exception as e:
            _debug(f"Worker reset: {e}")

            try:
                if ser:
                    ser.close()
            except Exception:
                pass
            ser = None

            if locked:
                locked = False
                try:
                    _release_serial_lock()
                except Exception:
                    pass

            time.sleep(1.0)


# ---- Optional bulk-safe queue worker (kept) ----

@dataclass
class _LegacySmsJob:
    job_id: str
    to_number: str
    text: str
    attempts: int = 0


_legacy_jobs: "queue.Queue[_LegacySmsJob]" = queue.Queue()
_legacy_worker_thread: Optional[threading.Thread] = None
_legacy_worker_started = False
_legacy_worker_lock = threading.Lock()


def start_sms_worker() -> None:
    global _legacy_worker_started, _legacy_worker_thread
    with _legacy_worker_lock:
        if _legacy_worker_started:
            return
        _legacy_worker_started = True
        t = threading.Thread(target=_legacy_worker_loop, name="sms-worker", daemon=True)
        _legacy_worker_thread = t
        t.start()
        _debug("Legacy SMS worker started")


def enqueue_sms(to_number: str, text: str) -> str:
    start_sms_worker()
    job_id = f"{int(time.time()*1000)}-{os.getpid()}-{threading.get_ident()}"
    _legacy_jobs.put(_LegacySmsJob(job_id=job_id, to_number=to_number, text=text))
    return job_id


def _legacy_worker_loop() -> None:
    retries = _cfg_int("SMS_RETRIES", 1)
    retry_delay = _cfg_float("SMS_RETRY_DELAY", 2.0)
    min_gap = _cfg_float("SMS_MIN_GAP", 1.5)

    last_send = 0.0

    while True:
        job = _legacy_jobs.get()
        try:
            gap = time.time() - last_send
            if gap < min_gap:
                time.sleep(max(0.0, min_gap - gap))

            _legacy_attempt_send_with_retries(job, retries=retries, retry_delay=retry_delay)
            last_send = time.time()

        except Exception as e:
            _debug(f"Legacy job {job.job_id} failed: {e}")
        finally:
            _legacy_jobs.task_done()


def _legacy_attempt_send_with_retries(job: _LegacySmsJob, *, retries: int, retry_delay: float) -> None:
    max_attempts = 1 + max(0, retries)
    for attempt in range(1, max_attempts + 1):
        job.attempts = attempt
        try:
            _debug(f"Legacy job {job.job_id} attempt {attempt}/{max_attempts} -> {job.to_number}")
            send_sms(job.to_number, job.text)
            _debug(f"Legacy job {job.job_id} OK")
            return
        except Exception as e:
            _debug(f"Legacy job {job.job_id} attempt {attempt} error: {e}")
            if attempt >= max_attempts:
                raise
            time.sleep(retry_delay)


# ---- Public API ----

def send_sms(to_number: str, text: str) -> None:
    """
    Blocking send, with lock so UI send won't overlap.
    NOTE: This is compatible, but does NOT guarantee live +CDS capture.
    Prefer send_sms_wait() for 'sent -> delivered' updates.
    """
    _acquire_serial_lock(owner="send_sms")
    try:
        _send_sms_blocking(to_number, text)
    finally:
        _release_serial_lock()
