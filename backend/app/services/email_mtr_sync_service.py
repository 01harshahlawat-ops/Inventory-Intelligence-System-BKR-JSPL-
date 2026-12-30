"""
Automated Email-to-ERP Amazon MTR & Order Report Ingest Service.

Connects to an IMAP mailbox (e.g., Gmail App Password), inspects unread
messages containing Amazon GST MTR or Order Report attachments (.csv, .zip,
.xlsx, .xls, .tsv, .txt), verifies the tabular columns match Amazon orders/MTR,
deduplicates processed files by SHA-256 via `audit_logs`, and runs
`ingest_amazon_mtr()` so JSPL (company_id=3) and BKR (company_id=2) invoice
numbers (`VSHB-...`, `IN-...`, `BLR8-...`, etc.) update automatically.
"""

import email
import hashlib
import imaplib
import io
import logging
import os
import re
import zipfile
from datetime import datetime, timedelta
from email.header import decode_header
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from sqlalchemy.orm import Session

from app.models.schema import AuditLog
from app.services.amazon_mtr_ingestion_service import _load_mtr_dataframe, ingest_amazon_mtr

logger = logging.getLogger(__name__)

_SUPPORTED_EXTS = (".csv", ".tsv", ".txt", ".xlsx", ".xls")
_AUDIT_ENTITY_TYPE = "MTR_EMAIL_INGEST"


