# -*- coding: utf-8 -*-
"""E-Tebligat Takip v0.7.0 - in-app CAPTCHA entry, automatic credential fill and read-only scanning."""

import base64
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import unicodedata
import uuid
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import streamlit as st

import ek_sayfalar

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
DB_PATH = DATA_DIR / "etebligat.db"
WORKERS_DIR = DATA_DIR / "workers"
DATA_DIR.mkdir(exist_ok=True)
WORKERS_DIR.mkdir(exist_ok=True)
WORKER_SCRIPT = APP_DIR / "portal_worker.py"
LOGIN_URL = "https://dijital.gib.gov.tr/portal/login"

st.set_page_config(
    page_title="E-Tebligat Takip",
    page_icon="📨",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .block-container {padding-top: 1.5rem; padding-bottom: 2.5rem; max-width: 1500px;}
    [data-testid="stMetric"] {
        background: var(--secondary-background-color);
        border: 1px solid rgba(128,128,128,.18);
        padding: 14px 16px;
        border-radius: 12px;
    }
    [data-testid="stSidebar"] {border-right: 1px solid rgba(128,128,128,.16);}
    .eyebrow {font-size: .76rem; letter-spacing: .08em; color: #8490a2; font-weight: 700;}
    .muted {color: #8490a2; font-size: .88rem;}
    div[data-testid="stDataFrame"] {border-radius: 10px; overflow: hidden;}
    </style>
    """,
    unsafe_allow_html=True,
)

# -----------------------------------------------------------------------------
# Database
# -----------------------------------------------------------------------------

def get_connection():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS taxpayers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                normalized_name TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scan_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                taxpayer_id INTEGER NOT NULL,
                institution_filter TEXT NOT NULL,
                start_date TEXT,
                end_date TEXT,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                status TEXT NOT NULL,
                portal_total INTEGER,
                pages_read INTEGER NOT NULL DEFAULT 0,
                rows_read INTEGER NOT NULL DEFAULT 0,
                matched_count INTEGER NOT NULL DEFAULT 0,
                new_count INTEGER NOT NULL DEFAULT 0,
                error_message TEXT,
                FOREIGN KEY(taxpayer_id) REFERENCES taxpayers(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tebligat_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                taxpayer_id INTEGER NOT NULL,
                fingerprint TEXT NOT NULL UNIQUE,
                institution TEXT NOT NULL,
                unit TEXT,
                document_type TEXT NOT NULL,
                document_no TEXT,
                sent_at TEXT NOT NULL,
                delivery_at TEXT,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                last_scan_id INTEGER,
                acknowledged INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(taxpayer_id) REFERENCES taxpayers(id) ON DELETE CASCADE,
                FOREIGN KEY(last_scan_id) REFERENCES scan_runs(id) ON DELETE SET NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_records_taxpayer_sent ON tebligat_records(taxpayer_id, sent_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_records_ack ON tebligat_records(acknowledged, first_seen_at DESC)"
        )
        conn.commit()


def normalize_text(value: str) -> str:
    value = str(value or "").strip().casefold()
    value = value.replace("ı", "i")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return " ".join(value.split())


def normalize_header(value) -> str:
    text = str(value).replace("\ufeff", "").strip().upper().replace("İ", "I").replace("ı", "I")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(text.split())


def list_taxpayers(search_text: str = "") -> list[dict]:
    with get_connection() as conn:
        if search_text.strip():
            rows = conn.execute(
                "SELECT * FROM taxpayers WHERE name LIKE ? ORDER BY name COLLATE NOCASE",
                (f"%{search_text.strip()}%",),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM taxpayers ORDER BY name COLLATE NOCASE"
            ).fetchall()
    return [dict(row) for row in rows]


def add_taxpayer(name: str) -> tuple[bool, str, int | None]:
    clean_name = str(name or "").strip()
    if not clean_name:
        return False, "Mükellef ünvanı boş olamaz.", None
    normalized = normalize_text(clean_name)
    now = datetime.now().isoformat(timespec="seconds")
    try:
        with get_connection() as conn:
            cur = conn.execute(
                "INSERT INTO taxpayers (name, normalized_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (clean_name, normalized, now, now),
            )
            conn.commit()
            return True, "Mükellef eklendi.", int(cur.lastrowid)
    except sqlite3.IntegrityError:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id FROM taxpayers WHERE normalized_name = ?", (normalized,)
            ).fetchone()
        return False, "Bu ünvan zaten kayıtlı.", int(row["id"]) if row else None


def update_taxpayer(taxpayer_id: int, name: str) -> tuple[bool, str]:
    clean_name = str(name or "").strip()
    if not clean_name:
        return False, "Mükellef ünvanı boş olamaz."
    normalized = normalize_text(clean_name)
    now = datetime.now().isoformat(timespec="seconds")
    try:
        with get_connection() as conn:
            conn.execute(
                "UPDATE taxpayers SET name = ?, normalized_name = ?, updated_at = ? WHERE id = ?",
                (clean_name, normalized, now, taxpayer_id),
            )
            conn.commit()
        return True, "Mükellef bilgisi güncellendi."
    except sqlite3.IntegrityError:
        return False, "Bu ünvan başka bir mükellefte zaten kayıtlı."


def delete_taxpayer(taxpayer_id: int) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM taxpayers WHERE id = ?", (taxpayer_id,))
        conn.commit()


init_db()

# Credentials from Excel remain in Streamlit session memory only.
# When the user explicitly clicks autofill, they are sent to the worker through
# the worker process stdin pipe (not through JSON files or SQLite).
if "session_credentials" not in st.session_state:
    st.session_state.session_credentials = {}
if "worker_dir" not in st.session_state:
    st.session_state.worker_dir = None
if "worker_process" not in st.session_state:
    st.session_state.worker_process = None
if "worker_taxpayer_id" not in st.session_state:
    st.session_state.worker_taxpayer_id = None
if "last_scan_result_id" not in st.session_state:
    st.session_state.last_scan_result_id = None

# -----------------------------------------------------------------------------
# Excel import
# -----------------------------------------------------------------------------

COLUMN_ALIASES = {
    "name": ["MUKELLEF UNVAN", "MUKELLEF UNVANI", "UNVAN", "MUKELLEF ADI"],
    "username": ["GIB KULLANICI KODU", "KULLANICI KODU", "GIB KODU"],
    "password": ["GIB SIFRE", "SIFRE", "PAROLA"],
}


def find_column(columns, aliases):
    normalized = {normalize_header(col): col for col in columns}
    for alias in aliases:
        if alias in normalized:
            return normalized[alias]
    return None


def _read_excel_any(uploaded_file):
    """Try every common engine/format; reposition the stream between attempts."""
    engines = (
        ("xlsx", "openpyxl"),
        ("xls", None),
        ("ods", None),
        ("xlsm", "openpyxl"),
    )
    last_error = None
    for fmt, engine in engines:
        try:
            try:
                uploaded_file.seek(0)
            except Exception:
                pass
            kwargs = {"dtype": str}
            if engine:
                kwargs["engine"] = engine
            return pd.read_excel(uploaded_file, **kwargs)
        except ImportError as exc:
            # Missing optional dependency (e.g. xlrd/odf) - not a file problem.
            last_error = f"{fmt}: eksik bağımlılık ({exc})"
        except Exception as exc:
            name = type(exc).__name__
            message = str(exc)[:200]
            if "File is not a zip file" in message or "not a zip" in message.lower():
                last_error = f"{fmt}: dosya gerçek .xlsx değil (eski .xls biçimi olabilir)"
            else:
                last_error = f"{fmt}: {name}: {message}"
    raise ValueError(
        "Excel dosyası hiçbir okuyucu ile açılamadı. Son hata: " + str(last_error)
    )


def _sniff_delimited(uploaded_file):
    """Return a DataFrame if the bytes are actually CSV/TSV text, else None."""
    try:
        uploaded_file.seek(0)
        head = uploaded_file.read(4096)
        uploaded_file.seek(0)
    except Exception:
        return None
    sample = head.decode("utf-8-sig", errors="replace")
    first_line = sample.splitlines()[0] if sample.splitlines() else ""
    if "," not in first_line and ";" not in first_line and "\t" not in first_line:
        return None
    for sep in (None, ";", "\t"):
        try:
            uploaded_file.seek(0)
            frame = pd.read_csv(
                uploaded_file, dtype=str, sep=sep,
                engine="python" if sep is None else "c",
            )
            if len(frame.columns) >= 2:
                return frame
        except Exception:
            continue
    return None


def import_excel(uploaded_file):
    raw_name = getattr(uploaded_file, "name", "") or ""
    extension = Path(raw_name).suffix.lower()
    frame = None
    if extension == ".csv" or extension == ".txt":
        frame = _sniff_delimited(uploaded_file)
        if frame is None:
            try:
                uploaded_file.seek(0)
            except Exception:
                pass
            frame = pd.read_csv(uploaded_file, dtype=str, sep=None, engine="python")
    elif extension == ".xls":
        frame = _read_excel_any(uploaded_file)
    else:
        try:
            frame = pd.read_excel(uploaded_file, dtype=str, engine="openpyxl")
        except Exception:
            # The file may be mislabeled: old .xls, ODS or plain CSV named .xlsx.
            frame = _sniff_delimited(uploaded_file)
            if frame is None:
                frame = _read_excel_any(uploaded_file)
    frame = frame.dropna(how="all")
    col_name = find_column(frame.columns, COLUMN_ALIASES["name"])
    col_user = find_column(frame.columns, COLUMN_ALIASES["username"])
    col_pass = find_column(frame.columns, COLUMN_ALIASES["password"])

    missing = []
    if col_name is None:
        missing.append("MÜKELLEF ÜNVAN")
    if col_user is None:
        missing.append("GİB KULLANICI KODU")
    if col_pass is None:
        missing.append("GİB ŞİFRE")
    if missing:
        found = ", ".join(str(c) for c in list(frame.columns)[:10]) or "(boş sheet)"
        raise ValueError(
            "Eksik sütun(lar): " + ", ".join(missing)
            + " | Dosyada bulunan sütunlar: " + found
        )

    data = pd.DataFrame(
        {
            "name": frame[col_name].fillna("").astype(str).str.strip(),
            "username": frame[col_user].fillna("").astype(str).str.strip(),
            "password": frame[col_pass].fillna("").astype(str).str.strip(),
        }
    )
    data = data[(data.name != "") | (data.username != "") | (data.password != "")]

    inserted = duplicates = incomplete = credentials_ready = 0
    errors = []
    for index, row in data.iterrows():
        name, username, password = row["name"], row["username"], row["password"]
        if not name:
            incomplete += 1
            errors.append(f"Excel satırı {index + 2}: mükellef ünvanı boş.")
            continue
        ok, _, taxpayer_id = add_taxpayer(name)
        if ok:
            inserted += 1
        else:
            duplicates += 1
        if username and password and taxpayer_id is not None:
            st.session_state.session_credentials[taxpayer_id] = {
                "username": username,
                "password": password,
            }
            credentials_ready += 1
        else:
            incomplete += 1
            errors.append(f"{name}: kullanıcı kodu veya şifre eksik.")

    return {
        "total": len(data),
        "inserted": inserted,
        "duplicates": duplicates,
        "incomplete": incomplete,
        "credentials_ready": credentials_ready,
        "errors": errors,
    }

# -----------------------------------------------------------------------------
# Worker / IPC helpers
# -----------------------------------------------------------------------------

def write_json_atomic(path: Path, payload: dict):
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp_path, path)


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def get_worker_paths(worker_dir: Path):
    return {
        "status": worker_dir / "status.json",
        "command": worker_dir / "command.json",
        "result": worker_dir / "result.json",
        "inspection": worker_dir / "inspection.json",
        "log": worker_dir / "worker.log",
    }


def start_browser_worker(taxpayer_id: int, credentials: dict | None = None) -> tuple[bool, str]:
    if not WORKER_SCRIPT.exists():
        return False, "portal_worker.py bulunamadı. ZIP içindeki iki Python dosyası aynı klasörde olmalı."

    current_dir = st.session_state.worker_dir
    if current_dir:
        paths = get_worker_paths(Path(current_dir))
        status = read_json(paths["status"], {}) or {}
        proc = st.session_state.worker_process
        process_alive = proc is not None and proc.poll() is None
        if process_alive and status.get("state") not in ("stopped", "error_exit"):
            if st.session_state.worker_taxpayer_id != taxpayer_id:
                return False, "Açık tarayıcı başka bir mükellefe ait. Önce Tarayıcı Oturumunu Kapat."
            if credentials and credentials.get("username") and credentials.get("password"):
                ok, fill_message = send_worker_message({
                    "action": "fill_credentials",
                    "username": credentials["username"],
                    "password": credentials["password"],
                })
                if ok:
                    return True, "Tarayıcı zaten açık. Seçili mükellefin giriş bilgileri yeniden doldurulmak üzere gönderildi."
                return False, fill_message
            return False, "Tarayıcı yardımcı süreci zaten açık. Mevcut oturumu kullan."

    worker_id = uuid.uuid4().hex
    worker_dir = WORKERS_DIR / worker_id
    worker_dir.mkdir(parents=True, exist_ok=True)
    paths = get_worker_paths(worker_dir)
    write_json_atomic(paths["status"], {"state": "starting", "message": "Tarayıcı başlatılıyor."})

    log_handle = open(paths["log"], "a", encoding="utf-8")
    try:
        proc = subprocess.Popen(
            [sys.executable, str(WORKER_SCRIPT), "--workdir", str(worker_dir)],
            cwd=str(APP_DIR),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    finally:
        log_handle.close()

    st.session_state.worker_dir = str(worker_dir)
    st.session_state.worker_process = proc
    st.session_state.worker_taxpayer_id = taxpayer_id

    # The user explicitly starts this taxpayer's browser session. If the
    # credentials are present in this Streamlit session, queue a one-time
    # fill command through stdin. The worker never writes these values to disk.
    if credentials and credentials.get("username") and credentials.get("password"):
        ok, fill_message = send_worker_message({
            "action": "fill_credentials",
            "username": credentials["username"],
            "password": credentials["password"],
        })
        if ok:
            return True, "Tarayıcı başlatıldı. Seçili mükellefin giriş bilgileri otomatik doldurulmak üzere gönderildi. CAPTCHA/güvenlik doğrulamasını sen tamamlayacaksın."
        return True, "Tarayıcı başlatıldı ancak otomatik doldurma komutu gönderilemedi: " + fill_message

    return True, "Tarayıcı başlatıldı. Bu mükellefin giriş bilgileri bu oturumda yok; Excel'i yeniden aktar veya giriş bilgilerini manuel gir."


def send_worker_message(payload: dict) -> tuple[bool, str]:
    """Send a one-time command over the worker stdin pipe; payload is not saved to disk."""
    proc = st.session_state.worker_process
    if proc is None or proc.poll() is not None:
        return False, "Tarayıcı yardımcı süreci açık değil. Önce Tarayıcıyı Aç düğmesine bas."
    if proc.stdin is None:
        return False, "Tarayıcı sürecinin güvenli komut kanalı açılamadı. Oturumu kapatıp yeniden başlat."
    try:
        proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        return True, "Otomatik doldurma komutu tarayıcıya gönderildi."
    except (BrokenPipeError, OSError, ValueError) as exc:
        return False, f"Tarayıcıya komut gönderilemedi: {exc}"


def stop_browser_worker() -> tuple[bool, str]:
    current_dir = st.session_state.worker_dir
    if not current_dir:
        return False, "Aktif tarayıcı oturumu bulunamadı."
    worker_dir = Path(current_dir)
    paths = get_worker_paths(worker_dir)
    write_json_atomic(paths["command"], {"action": "stop", "command_id": uuid.uuid4().hex})
    return True, "Tarayıcı kapatma komutu gönderildi."


def worker_status():
    current_dir = st.session_state.worker_dir
    if not current_dir:
        return None
    return read_json(get_worker_paths(Path(current_dir))["status"], {})


def save_scan_result(taxpayer_id: int, institution_filter: str, start_date, end_date, payload: dict):
    started_at = payload.get("started_at") or datetime.now().isoformat(timespec="seconds")
    finished_at = payload.get("finished_at") or datetime.now().isoformat(timespec="seconds")
    run_status = "Tamamlandı" if payload.get("complete") else "Eksik / doğrulanamadı"
    results = payload.get("records", [])
    new_count = 0

    with get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO scan_runs (
                taxpayer_id, institution_filter, start_date, end_date,
                started_at, finished_at, status, portal_total, pages_read,
                rows_read, matched_count, new_count, error_message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                taxpayer_id,
                institution_filter,
                start_date.isoformat() if start_date else None,
                end_date.isoformat() if end_date else None,
                started_at,
                finished_at,
                run_status,
                payload.get("portal_total"),
                int(payload.get("pages_read", 0)),
                int(payload.get("rows_read", 0)),
                len(results),
                0,
                payload.get("error"),
            ),
        )
        scan_id = int(cur.lastrowid)

        for record in results:
            institution = str(record.get("institution", "")).strip()
            unit = str(record.get("unit", "")).strip()
            doc_type = str(record.get("document_type", "")).strip()
            doc_no = str(record.get("document_no", "")).strip()
            sent_at = str(record.get("sent_at", "")).strip()
            delivery_at = str(record.get("delivery_at", "")).strip()

            identity = "|".join([
                str(taxpayer_id), normalize_text(institution), normalize_text(unit),
                normalize_text(doc_type), normalize_text(doc_no), normalize_text(sent_at)
            ])
            fingerprint = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            now = datetime.now().isoformat(timespec="seconds")

            existing = conn.execute(
                "SELECT id FROM tebligat_records WHERE fingerprint = ?",
                (fingerprint,),
            ).fetchone()

            if existing:
                conn.execute(
                    """
                    UPDATE tebligat_records
                    SET last_seen_at = ?, last_scan_id = ?,
                        unit = ?, delivery_at = ?
                    WHERE fingerprint = ?
                    """,
                    (now, scan_id, unit, delivery_at, fingerprint),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO tebligat_records (
                        taxpayer_id, fingerprint, institution, unit,
                        document_type, document_no, sent_at, delivery_at,
                        first_seen_at, last_seen_at, last_scan_id, acknowledged
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        taxpayer_id, fingerprint, institution, unit,
                        doc_type, doc_no, sent_at, delivery_at,
                        now, now, scan_id,
                    ),
                )
                new_count += 1

        conn.execute("UPDATE scan_runs SET new_count = ? WHERE id = ?", (new_count, scan_id))
        conn.commit()

    return scan_id, new_count


def get_records(search_text="", only_new=False, taxpayer_id=None):
    query = """
        SELECT r.*, t.name AS taxpayer_name
        FROM tebligat_records r
        JOIN taxpayers t ON t.id = r.taxpayer_id
        WHERE 1=1
    """
    params = []
    if search_text.strip():
        like = f"%{search_text.strip()}%"
        query += " AND (t.name LIKE ? OR r.institution LIKE ? OR r.document_type LIKE ? OR r.unit LIKE ? OR r.document_no LIKE ?)"
        params.extend([like, like, like, like, like])
    if only_new:
        query += " AND r.acknowledged = 0"
    if taxpayer_id is not None:
        query += " AND r.taxpayer_id = ?"
        params.append(taxpayer_id)
    query += " ORDER BY substr(r.sent_at,7,4)||substr(r.sent_at,4,2)||substr(r.sent_at,1,2)||substr(r.sent_at,12) DESC, r.id DESC"
    with get_connection() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def get_scan_runs(limit=50):
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT s.*, t.name AS taxpayer_name
            FROM scan_runs s
            JOIN taxpayers t ON t.id = s.taxpayer_id
            ORDER BY s.id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def acknowledge_record(record_id: int):
    with get_connection() as conn:
        conn.execute("UPDATE tebligat_records SET acknowledged = 1 WHERE id = ?", (record_id,))
        conn.commit()


def acknowledge_all_new():
    with get_connection() as conn:
        conn.execute("UPDATE tebligat_records SET acknowledged = 1 WHERE acknowledged = 0")
        conn.commit()

# -----------------------------------------------------------------------------
# Live worker status + scan action
# -----------------------------------------------------------------------------

@st.fragment(run_every="2s")
def render_live_scan_panel(taxpayer_id: int, start_date, end_date, date_range_valid: bool = True):
    """Refresh worker status automatically so the scan button is not stuck disabled."""
    current_status = worker_status() or {}
    state = current_status.get("state", "bilinmiyor")
    message = current_status.get("message", "")
    proc = st.session_state.worker_process
    process_alive = proc is not None and proc.poll() is None

    if process_alive and st.session_state.worker_taxpayer_id != taxpayer_id:
        st.warning("Açık tarayıcı başka bir mükellefe ait. Devam etmek için önce Tarayıcı Oturumunu Kapat.")
        return

    if state in ("captcha_wait", "captcha_wait_retry", "logged_in"):
        (st.success if state == "logged_in" else st.info)(message)
    elif state in ("captcha_missing", "manual_login", "logging_in"):
        st.warning(message)
    elif state == "ready":
        st.success(message or "Tarayıcı hazır. Giriş yapabilirsin.")
    elif state == "credentials_filled":
        st.success(message or "Giriş bilgileri dolduruldu. CAPTCHA'yı tamamlayıp giriş yap.")
    elif state == "fill_error":
        st.error(message)
    elif state == "scanning":
        st.info("Otomatik tarama devam ediyor: " + message)
    elif state == "scan_complete":
        st.success("Son tarama tamamlandı. " + message)
        if current_status.get("skipped_institutions"):
            st.caption("Bu hesapta bulunmadığı için atlanan kurumlar: " + ", ".join(current_status["skipped_institutions"]))
    elif state in ("scan_error", "inspect_error", "error", "error_exit"):
        st.error(message or "Tarayıcı yardımcı sürecinde hata oluştu.")
    elif state == "stopped":
        st.caption("Tarayıcı oturumu kapatılmış.")
    elif state == "starting":
        st.info("Tarayıcı başlatılıyor. Durum otomatik yenileniyor...")
    elif current_status:
        st.info(message or f"Tarayıcı durumu: {state}")
    else:
        st.caption("Henüz tarayıcı oturumu başlatılmadı.")

    if process_alive and state == "captcha_wait" and current_status.get("captcha_image"):
        st.image(base64.b64decode(current_status["captcha_image"]), width="content")
        with st.form(f"captcha_form_{current_status.get('captcha_id')}", clear_on_submit=True):
            code = st.text_input("Doğrulama kodu", max_chars=12, autocomplete="off")
            sent = st.form_submit_button("Gönder ve Giriş Yap", type="primary")
        if sent and code.strip():
            ok, info = send_worker_message({"action": "submit_captcha", "code": code.strip()})
            if not ok:
                st.error(info)
            else:
                st.info("Kod gönderildi.")
    if process_alive and state in ("captcha_wait", "captcha_wait_retry"):
        try:
            import captcha_ocr as _co
            ocr_hazir = _co.mevcut_mu()
            ocr_detay = " | ".join(_co.son_hatalar())[-160:]
        except Exception as exc:
            ocr_hazir = False
            ocr_detay = f"captcha_ocr modülü yüklenemedi: {type(exc).__name__}"
        if ocr_hazir:
            st.caption("✅ Otomatik okuma motoru hazır.")
        else:
            st.error(
                "⚠️ Otomatik okuma motoru KURULU/ÇALIŞIR değil; buton yalnızca elle kod "
                "girmeni sağlar. Çözüm: Python 3.12 venv içinde `pip install ddddocr` "
                "(Python 3.13+ desteklenmez). Son hata: " + (ocr_detay or "bilinmiyor")
            )
        col_ocr, col_refresh = st.columns(2)
        with col_ocr:
            if st.button("🤖 CAPTCHA'yı otomatik çöz ve giriş yap",
                         key=f"captcha_auto_{taxpayer_id}", type="primary", width="stretch"):
                ok, info = send_worker_message({"action": "auto_solve_captcha"})
                if not ok:
                    st.error(info)
                else:
                    st.info("Otomatik çözümleme başlatıldı; 2 saniye içinde durum güncellenir.")
        with col_refresh:
            if st.button("Doğrulama görselini yeniden al", key=f"captcha_refresh_{taxpayer_id}", width="stretch"):
                send_worker_message({"action": "refresh_captcha"})
    if current_status.get("diagnostics"):
        with st.expander("Teknik bilgi (destek için kopyala)"):
            st.json(current_status["diagnostics"])

    # Back-up manual refresh. Normally the fragment refreshes every 2 seconds.
    if st.button("↻ Durumu şimdi yenile", key=f"refresh_worker_{taxpayer_id}"):
        st.rerun(scope="app")

    blocking_states = {"logging_in", "starting", "scanning", "scan_complete", "stopped", "error_exit", "error"}
    can_scan = process_alive and state not in blocking_states and state != "bilinmiyor" and date_range_valid

    if not process_alive and state == "scan_complete":
        st.caption("Önceki tarama bitti ve tarayıcı kapandı. Yeni tarama için Tarayıcıyı Aç butonunu yeniden kullan.")

    if st.button(
        "▶ Taramayı Başlat",
        type="primary",
        disabled=not can_scan,
        width="stretch",
        key=f"start_scan_{taxpayer_id}",
    ):
        worker_dir_str = st.session_state.worker_dir
        if not worker_dir_str:
            st.error("Tarayıcı oturumu bulunamadı. Önce Tarayıcıyı Aç butonuna bas.")
            return

        paths = get_worker_paths(Path(worker_dir_str))
        command_id = uuid.uuid4().hex
        command = {
            "action": "scan_all",
            "command_id": command_id,
            "start_date": start_date.isoformat() if start_date else None,
            "end_date": end_date.isoformat() if end_date else None,
        }
        if paths["result"].exists():
            paths["result"].unlink()
        if paths["command"].exists():
            paths["command"].unlink()
        write_json_atomic(paths["command"], command)

        deadline = time.time() + 900
        result_payload = None
        last_status_message = "Portal kontrolü başlatıldı."
        with st.spinner("e-Tebligat sayfası açılıyor; GİB/VDK filtreleri ve tüm sayfalar otomatik kontrol ediliyor..."):
            while time.time() < deadline:
                status_now = read_json(paths["status"], {}) or {}
                last_status_message = status_now.get("message", last_status_message)
                result_payload = read_json(paths["result"], None)
                if result_payload and result_payload.get("command_id") == command_id:
                    break
                proc_now = st.session_state.worker_process
                if proc_now is not None and proc_now.poll() is not None:
                    time.sleep(0.3)
                    result_payload = read_json(paths["result"], None)
                    if result_payload and result_payload.get("command_id") == command_id:
                        break
                    break
                time.sleep(0.5)

        if result_payload and result_payload.get("command_id") == command_id:
            if result_payload.get("error"):
                st.error("Tarama tamamlanamadı: " + result_payload["error"])
            else:
                scan_filter_label = result_payload.get("institution_filter", "GİB + VDK")
                scan_id, new_count = save_scan_result(
                    taxpayer_id,
                    scan_filter_label,
                    start_date,
                    end_date,
                    result_payload,
                )
                st.session_state.last_scan_result_id = scan_id
                available = result_payload.get("available_institutions", [])
                skipped = result_payload.get("skipped_institutions", [])
                st.success(
                    f"Tarama tamamlandı. {result_payload.get('rows_read', 0)} satır / "
                    f"{result_payload.get('pages_read', 0)} sayfa okundu; "
                    f"{len(result_payload.get('records', []))} uygun kayıt bulundu; "
                    f"{new_count} kayıt ilk kez görüldü. Tarama no: {scan_id}."
                )
                if available:
                    st.write("Taranan kurumlar: " + ", ".join(available))
                if skipped:
                    st.info("Bu mükellefte bulunmayan kurum seçenekleri atlandı: " + ", ".join(skipped))
                if not result_payload.get("complete"):
                    st.warning("Tarama bütünlüğü doğrulanamadı. Sonucu tam kontrol olarak kabul etme.")
                st.rerun(scope="app")
        else:
            st.error(
                "Tarama için sonuç alınamadı veya 15 dakika içinde tamamlanmadı. "
                "Chromium ve portal oturumunu kontrol et. Ayrıntı için data/workers klasöründeki worker.log dosyasına bak. "
                + last_status_message
            )


# -----------------------------------------------------------------------------
# Sidebar
# -----------------------------------------------------------------------------

with st.sidebar:
    st.markdown("# E-Tebligat")
    st.caption("Mükellef Takip Sistemi")
    st.divider()
    page = st.radio(
        "MENÜ",
        ["Genel Bakış", "Mükellef Yönetimi", "Excel Aktarımı", "Tebligat Kontrolü", "Toplu Kontrol", "Tebligat Geçmişi", "Analiz ve Rapor"],
        label_visibility="collapsed",
        key="menu",
    )
    st.divider()
    st.caption("Yerel bilgisayar uygulaması")
    st.caption("Sürüm 0.9.1")
    st.caption("Veritabanı bu bilgisayarda tutulur.")

ek_sayfalar.stil()
all_taxpayers = list_taxpayers()
credential_count = len(st.session_state.session_credentials)

# -----------------------------------------------------------------------------
# Dashboard
# -----------------------------------------------------------------------------

if page == "Genel Bakış":
    ek_sayfalar.genel(SimpleNamespace(**globals()))

# -----------------------------------------------------------------------------
# Taxpayer management
# -----------------------------------------------------------------------------

elif page == "Mükellef Yönetimi":
    st.title("Mükellef Yönetimi")
    st.caption("Kayıtlı mükellefleri ara, ekle, düzenle veya sil.")

    with st.expander("＋ Yeni mükellef ekle", expanded=False):
        with st.form("add_taxpayer_form", clear_on_submit=True):
            new_name = st.text_input("Mükellef ünvanı", placeholder="Örn. Örnek Ticaret Ltd. Şti.")
            submitted = st.form_submit_button("Mükellefi Kaydet", type="primary")
        if submitted:
            ok, message, _ = add_taxpayer(new_name)
            if ok:
                st.success(message)
                st.rerun()
            else:
                st.error(message)

    search = st.text_input("Mükellef ara", placeholder="Ünvan yazarak ara...")
    rows = list_taxpayers(search)
    st.caption(f"Gösterilen kayıt: {len(rows)} / Toplam: {len(all_taxpayers)}")

    if rows:
        st.dataframe(
            pd.DataFrame([
                {
                    "Mükellef Ünvanı": row["name"],
                    "Giriş Bilgisi (bu oturum)": "Excel'den aktarıldı" if row["id"] in st.session_state.session_credentials else "Bu oturumda yok",
                    "Kayıt Tarihi": row["created_at"].replace("T", " "),
                }
                for row in rows
            ]),
            width="stretch",
            hide_index=True,
        )

        st.divider()
        edit_col, delete_col = st.columns(2)
        options = {f'{row["name"]} · #{row["id"]}': row for row in rows}

        with edit_col:
            st.subheader("Mükellef düzenle")
            selected_edit_label = st.selectbox("Düzenlenecek kayıt", list(options.keys()), key="edit_select")
            selected_edit = options[selected_edit_label]
            with st.form("edit_taxpayer_form"):
                edited_name = st.text_input("Yeni ünvan", value=selected_edit["name"])
                save_edit = st.form_submit_button("Değişiklikleri Kaydet")
            if save_edit:
                ok, message = update_taxpayer(selected_edit["id"], edited_name)
                if ok:
                    st.success(message)
                    st.rerun()
                else:
                    st.error(message)

        with delete_col:
            st.subheader("Mükellef sil")
            selected_delete_label = st.selectbox("Silinecek kayıt", list(options.keys()), key="delete_select")
            selected_delete = options[selected_delete_label]
            confirm_delete = st.checkbox("Bu mükellefi silmek istediğimi onaylıyorum.", key="confirm_delete")
            if st.button("Seçili Mükellefi Sil", type="secondary", disabled=not confirm_delete):
                delete_taxpayer(selected_delete["id"])
                st.session_state.session_credentials.pop(selected_delete["id"], None)
                st.success("Mükellef silindi.")
                st.rerun()
    else:
        st.info("Aramana uygun kayıt bulunamadı veya henüz mükellef eklenmedi.")

# -----------------------------------------------------------------------------
# Excel import
# -----------------------------------------------------------------------------

elif page == "Excel Aktarımı":
    st.title("Excel Aktarımı")
    st.caption("Mevcut Excel dosyanı kullanarak mükellefleri toplu şekilde ekle.")
    st.markdown(
        "Excel dosyasında şu üç sütun bulunmalı: **MÜKELLEF ÜNVAN**, **GİB KULLANICI KODU**, **GİB ŞİFRE**."
    )
    st.info(
        "Bu sürüm mükellef ünvanlarını kalıcı kaydeder. Kullanıcı kodu ve şifreler yalnızca açık uygulama oturumunun belleğinde tutulur; Tebligat Kontrolü ekranında açıkça onayladığında giriş alanlarına aktarılır. Diske kaydedilmez."
    )

    uploaded = st.file_uploader(
        "Excel dosyanı seç", type=["xlsx", "xlsm", "xls", "csv"], key="excel_upload_v04"
    )
    if uploaded is not None and st.button("Excel'i Aktar", type="primary"):
        try:
            result = import_excel(uploaded)
            st.success("Excel aktarımı tamamlandı.")
            a, b, c, d = st.columns(4)
            a.metric("Dosyadaki Kayıt", result["total"])
            b.metric("Yeni Eklenen", result["inserted"])
            c.metric("Zaten Kayıtlı", result["duplicates"])
            d.metric("Giriş Bilgisi Hazır", result["credentials_ready"])
            if result["errors"]:
                with st.expander("Eksik veya hatalı satırları göster"):
                    for error in result["errors"]:
                        st.write(f"- {error}")
            st.caption("Mükellef Yönetimi bölümünden eklenen kayıtları görebilirsin.")
        except Exception as exc:
            st.error("Excel dosyası okunamadı. Dosya biçimini ve sütun başlıklarını kontrol et.")
            st.caption(str(exc))

    st.divider()
    st.subheader("Aktarım sonrası kayıtlar")
    if all_taxpayers:
        st.dataframe(
            pd.DataFrame([{"Mükellef Ünvanı": x["name"]} for x in all_taxpayers]),
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("Henüz kayıt bulunmuyor.")

# -----------------------------------------------------------------------------
# Tebligat control
# -----------------------------------------------------------------------------

elif page == "Tebligat Kontrolü":
    st.title("Tebligat Kontrolü")
    st.caption("CAPTCHA/güvenlik doğrulamasından sonra e-Tebligat sayfası ve kurum filtreleri otomatik yönetilir.")

    if not all_taxpayers:
        st.warning("Önce Excel Aktarımı veya Mükellef Yönetimi bölümünden mükellef eklemelisin.")
    else:
        taxpayer_options = {f'{row["name"]} · #{row["id"]}': row for row in all_taxpayers}
        selected_label = st.selectbox("Kontrol edilecek mükellef", list(taxpayer_options.keys()))
        selected_taxpayer = taxpayer_options[selected_label]

        st.markdown("#### 1. Tarayıcıyı aç ve giriş yap")
        st.write(
            "Tarayıcı açıldığında seçili mükellefin giriş bilgilerini otomatik doldurabilirsin. "
            "Doğrulama kodu ekranda gösterilir; kodu yazıp Gönder ve Giriş Yap'a basman yeterli. "
            "Giriş tamamlandıktan sonra e-Tebligat menüsüne kendin gitmen gerekmiyor. "
            "Tarayıcı durumu 2 saniyede bir otomatik yenilenir; Taramayı Başlat düğmesi için giriş bilgilerini tekrar doldurman gerekmez."
        )
        selected_credentials = st.session_state.session_credentials.get(selected_taxpayer["id"])
        start_col, stop_col = st.columns([1, 1])
        with start_col:
            if st.button("🌐 Tarayıcıyı Aç ve Bilgileri Doldur", type="primary", width="stretch"):
                ok, message = start_browser_worker(selected_taxpayer["id"], selected_credentials)
                if ok:
                    st.success(message)
                    st.rerun()
                else:
                    st.error(message)
        with stop_col:
            if st.button("Tarayıcı Oturumunu Kapat", width="stretch"):
                ok, message = stop_browser_worker()
                (st.success if ok else st.info)(message)

        # Explicit retry button in case the portal login form was not ready
        # when the first fill command arrived, or the user changed taxpayer.
        proc_for_fill = st.session_state.worker_process
        worker_alive_for_fill = proc_for_fill is not None and proc_for_fill.poll() is None
        if selected_credentials:
            st.caption("Seçili mükellefin giriş bilgileri bu oturumun belleğinde mevcut.")
            if st.button(
                "🔑 Giriş bilgilerini yeniden doldur",
                width="stretch",
                disabled=not worker_alive_for_fill or st.session_state.worker_taxpayer_id != selected_taxpayer["id"],
                key=f"refill_credentials_{selected_taxpayer['id']}",
            ):
                ok, fill_message = send_worker_message({
                    "action": "fill_credentials",
                    "username": selected_credentials["username"],
                    "password": selected_credentials["password"],
                })
                if ok:
                    st.success("Doldurma komutu gönderildi. Durum panelini kontrol et.")
                    st.rerun()
                else:
                    st.error(fill_message)
        else:
            st.warning(
                "Bu mükellefin kullanıcı kodu ve şifresi bu Streamlit oturumunun belleğinde yok. "
                "Excel Aktarımı bölümünden dosyayı yeniden aktar; giriş bilgileri diske kaydedilmez."
            )

        # Optional local filter uses the portal's Gönderme Tarihi column.
        # The portal's own date fields are intentionally left empty by the worker
        # because they refer to Tebliğ Tarihi, not Gönderme Tarihi.
        st.markdown("#### 2. Gönderme tarihi filtresi")
        use_date_filter = st.checkbox(
            "Belirli bir gönderme tarihi aralığını tara",
            value=False,
            key=f"enable_sent_date_filter_{selected_taxpayer['id']}",
        )
        start_date = None
        end_date = None
        date_range_valid = True

        if use_date_filter:
            date_col1, date_col2 = st.columns(2)
            today = date.today()
            month_start = today.replace(day=1)
            with date_col1:
                start_date = st.date_input(
                    "Gönderme başlangıç tarihi",
                    value=month_start,
                    key=f"sent_start_{selected_taxpayer['id']}",
                )
            with date_col2:
                end_date = st.date_input(
                    "Gönderme bitiş tarihi",
                    value=today,
                    key=f"sent_end_{selected_taxpayer['id']}",
                )
            if start_date > end_date:
                date_range_valid = False
                st.error("Başlangıç tarihi bitiş tarihinden sonra olamaz. Tarihleri düzelt.")

        render_live_scan_panel(
            selected_taxpayer["id"],
            start_date,
            end_date,
            date_range_valid=date_range_valid,
        )

        st.divider()
        st.markdown("#### 3. Bu mükellefte yeni bulunan tebligatlar")
        records = get_records(only_new=True, taxpayer_id=selected_taxpayer["id"])
        if records:
            display = pd.DataFrame([
                {
                    "Kurum": r["institution"],
                    "Alt Birim": r["unit"],
                    "Belge Türü": r["document_type"],
                    "Belge No": r["document_no"],
                    "Gönderme Tarihi": r["sent_at"],
                    "Tebliğ Tarihi": r["delivery_at"],
                }
                for r in records
            ])
            st.dataframe(display, width="stretch", hide_index=True)
            if st.button("Bu mükellefin yeni bildirimlerini görüldü olarak işaretle"):
                with get_connection() as conn:
                    conn.execute(
                        "UPDATE tebligat_records SET acknowledged = 1 WHERE taxpayer_id = ? AND acknowledged = 0",
                        (selected_taxpayer["id"],),
                    )
                    conn.commit()
                st.success("Uygulamadaki yeni bildirim işaretleri güncellendi. Portal kayıtlarına dokunulmadı.")
                st.rerun()
        else:
            st.info("Bu mükellef için henüz yeni kaydedilmiş tebligat yok.")

# -----------------------------------------------------------------------------
# History
# -----------------------------------------------------------------------------

elif page == "Tebligat Geçmişi":
    st.title("Tebligat Geçmişi")
    st.caption("Daha önce taranıp yerel veritabanına kaydedilmiş bildirimler ve kontrol geçmişi.")

    only_new = st.checkbox("Yalnızca yeni bildirimleri göster", value=False)
    search = st.text_input("Kayıtlarda ara", placeholder="Mükellef, kurum, belge türü veya belge no...")
    taxpayers_for_filter = {"Tüm mükellefler": None}
    for taxpayer in all_taxpayers:
        taxpayers_for_filter[f'{taxpayer["name"]} · #{taxpayer["id"]}'] = taxpayer["id"]
    taxpayer_label = st.selectbox("Mükellef filtresi", list(taxpayers_for_filter.keys()))
    selected_taxpayer_id = taxpayers_for_filter[taxpayer_label]

    records = get_records(search_text=search, only_new=only_new, taxpayer_id=selected_taxpayer_id)
    if records:
        st.dataframe(
            pd.DataFrame([
                {
                    "Mükellef": r["taxpayer_name"],
                    "Kurum": r["institution"],
                    "Alt Birim": r["unit"],
                    "Belge Türü": r["document_type"],
                    "Belge No": r["document_no"],
                    "Gönderme Tarihi": r["sent_at"],
                    "Tebliğ Tarihi": r["delivery_at"],
                    "İlk Görülme": r["first_seen_at"],
                    "Durum": "Yeni" if not r["acknowledged"] else "Görüldü",
                }
                for r in records
            ]),
            width="stretch",
            hide_index=True,
        )
        if st.button("Gösterilen tüm yeni bildirimleri görüldü olarak işaretle"):
            if selected_taxpayer_id is None and not search.strip():
                acknowledge_all_new()
            else:
                ids = [r["id"] for r in records if not r["acknowledged"]]
                with get_connection() as conn:
                    conn.executemany(
                        "UPDATE tebligat_records SET acknowledged = 1 WHERE id = ?",
                        [(record_id,) for record_id in ids],
                    )
                    conn.commit()
            st.success("Bildirim durumları güncellendi. Portal kayıtlarına dokunulmadı.")
            st.rerun()
    else:
        st.info("Arama kriterlerine uygun kayıt yok.")

    st.divider()
    st.subheader("Son tarama geçmişi")
    runs = get_scan_runs()
    if runs:
        st.dataframe(
            pd.DataFrame([
                {
                    "Mükellef": r["taxpayer_name"],
                    "Kurum": r["institution_filter"],
                    "Başlangıç": r["start_date"] or "Tümü",
                    "Bitiş": r["end_date"] or "Tümü",
                    "Durum": r["status"],
                    "Portal Toplamı": r["portal_total"],
                    "Okunan Sayfa": r["pages_read"],
                    "Uygun Kayıt": r["matched_count"],
                    "Yeni Kayıt": r["new_count"],
                    "Bitiş Zamanı": r["finished_at"],
                }
                for r in runs
            ]),
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("Henüz tarama geçmişi yok.")

if page == "Toplu Kontrol":
    ek_sayfalar.toplu(SimpleNamespace(**globals()))
elif page == "Analiz ve Rapor":
    ek_sayfalar.analiz(SimpleNamespace(**globals()))

st.sidebar.divider()
st.sidebar.caption(f"Yerel veritabanı: {DB_PATH}")
st.sidebar.caption("Giriş bilgileri bu uygulama sürümünde diske kaydedilmez.")
