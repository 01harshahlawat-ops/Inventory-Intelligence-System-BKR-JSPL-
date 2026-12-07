import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import psycopg2
from dotenv import dotenv_values
from psycopg2.extras import execute_values
from sqlalchemy.orm import Session

from app.models.schema import AuditLog
from app.services.audit_log_service import AuditLogService
from app.services.halte_reconciliation_service import get_halte_db_url

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ENV_PATH = os.path.join(BASE_DIR, ".env")


def _get_erp_db_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url and os.path.exists(ENV_PATH):
        url = dotenv_values(ENV_PATH).get("DATABASE_URL")
    if not url:
        raise ValueError("DATABASE_URL is not configured.")
    return url.replace("postgresql+psycopg2://", "postgresql://", 1)


def _norm_sku(val: Optional[str]) -> str:
    return " ".join((val or "").strip().upper().split())


class HalteInventorySyncService:
    """
    Cross-checks and aligns JSPL warehouse inventory against HalteDB (`inventory` table)
    using raw psycopg2 + execute_values for high-performance bulk execution.
    Strict SKU variant isolation (AGENTS.md): never silently merges variant suffixes.
    """

    @staticmethod
    def _compute_stock_diff(company_id: int = 3) -> Dict[str, Any]:
        halte_url = get_halte_db_url()
        if not halte_url:
            raise ValueError("HALTE_DB_URL is not configured.")
        erp_url = _get_erp_db_url()

        hconn = psycopg2.connect(halte_url)
        try:
            hcur = hconn.cursor()
            hcur.execute("""
                SELECT sku, fulfillment_center_id, fulfillable_quantity, last_updated
                FROM inventory
                WHERE condition = 'SELLABLE'
                  AND UPPER(TRIM(fulfillment_center_id)) <> 'INBOUND';
            """)
            halte_rows = hcur.fetchall()
            hcur.close()
        finally:
            hconn.close()

        econn = psycopg2.connect(erp_url)
        try:
            ecur = econn.cursor()
            ecur.execute(
                "SELECT id, UPPER(TRIM(code)), name FROM warehouses WHERE company_id = %s AND status = 'ACTIVE';",
                (company_id,),
            )
            wh_by_code = {}
            wh_by_id = {}
            for wid, code, name in ecur.fetchall():
                if code:
                    wh_by_code[code] = (wid, name)
                    wh_by_id[wid] = (code, name)

            ecur.execute("SELECT id, sku, name FROM products WHERE company_id = %s;", (company_id,))
            prod_by_norm = {}
            prod_by_id = {}
            for pid, sku, pname in ecur.fetchall():
                norm = _norm_sku(sku)
                if norm:
                    prod_by_norm[norm] = (pid, sku, pname or "")
                    prod_by_id[pid] = (sku, pname or "")

            ecur.execute(
                "SELECT product_id, warehouse_id, current_qty, reserved_qty FROM inventory WHERE company_id = %s;",
                (company_id,),
            )
            erp_inv = {(pid, wid): (int(cq or 0), int(rq or 0)) for pid, wid, cq, rq in ecur.fetchall()}
            ecur.close()
        finally:
            econn.close()

        halte_pair_qty: Dict[tuple, int] = {}
        matched_wh_ids = set()
        unmatched_skus: Dict[str, int] = {}
        unmatched_fcs = set()
        latest_halte_ts = None

        for raw_sku, raw_fc, qty, lu in halte_rows:
            if lu and (latest_halte_ts is None or lu > latest_halte_ts):
                latest_halte_ts = lu
            fc_clean = (raw_fc or "").strip().upper()
            if fc_clean not in wh_by_code:
                unmatched_fcs.add(fc_clean)
                continue
            wid, _ = wh_by_code[fc_clean]
            matched_wh_ids.add(wid)

            norm_s = _norm_sku(raw_sku)
            if norm_s not in prod_by_norm:
                q_int = int(qty or 0)
                if q_int > 0:
                    unmatched_skus[raw_sku] = unmatched_skus.get(raw_sku, 0) + q_int
                continue
            pid, _, _ = prod_by_norm[norm_s]
            halte_pair_qty[(pid, wid)] = halte_pair_qty.get((pid, wid), 0) + int(qty or 0)

        # Include all (pid, wid) pairs present in HalteDB OR present in ERP inside Halte-tracked warehouses
        all_pairs = set(halte_pair_qty.keys()) | {
            (pid, wid) for (pid, wid) in erp_inv.keys() if wid in matched_wh_ids
        }

        changes: List[Dict[str, Any]] = []
        wh_totals: Dict[int, Dict[str, Any]] = {}
        for wid in sorted(matched_wh_ids):
            code, wname = wh_by_id[wid]
            wh_totals[wid] = {
                "warehouse_id": wid,
                "warehouse_code": code,
                "warehouse_name": wname,
                "erp_qty": 0,
                "halte_qty": 0,
                "matched_skus": 0,
                "mismatched_skus": 0,
            }

        unchanged_count = 0
        for pid, wid in sorted(all_pairs):
            hq = int(halte_pair_qty.get((pid, wid), 0))
            eq, erp_res = erp_inv.get((pid, wid), (0, 0))
            existed_in_erp = (pid, wid) in erp_inv
            sku_str, prod_name = prod_by_id.get(pid, ("", ""))
            wcode, wname = wh_by_id.get(wid, ("", ""))

            wt = wh_totals[wid]
            wt["erp_qty"] += eq
            wt["halte_qty"] += hq
            wt["matched_skus"] += 1

            if hq != eq:
                wt["mismatched_skus"] += 1
                changes.append({
                    "product_id": pid,
                    "sku": sku_str,
                    "product_name": prod_name,
                    "warehouse_id": wid,
                    "warehouse_code": wcode,
                    "warehouse_name": wname,
                    "erp_qty": eq,
                    "halte_qty": hq,
                    "delta": hq - eq,
                    "reserved_qty": erp_res,
                    "existed_in_erp": existed_in_erp,
                })
            else:
                unchanged_count += 1

        warehouse_summary = sorted(wh_totals.values(), key=lambda x: x["warehouse_code"])
        total_erp_qty = sum(w["erp_qty"] for w in warehouse_summary)
        total_halte_qty = sum(w["halte_qty"] for w in warehouse_summary)
        unmatched_list = [{"sku": s, "halte_qty": q} for s, q in sorted(unmatched_skus.items(), key=lambda kv: (-kv[1], kv[0]))]

        return {
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "halte_last_updated": latest_halte_ts.isoformat() if latest_halte_ts else None,
            "company_id": company_id,
            "warehouses_checked": len(warehouse_summary),
            "total_cells_checked": len(all_pairs),
            "unchanged_cells": unchanged_count,
            "mismatch_count": len(changes),
            "total_erp_qty": total_erp_qty,
            "total_halte_qty": total_halte_qty,
            "unmatched_positive_skus_count": len(unmatched_list),
            "unmatched_positive_skus": unmatched_list,
            "unmatched_fcs": sorted(unmatched_fcs),
            "warehouse_summary": warehouse_summary,
            "mismatches": changes,
        }

    @staticmethod
    def compare_warehouse_stock(company_id: int = 3) -> Dict[str, Any]:
        diff = HalteInventorySyncService._compute_stock_diff(company_id=company_id)
        return {
            **diff,
            "mismatches": diff["mismatches"][:200],
            "total_mismatches_truncated": len(diff["mismatches"]) > 200,
        }

    @staticmethod
    def align_warehouse_stock(
        company_id: int = 3,
        dry_run: bool = False,
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        diff = HalteInventorySyncService._compute_stock_diff(company_id=company_id)
        changes = diff["mismatches"]

        if dry_run or not changes:
            return {
                "dry_run": dry_run,
                "aligned": False if dry_run else True,
                "updated_count": sum(1 for c in changes if c["existed_in_erp"]),
                "inserted_count": sum(1 for c in changes if not c["existed_in_erp"]),
                "unchanged_count": diff["unchanged_cells"],
                "mismatch_count": len(changes),
                "total_erp_qty_before": diff["total_erp_qty"],
                "total_halte_qty": diff["total_halte_qty"],
                "unmatched_positive_skus_count": diff["unmatched_positive_skus_count"],
                "unmatched_positive_skus": diff["unmatched_positive_skus"],
                "warehouse_summary": diff["warehouse_summary"],
                "sample_changes": changes[:100],
            }

        erp_url = _get_erp_db_url()
        now = datetime.utcnow()
        ref_id = f"HALTE-ALIGN-{now.strftime('%Y%m%d%H%M%S')}"
        batch_uid = uuid.uuid4().hex[:8]

        inv_payload = [
            (
                company_id,
                c["product_id"],
                c["warehouse_id"],
                c["halte_qty"],
                c["reserved_qty"],
                c["halte_qty"] - c["reserved_qty"],
                1,
                now,
            )
            for c in changes
        ]

        mov_payload = [
            (
                company_id,
                now,
                c["product_id"],
                c["warehouse_id"],
                c["erp_qty"],
                c["delta"],
                c["halte_qty"],
                "HalteDB Sync",
                ref_id,
                f"HALTE_ALIGN_{batch_uid}_{c['product_id']}_{c['warehouse_id']}",
                user_id,
                json.dumps({"event_type": "REPLACE", "warehouse_code": c["warehouse_code"], "sku": c["sku"]}),
            )
            for c in changes
        ]

        econn = psycopg2.connect(erp_url)
        try:
            ecur = econn.cursor()
            upsert_inv_sql = """
                INSERT INTO inventory (
                    company_id, product_id, warehouse_id,
                    current_qty, reserved_qty, available_qty,
                    version_id, last_updated
                ) VALUES %s
                ON CONFLICT (company_id, product_id, warehouse_id)
                DO UPDATE SET
                    current_qty = EXCLUDED.current_qty,
                    available_qty = EXCLUDED.current_qty - COALESCE(inventory.reserved_qty, 0),
                    version_id = inventory.version_id + 1,
                    last_updated = EXCLUDED.last_updated;
            """
            for i in range(0, len(inv_payload), 1000):
                execute_values(ecur, upsert_inv_sql, inv_payload[i:i + 1000], page_size=1000)

            insert_mov_sql = """
                INSERT INTO inventory_movements (
                    company_id, timestamp, product_id, warehouse_id,
                    qty_before, qty_changed, qty_after,
                    source, reference_id, operation_id, user_id, metadata_payload
                ) VALUES %s
                ON CONFLICT (operation_id) DO NOTHING;
            """
            for i in range(0, len(mov_payload), 1000):
                execute_values(ecur, insert_mov_sql, mov_payload[i:i + 1000], page_size=1000)

            ecur.execute(
                """
                INSERT INTO audit_logs (company_id, entity_type, entity_id, event_type, message, metadata_payload, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s);
                """,
                (
                    company_id,
                    "Inventory",
                    0,
                    "HALTE_STOCK_ALIGN",
                    f"Aligned {len(changes)} JSPL warehouse inventory records with HalteDB ({ref_id})",
                    json.dumps({
                        "reference_id": ref_id,
                        "updated_count": sum(1 for c in changes if c["existed_in_erp"]),
                        "inserted_count": sum(1 for c in changes if not c["existed_in_erp"]),
                        "total_erp_qty_before": diff["total_erp_qty"],
                        "total_halte_qty": diff["total_halte_qty"],
                        "unmatched_positive_skus_count": diff["unmatched_positive_skus_count"],
                    }),
                    now,
                ),
            )
            econn.commit()
            ecur.close()
        except Exception:
            econn.rollback()
            raise
        finally:
            econn.close()

        return {
            "dry_run": False,
            "aligned": True,
            "reference_id": ref_id,
            "updated_count": sum(1 for c in changes if c["existed_in_erp"]),
            "inserted_count": sum(1 for c in changes if not c["existed_in_erp"]),
            "unchanged_count": diff["unchanged_cells"],
            "mismatch_count": len(changes),
            "total_erp_qty_before": diff["total_erp_qty"],
            "total_halte_qty_after": diff["total_halte_qty"],
            "unmatched_positive_skus_count": diff["unmatched_positive_skus_count"],
            "unmatched_positive_skus": diff["unmatched_positive_skus"],
            "warehouse_summary": diff["warehouse_summary"],
        }


def run_daily_halte_stock_crosscheck(db: Session, company_id: int = 3) -> Dict[str, Any]:
    """
    Scheduled daily evening job (8:00 PM IST):
    Cross-checks JSPL warehouse inventory against HalteDB without automatically mutating stock,
    and logs the audit snapshot for evening verification.
    """
    if not get_halte_db_url():
        logger.info("HALTE_DB_URL not set; skipping daily HalteDB stock cross-check.")
        return {"skipped": True}

    res = HalteInventorySyncService.compare_warehouse_stock(company_id=company_id)
    AuditLogService.log(
        db,
        company_id=company_id,
        entity_type="Inventory",
        entity_id=0,
        event_type="HALTE_STOCK_CROSSCHECK",
        message=(
            f"Daily evening HalteDB stock cross-check: {res['mismatch_count']} mismatches across "
            f"{res['warehouses_checked']} warehouses (ERP={res['total_erp_qty']}, HalteDB={res['total_halte_qty']})."
        ),
        metadata={
            "checked_at": res["checked_at"],
            "halte_last_updated": res["halte_last_updated"],
            "warehouses_checked": res["warehouses_checked"],
            "total_cells_checked": res["total_cells_checked"],
            "mismatch_count": res["mismatch_count"],
            "total_erp_qty": res["total_erp_qty"],
            "total_halte_qty": res["total_halte_qty"],
            "unmatched_positive_skus_count": res["unmatched_positive_skus_count"],
            "warehouse_summary": res["warehouse_summary"],
            "sample_mismatches": res["mismatches"][:50],
        },
    )
    db.commit()
    return {
        "warehouses_checked": res["warehouses_checked"],
        "mismatch_count": res["mismatch_count"],
        "total_erp_qty": res["total_erp_qty"],
        "total_halte_qty": res["total_halte_qty"],
        "unmatched_positive_skus_count": res["unmatched_positive_skus_count"],
    }


def get_latest_stock_crosscheck(db: Session, company_id: int = 3) -> Optional[Dict[str, Any]]:
    row = (
        db.query(AuditLog)
        .filter(AuditLog.company_id == company_id, AuditLog.event_type == "HALTE_STOCK_CROSSCHECK")
        .order_by(AuditLog.created_at.desc())
        .first()
    )
    if not row:
        return None
    meta = dict(row.metadata_payload or {})
    meta["log_timestamp"] = row.created_at.isoformat() if row.created_at else None
    meta["message"] = row.message
    return meta