def _decode_mime_text(raw_val: Optional[str]) -> str:
    if not raw_val:
        return ""
    parts = []
    for chunk, enc in decode_header(raw_val):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(enc or "utf-8", errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _mask_email(addr: str) -> str:
    if not addr or "@" not in addr:
        return addr or ""
    local, domain = addr.split("@", 1)
    if len(local) <= 2:
        return f"{local[0]}***@{domain}"
    return f"{local[:2]}***@{domain}"


def get_email_mtr_config() -> Dict[str, Any]:
    email_addr = (os.getenv("MTR_IMAP_EMAIL") or "").strip()
    password = (os.getenv("MTR_IMAP_PASSWORD") or "").strip()
    host = (os.getenv("MTR_IMAP_HOST") or "imap.gmail.com").strip()
    port = int(os.getenv("MTR_IMAP_PORT") or "993")
    folder = (os.getenv("MTR_IMAP_FOLDER") or "INBOX").strip()
    lookback_days = int(os.getenv("MTR_IMAP_LOOKBACK_DAYS") or "14")
    poll_minutes = int(os.getenv("MTR_EMAIL_POLL_INTERVAL_MINUTES") or "15")
    mark_seen = (os.getenv("MTR_IMAP_MARK_SEEN") or "true").strip().lower() in ("1", "true", "yes")
    sync_inventory = (os.getenv("MTR_IMAP_SYNC_INVENTORY") or "true").strip().lower() in ("1", "true", "yes")

    missing = []
    if not email_addr:
        missing.append("MTR_IMAP_EMAIL")
    if not password:
        missing.append("MTR_IMAP_PASSWORD")

    return {
        "configured": bool(email_addr and password),
        "missing_fields": missing,
        "email": email_addr,
        "masked_email": _mask_email(email_addr) if email_addr else None,
        "password": password,
        "host": host,
        "port": port,
        "folder": folder,
        "lookback_days": lookback_days,
        "poll_interval_minutes": poll_minutes,
        "mark_seen": mark_seen,
        "sync_inventory": sync_inventory,
    }


def _expand_attachment(filename: str, raw_bytes: bytes) -> List[Tuple[str, bytes]]:
    """Expand .zip archives (excluding .xlsx OOXML packages) into tabular file payloads."""
    fname = (filename or "attachment").strip()
    low = fname.lower()
    is_zip_archive = False
    if raw_bytes[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                names = zf.namelist()
                is_ooxml = any(n.startswith("xl/") or n == "[Content_Types].xml" for n in names)
                if low.endswith(".zip") or not is_ooxml:
                    is_zip_archive = True
                    extracted: List[Tuple[str, bytes]] = []
                    for member in names:
                        ml = member.lower()
                        if member.endswith("/") or "__MACOSX" in member or os.path.basename(member).startswith("."):
                            continue
                        if ml.endswith(_SUPPORTED_EXTS):
                            extracted.append((f"{fname}:{os.path.basename(member)}", zf.read(member)))
                    return extracted
        except zipfile.BadZipFile:
            is_zip_archive = False

    if is_zip_archive:
        return []
    if low.endswith(_SUPPORTED_EXTS):
        return [(fname, raw_bytes)]
    return []


def _looks_like_amazon_mtr_or_orders(df: Optional[pd.DataFrame]) -> bool:
    if df is None or df.empty:
        return False
    norms = {re.sub(r"[^a-z0-9]+", "", str(c).lstrip("\ufeff").strip().lower()) for c in df.columns}
    has_order_id = any(k in norms for k in ("orderid", "amazonorderid"))
    has_sku = any(k in norms for k in ("sku", "sellersku", "merchantsku"))
    return has_order_id and has_sku


def _detect_company_hint(subject: str, sender: str, filename: str, df: pd.DataFrame) -> int:
    for col in df.columns:
        norm = re.sub(r"[^a-z0-9]+", "", str(col).lstrip("\ufeff").strip().lower())
        if norm == "sellergstin":
            sample_vals = df[col].dropna().astype(str).head(25).tolist()
            for v in sample_vals:
                vu = v.upper()
                if "AEFPS" in vu:
                    return 2
                if "AAFCJ" in vu:
                    return 3
    hint = f"{subject} {sender} {filename}".lower()
    if any(tok in hint for tok in ("bkr", "raman", "aefps")):
        return 2
    return 3


def get_email_mtr_status(db: Session) -> Dict[str, Any]:
    cfg = get_email_mtr_config()
    recent_rows = (
        db.query(AuditLog)
        .filter(AuditLog.entity_type == _AUDIT_ENTITY_TYPE)
        .order_by(AuditLog.id.desc())
        .limit(10)
        .all()
    )
    return {
        "configured": cfg["configured"],
        "missing_fields": cfg["missing_fields"],
        "masked_email": cfg["masked_email"],
        "imap_host": cfg["host"],
        "imap_port": cfg["port"],
        "imap_folder": cfg["folder"],
        "poll_interval_minutes": cfg["poll_interval_minutes"],
        "recent_ingests": [
            {
                "id": r.id,
                "company_id": r.company_id,
                "status": r.event_type,
                "sha256": r.message,
                "details": r.metadata_payload or {},
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in recent_rows
        ],
    }


def sync_mtr_from_email(
    db: Session,
    include_seen: bool = False,
    force: bool = False,
    lookback_days: Optional[int] = None,
    max_emails: int = 25,
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Poll the configured IMAP inbox for Amazon MTR / Order Report attachments
    and ingest them via `ingest_amazon_mtr`.
    """
    cfg = get_email_mtr_config()
    if not cfg["configured"]:
        return {
            "configured": False,
            "skipped": True,
            "reason": f"Missing environment variables: {', '.join(cfg['missing_fields'])}",
        }

    days = lookback_days if lookback_days is not None else cfg["lookback_days"]
    since_str = (datetime.utcnow() - timedelta(days=max(1, days))).strftime("%d-%b-%Y")

    existing_hashes = set()
    if not force:
        hash_rows = (
            db.query(AuditLog.message)
            .filter(
                AuditLog.entity_type == _AUDIT_ENTITY_TYPE,
                AuditLog.event_type == "SUCCESS",
                AuditLog.message.isnot(None),
            )
            .order_by(AuditLog.id.desc())
            .limit(500)
            .all()
        )
        existing_hashes = {r[0] for r in hash_rows if r[0]}

    emails_scanned = 0
    files_processed = 0
    files_skipped_duplicate = 0
    files_skipped_non_mtr = 0
    total_rows_parsed = 0
    records_updated = 0
    records_inserted = 0
    ship_count = 0
    ship_net = 0.0
    ref_count = 0
    ref_net = 0.0
    companies_updated = set()
    items_summary: List[Dict[str, Any]] = []
    errors: List[str] = []

    imap = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], timeout=25)
    try:
        imap.login(cfg["email"], cfg["password"])
        status_sel, _ = imap.select(cfg["folder"], readonly=not cfg["mark_seen"])
        if status_sel != "OK":
            raise RuntimeError(f"Unable to select IMAP folder '{cfg['folder']}'")

        criteria = f'(SINCE "{since_str}")' if include_seen else f'(UNSEEN SINCE "{since_str}")'
        typ, data = imap.uid("SEARCH", None, criteria)
        if typ != "OK":
            raise RuntimeError(f"IMAP search failed: {typ}")

        raw_uids = (data[0] or b"").split()
        target_uids = raw_uids[-max_emails:] if len(raw_uids) > max_emails else raw_uids

        for uid_bytes in target_uids:
            emails_scanned += 1
            typ_f, msg_data = imap.uid("FETCH", uid_bytes, "(RFC822)")
            if typ_f != "OK" or not msg_data:
                continue

            raw_email = None
            for part in msg_data:
                if isinstance(part, tuple) and len(part) > 1:
                    raw_email = part[1]
                    break
            if not raw_email:
                continue

            msg = email.message_from_bytes(raw_email)
            subject = _decode_mime_text(msg.get("Subject"))
            sender = _decode_mime_text(msg.get("From"))
            msg_id_hdr = _decode_mime_text(msg.get("Message-ID"))

            email_had_error = False
            email_touched_mtr = False

            for part in msg.walk():
                if part.get_content_maintype() == "multipart":
                    continue
                fname_raw = part.get_filename()
                if not fname_raw:
                    continue
                fname = _decode_mime_text(fname_raw)
                payload_bytes = part.get_payload(decode=True)
                if not payload_bytes:
                    continue

                expanded = _expand_attachment(fname, payload_bytes)
                if not expanded:
                    files_skipped_non_mtr += 1
                    continue

                for inner_name, inner_bytes in expanded:
                    file_hash = hashlib.sha256(inner_bytes).hexdigest()
                    if not force and file_hash in existing_hashes:
                        files_skipped_duplicate += 1
                        email_touched_mtr = True
                        continue

                    try:
                        df = _load_mtr_dataframe(file_bytes=inner_bytes)
                    except Exception:
                        files_skipped_non_mtr += 1
                        continue

                    if not _looks_like_amazon_mtr_or_orders(df):
                        files_skipped_non_mtr += 1
                        continue

                    email_touched_mtr = True
                    target_co = _detect_company_hint(subject, sender, inner_name, df)

                    try:
                        res = ingest_amazon_mtr(
                            file_bytes=inner_bytes,
                            target_company_id=target_co,
                            sync_inventory=cfg["sync_inventory"],
                            user_id=user_id,
                            filename=inner_name,
                        )
                        files_processed += 1
                        existing_hashes.add(file_hash)

                        rows_p = int(res.get("total_rows_parsed") or 0)
                        upd = int(res.get("records_updated") or 0)
                        ins = int(res.get("records_inserted") or 0)
                        sh_c = int((res.get("shipments") or {}).get("count") or 0)
                        sh_n = float((res.get("shipments") or {}).get("net_amount") or 0.0)
                        rf_c = int((res.get("refunds") or {}).get("count") or 0)
                        rf_n = float((res.get("refunds") or {}).get("net_amount") or 0.0)
                        det_cos = res.get("companies_detected") or [target_co]

                        total_rows_parsed += rows_p
                        records_updated += upd
                        records_inserted += ins
                        ship_count += sh_c
                        ship_net += sh_n
                        ref_count += rf_c
                        ref_net += rf_n
                        for c_id in det_cos:
                            companies_updated.add(int(c_id))

                        audit_co_id = int(det_cos[0]) if det_cos else target_co
                        db.add(AuditLog(
                            company_id=audit_co_id,
                            entity_type=_AUDIT_ENTITY_TYPE,
                            entity_id=int(uid_bytes.decode("ascii", errors="ignore") or 0) if uid_bytes.isdigit() else 0,
                            event_type="SUCCESS",
                            message=file_hash,
                            metadata_payload={
                                "filename": inner_name,
                                "subject": subject[:200],
                                "sender": sender[:150],
                                "message_id": msg_id_hdr[:200],
                                "companies_detected": [int(c) for c in det_cos],
                                "total_rows_parsed": rows_p,
                                "records_updated": upd,
                                "records_inserted": ins,
                                "shipments_count": sh_c,
                                "refunds_count": rf_c,
                                "date_from": res.get("date_from"),
                                "date_to": res.get("date_to"),
                            },
                        ))
                        db.commit()

                        items_summary.append({
                            "filename": inner_name,
                            "subject": subject,
                            "companies_detected": [int(c) for c in det_cos],
                            "total_rows_parsed": rows_p,
                            "records_updated": upd,
                            "records_inserted": ins,
                            "date_from": res.get("date_from"),
                            "date_to": res.get("date_to"),
                        })
                    except Exception as ing_err:
                        db.rollback()
                        email_had_error = True
                        err_txt = f"{inner_name}: {ing_err}"
                        logger.error(f"Email MTR ingest failed for {err_txt}", exc_info=True)
                        errors.append(err_txt)

            if cfg["mark_seen"] and email_touched_mtr and not email_had_error:
                try:
                    imap.uid("STORE", uid_bytes, "+FLAGS", "(\\Seen)")
                except Exception as flag_err:
                    logger.warning(f"Failed marking email UID {uid_bytes} seen: {flag_err}")
    finally:
        try:
            imap.logout()
        except Exception:
            pass

    return {
        "configured": True,
        "emails_scanned": emails_scanned,
        "files_processed": files_processed,
        "files_skipped_duplicate": files_skipped_duplicate,
        "files_skipped_non_mtr": files_skipped_non_mtr,
        "total_rows_parsed": total_rows_parsed,
        "records_updated": records_updated,
        "records_inserted": records_inserted,
        "companies_updated": sorted(companies_updated),
        "shipments": {"count": ship_count, "net_amount": round(ship_net, 2)},
        "refunds": {"count": ref_count, "net_amount": round(ref_net, 2)},
        "items": items_summary,
        "errors": errors,
    }
