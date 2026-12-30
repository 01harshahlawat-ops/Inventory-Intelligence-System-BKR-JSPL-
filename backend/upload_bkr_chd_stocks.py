#!/usr/bin/env python3
"""
Upload physical count stock sheets into BKR Chandigarh warehouses:
- warehouse_id=43 (CHD-24/9): B K RAMAN AND CO - 24/9
- warehouse_id=44 (CHD - 150): B K RAMAN AND CO - Plot 150

Rules:
- Raw psycopg2 + psycopg2.extras.execute_values for bulk updates.
- Strict SKU variant isolation (AGENTS.md).
- Repeated SKU entries within a workbook keep the last row (latest date, then latest row) as final.
- Ambiguous (multiple active SKUs for a GARDENA item code) and unmatched rows are skipped cleanly.
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import psycopg2
from psycopg2.extras import execute_values
from dotenv import load_dotenv

COMPANY_ID = 2  # BKR
REFERENCE_ID = "BKR_CHD_STOCK_2026_12_30"
OP_PREFIX = "BKR_CHD_UPLOAD_20261230"

WORKBOOKS = [
    {
        "warehouse_id": 43,
        "code": "CHD-24/9",
        "label": "B K RAMAN AND CO - 24/9",
        "xlsx_path": "/Users/harshahlawat/.gemini/antigravity/brain/d247ab24-ed3f-44f6-936a-9d5c40d0c0be/.user_uploaded/media_1798616936620_8f9bbc6b.xlsx",
    },
    {
        "warehouse_id": 44,
        "code": "CHD - 150",
        "label": "B K RAMAN AND CO - Plot 150",
        "xlsx_path": "/Users/harshahlawat/.gemini/antigravity/brain/d247ab24-ed3f-44f6-936a-9d5c40d0c0be/.user_uploaded/media_1798616936620_5d40b327.xlsx",
    },
]

SKU_RE = re.compile(r"\b[A-Za-z]{2}\d{4}[0-9A-Za-z\-]*\b")


def clean_str(val: Any) -> str:
    if val is None or pd.isna(val):
        return ""
    s = str(val).strip()
    return "" if s.lower() in ("nan", "none", "null") else s


def parse_sheet_date(val: str) -> datetime:
    cleaned = clean_str(val)
    if not cleaned:
        return datetime(2026, 11, 30, 12, 0, 0)
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%d %b %y",
        "%d %b %Y",
        "%d-%b-%y",
        "%d-%b-%Y",
        "%d/%m/%Y",
        "%d-%m-%Y",
    ):
        try:
            d = datetime.strptime(cleaned, fmt).date()
            return datetime(d.year, d.month, d.day, 12, 0, 0)
        except ValueError:
            continue
    return datetime(2026, 11, 30, 12, 0, 0)


def parse_qty(raw_qty: str) -> Optional[int]:
    if not raw_qty:
        return None
    try:
        f = float(raw_qty)
        return int(round(f)) if f >= 0 else None
    except ValueError:
        return None


def parse_sheet_df(xl: pd.ExcelFile, sheet_name: str) -> pd.DataFrame:
    df0 = xl.parse(sheet_name, header=None, dtype=str)
    hdr_idx = 0
    for i in range(min(5, len(df0))):
        vals = [clean_str(x).upper() for x in df0.iloc[i].tolist()]
        if "BRAND" in vals or "QUANTITY" in vals or "SKU" in vals:
            hdr_idx = i
            break
    return xl.parse(sheet_name, header=hdr_idx, dtype=str)


def parse_workbook(xlsx_path: str, active_prods: list, all_sku_map: dict):
    xl = pd.ExcelFile(xlsx_path)
    entries_by_sku: Dict[str, List[Dict[str, Any]]] = {}
    ambiguous: List[Dict[str, Any]] = []
    unmatched: List[Dict[str, Any]] = []
    seq = 0

    for sh in xl.sheet_names:
        df = parse_sheet_df(xl, sh)
        for idx, row in df.iterrows():
            seq += 1
            brand = clean_str(row.get("BRAND")) if "BRAND" in df.columns else ""
            raw_sku = clean_str(row.get("SKU")) if "SKU" in df.columns else ""
            item_code = clean_str(row.get("ITEM CODE")) if "ITEM CODE" in df.columns else ""
            raw_qty = clean_str(row.get("QUANTITY")) if "QUANTITY" in df.columns else ""
            raw_date = clean_str(row.get("DATE")) if "DATE" in df.columns else ""

            if not (brand or raw_sku or item_code or raw_qty):
                continue

            qty_val = parse_qty(raw_qty)
            if qty_val is None:
                unmatched.append({"sheet": sh, "row": idx + 2, "key": raw_sku or item_code, "qty": raw_qty, "reason": "non_numeric_qty"})
                continue

            matched_prod = None
            cand = raw_sku.upper()
            if cand and cand in all_sku_map:
                matched_prod = all_sku_map[cand]
            elif raw_sku:
                m = SKU_RE.search(raw_sku)
                if m and m.group(0).upper() in all_sku_map:
                    matched_prod = all_sku_map[m.group(0).upper()]

            if not matched_prod and item_code:
                code = re.sub(r"\.0$", "", item_code)
                part_pat = re.compile(rf"(?<!\d)0*{re.escape(code)}(?:-\d+)?(?!\d)", re.IGNORECASE)
                hits = []
                for prod in active_prods:
                    _, sku, name, b, bc, _st = prod
                    stripped_name = re.sub(r"^\s*[A-Za-z]{2}\d{4}[0-9A-Za-z\-]*\s+", "", name or "")
                    if part_pat.search(bc or "") or part_pat.search(stripped_name):
                        if sh.upper() == "GARDENA":
                            if "GARDENA" in (b or "").upper() or "GARDENA" in (name or "").upper():
                                hits.append(prod)
                        else:
                            hits.append(prod)
                if len(hits) == 1:
                    matched_prod = hits[0]
                elif len(hits) > 1:
                    ambiguous.append({"sheet": sh, "row": idx + 2, "code": code, "qty": qty_val, "candidates": [h[1] for h in hits]})
                    continue

            if not matched_prod:
                unmatched.append({"sheet": sh, "row": idx + 2, "key": raw_sku or item_code, "qty": raw_qty, "reason": "no_bkr_sku"})
                continue

            count_dt = parse_sheet_date(raw_date)
            sku = matched_prod[1]
            entries_by_sku.setdefault(sku, []).append({
                "prod": matched_prod,
                "sheet": sh,
                "row": idx + 2,
                "seq": seq,
                "qty": qty_val,
                "raw_date": raw_date,
                "count_dt": count_dt,
                "sheet_key": raw_sku or item_code,
            })

    # Apply last row (latest date, then latest row order) rule
    final_items = []
    replaced_count = 0
    for sku, occs in sorted(entries_by_sku.items()):
        winner = max(occs, key=lambda o: (o["count_dt"], o["seq"]))
        superseded = [o for o in occs if o["seq"] != winner["seq"]]
        if superseded:
            replaced_count += len(superseded)
        final_items.append((winner, superseded))

    return final_items, ambiguous, unmatched, replaced_count


def main(execute: bool = False):
    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        print("ERROR: DATABASE_URL missing")
        sys.exit(1)

    conn = None
    for attempt in range(1, 4):
        try:
            conn = psycopg2.connect(db_url, connect_timeout=20)
            break
        except psycopg2.OperationalError as e:
            print(f"[RETRY {attempt}/3] DB connect error: {e}")
            if attempt == 3:
                raise
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, company_id, code, name FROM warehouses WHERE id IN (43, 44) ORDER BY id;"
        )
        wh_rows = {r[0]: r for r in cur.fetchall()}
        for cfg in WORKBOOKS:
            if cfg["warehouse_id"] not in wh_rows or wh_rows[cfg["warehouse_id"]][1] != COMPANY_ID:
                raise RuntimeError(f"Warehouse {cfg['warehouse_id']} not owned by BKR ({COMPANY_ID})")

        cur.execute(
            "SELECT id, sku, name, brand, barcode, status FROM products WHERE company_id = %s ORDER BY sku;",
            (COMPANY_ID,),
        )
        bkr_prods = cur.fetchall()
        active_prods = [p for p in bkr_prods if (p[5] or "Active").lower() == "active"]
        all_sku_map = {p[1].strip().upper(): p for p in bkr_prods if p[1]}

        cur.execute(
            "SELECT id, warehouse_id, product_id, current_qty, reserved_qty FROM inventory WHERE company_id = %s AND warehouse_id IN (43, 44);",
            (COMPANY_ID,),
        )
        existing_inv = {(r[1], r[2]): r for r in cur.fetchall()}

        cur.execute(
            "SELECT operation_id FROM inventory_movements WHERE company_id = %s AND operation_id LIKE %s;",
            (COMPANY_ID, f"{OP_PREFIX}:%"),
        )
        existing_ops = {r[0] for r in cur.fetchall()}

        all_updates = []
        all_inserts = []
        all_movements = []
        all_audits = []

        for cfg in WORKBOOKS:
            wh_id = cfg["warehouse_id"]
            final_items, ambiguous, unmatched, replaced_count = parse_workbook(cfg["xlsx_path"], active_prods, all_sku_map)

            total_qty = sum(w["qty"] for w, _ in final_items)
            print(f"\n=== {cfg['label']} ({cfg['code']}, wh_id={wh_id}) ===")
            print(
                f"Unique matched SKUs: {len(final_items)} | Total qty (last-row wins): {total_qty} | "
                f"Replaced earlier duplicate rows: {replaced_count} | "
                f"Skipped ambiguous: {len(ambiguous)} | Skipped unmatched: {len(unmatched)}"
            )

            applied_wh = 0
            for winner, superseded in final_items:
                prod_id, sku = winner["prod"][0], winner["prod"][1]
                op_id = f"{OP_PREFIX}:WH{wh_id}:{sku}"
                if op_id in existing_ops:
                    continue

                inv_row = existing_inv.get((wh_id, prod_id))
                qty_before = inv_row[3] if inv_row else 0
                reserved_qty = (inv_row[4] or 0) if inv_row else 0
                qty_after = winner["qty"]
                qty_changed = qty_after - qty_before
                avail_after = qty_after - reserved_qty

                if inv_row:
                    all_updates.append((qty_after, avail_after, inv_row[0]))
                else:
                    all_inserts.append((COMPANY_ID, prod_id, wh_id, qty_after, reserved_qty, avail_after, 1))

                meta: Dict[str, Any] = {
                    "event_type": "REPLACE",
                    "sheet": winner["sheet"],
                    "sheet_key": winner["sheet_key"],
                    "source_row": winner["row"],
                    "count_date": winner["count_dt"].strftime("%Y-%m-%d"),
                }
                if superseded:
                    sup_desc = ", ".join(
                        f"{s['qty']} ({s['sheet']} row {s['row']} on {s['count_dt'].strftime('%Y-%m-%d')})"
                        for s in superseded
                    )
                    meta["superseded_rows"] = sup_desc
                    meta["notes"] = f"Last row/latest date final: {qty_after} replaced {sup_desc}"

                all_movements.append((
                    COMPANY_ID,
                    prod_id,
                    wh_id,
                    qty_before,
                    qty_changed,
                    qty_after,
                    "Stock_Count_Upload",
                    REFERENCE_ID,
                    op_id,
                    None,
                    json.dumps(meta),
                    winner["count_dt"],
                ))
                applied_wh += 1

            if applied_wh > 0:
                all_audits.append((
                    COMPANY_ID,
                    "WAREHOUSE",
                    wh_id,
                    "STOCK_SHEET_UPLOAD",
                    f"Uploaded count stock for {cfg['label']}: {applied_wh} SKUs, {total_qty} units (last row wins; skipped {len(ambiguous)} ambiguous, {len(unmatched)} unmatched).",
                    json.dumps({
                        "warehouse_id": wh_id,
                        "warehouse_code": cfg["code"],
                        "matched_skus": applied_wh,
                        "matched_qty": total_qty,
                        "replaced_duplicates": replaced_count,
                        "skipped_ambiguous": len(ambiguous),
                        "skipped_unmatched": len(unmatched),
                    }),
                ))

        print(
            f"\nSummary: {len(all_updates)} updates, {len(all_inserts)} inserts, "
            f"{len(all_movements)} movement logs, {len(all_audits)} audit logs."
        )
        if not execute:
            print("[DRY-RUN] Not committed. Re-run with --execute.")
            return

        if all_updates:
            execute_values(
                cur,
                """
                UPDATE inventory AS i
                SET current_qty = v.current_qty,
                    available_qty = v.available_qty,
                    last_updated = NOW()
                FROM (VALUES %s) AS v(current_qty, available_qty, id)
                WHERE i.id = v.id;
                """,
                all_updates,
            )

        if all_inserts:
            execute_values(
                cur,
                """
                INSERT INTO inventory (company_id, product_id, warehouse_id, current_qty, reserved_qty, available_qty, version_id, last_updated)
                VALUES %s;
                """,
                all_inserts,
                template="(%s, %s, %s, %s, %s, %s, %s, NOW())",
            )

        if all_movements:
            execute_values(
                cur,
                """
                INSERT INTO inventory_movements (
                    company_id, product_id, warehouse_id, qty_before, qty_changed, qty_after,
                    source, reference_id, operation_id, user_id, metadata_payload, timestamp
                ) VALUES %s;
                """,
                all_movements,
                template="(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::json, %s)",
            )

        if all_audits:
            execute_values(
                cur,
                """
                INSERT INTO audit_logs (
                    company_id, entity_type, entity_id, event_type, message, metadata_payload, created_at
                ) VALUES %s;
                """,
                all_audits,
                template="(%s, %s, %s, %s, %s, %s::json, NOW())",
            )

        conn.commit()
        print("[COMMITTED] BKR Chandigarh warehouse stocks updated cleanly.")

        cur.execute(
            """
            SELECT w.id, w.code, w.name, COUNT(i.id) AS skus, COALESCE(SUM(i.current_qty), 0) AS total_units
            FROM warehouses w
            LEFT JOIN inventory i ON i.warehouse_id = w.id
            WHERE w.company_id = %s AND w.id IN (43, 44)
            GROUP BY w.id
            ORDER BY w.id;
            """,
            (COMPANY_ID,),
        )
        print("\nVerified Live DB State:")
        for r in cur.fetchall():
            print(" ", r)

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Upload BKR 24/9 & 150 stock sheets (last-row wins).")
    parser.add_argument("--execute", action="store_true", help="Commit stock updates to DB.")
    args = parser.parse_args()
    main(execute=args.execute)
