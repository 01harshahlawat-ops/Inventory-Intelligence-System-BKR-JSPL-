from datetime import datetime
import argparse
import csv
import json
import os
import re
import sys
import psycopg2
from psycopg2.extras import execute_values
from dotenv import load_dotenv

COMPANY_ID = 3  # JSPL
REFERENCE_ID = "CHD_STOCK_SHEET_2026_12_25"
OP_PREFIX = "STOCK_UPLOAD_20261225"

WAREHOUSE_SHEETS = [
    {
        "warehouse_id": 40,
        "code": "CHD-24/9",
        "label": "CHD-24/9 (GARDENA)",
        "match_mode": "gardena_item_code",
        "csv_path": "/Users/harshahlawat/.gemini/antigravity/brain/d247ab24-ed3f-44f6-936a-9d5c40d0c0be/.user_uploaded/media_1798193893824_06ac766d.csv",
    },
    {
        "warehouse_id": 41,
        "code": "CHD - 150",
        "label": "CHD - 150 (GORILLA)",
        "match_mode": "exact_sku",
        "csv_path": "/Users/harshahlawat/.gemini/antigravity/brain/d247ab24-ed3f-44f6-936a-9d5c40d0c0be/.user_uploaded/media_1798193893824_835b0676.csv",
    },
    {
        "warehouse_id": 42,
        "code": "CHD - 185",
        "label": "CHD - 185 (GORILLA)",
        "match_mode": "exact_sku",
        "csv_path": "/Users/harshahlawat/.gemini/antigravity/brain/d247ab24-ed3f-44f6-936a-9d5c40d0c0be/.user_uploaded/media_1798193893824_194f86a3.csv",
    },
]


def parse_sheet_date(date_str: str) -> datetime:
    """Parse sheet count date strings like '10 Nov 26' -> datetime at noon IST (06:30 UTC)."""
    cleaned = (date_str or "").strip()
    if not cleaned:
        return datetime.utcnow()
    for fmt in ("%d %b %y", "%d %b %Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            d = datetime.strptime(cleaned, fmt).date()
            return datetime(d.year, d.month, d.day, 12, 0, 0)
        except ValueError:
            continue
    return datetime.utcnow()


def load_csv_aggregated(csv_path: str, match_mode: str):
    """Parse CSV, strip strings, and aggregate duplicate keys within the same sheet."""
    agg = {}
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row_num, row in enumerate(reader, 2):
            sku_col = (row.get("SKU") or "").strip().upper()
            item_code = (row.get("ITEM CODE") or "").strip().upper()
            qty_raw = (row.get("QUANTITY") or "0").strip()
            qty = int(float(qty_raw)) if qty_raw else 0
            count_dt = parse_sheet_date(row.get("DATE") or "")
            key = sku_col if (match_mode == "exact_sku" or sku_col) else item_code
            if not key:
                continue
            if key not in agg:
                agg[key] = {
                    "key": key,
                    "sku_col": sku_col,
                    "item_code": item_code,
                    "qty": 0,
                    "rows": [],
                    "count_dt": count_dt,
                }
            agg[key]["qty"] += qty
            agg[key]["rows"].append((row_num, qty))
            if count_dt > agg[key]["count_dt"]:
                agg[key]["count_dt"] = count_dt
    return agg


def resolve_matches(agg: dict, match_mode: str, jspl_products: list, other_products: list):
    """Resolve sheet keys strictly 1-to-1 to existing JSPL products; isolate ambiguous and unmapped keys."""
    by_sku = {(p[1] or "").strip().upper(): p for p in jspl_products}

    exact = []
    ambiguous = []
    unmapped = []

    for key, info in sorted(agg.items()):
        if match_mode == "exact_sku":
            if key in by_sku:
                exact.append((key, info["qty"], by_sku[key], info["rows"], info["count_dt"]))
            else:
                bkr_hits = [
                    p for p in other_products
                    if (p[1] or "").strip().upper() == key
                    or (p[1] or "").strip().upper().startswith(key + "-")
                    or ("ELMER" in key and "ELMER" in (p[3] or "").upper())
                ]
                unmapped.append((key, info["qty"], info["rows"], bkr_hits))
        else:
            pat = re.compile(r"(?<![A-Za-z0-9])[G0]?" + re.escape(key) + r"(?![A-Za-z0-9])", re.IGNORECASE)
            matches = [
                p for p in jspl_products
                if (p[3] and pat.search(p[3])) or (p[2] and pat.search(str(p[2])))
            ]
            unique = {p[1]: p for p in matches}
            if len(unique) == 1:
                exact.append((key, info["qty"], list(unique.values())[0], info["rows"], info["count_dt"]))
            elif len(unique) > 1:
                ambiguous.append((key, info["qty"], list(unique.values()), info["rows"]))
            else:
                bkr_hits = [
                    p for p in other_products
                    if (p[3] and pat.search(p[3])) or (p[2] and pat.search(str(p[2])))
                ]
                unmapped.append((key, info["qty"], info["rows"], bkr_hits))

    return exact, ambiguous, unmapped


def main(execute: bool = False, backdate_existing: bool = False):
    load_dotenv("backend/.env")
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        print("ERROR: DATABASE_URL not found in backend/.env")
        sys.exit(1)

    conn = psycopg2.connect(db_url)
    cur = conn.cursor()

    try:
        # Verify warehouses exist & belong to JSPL (company_id = 3)
        cur.execute(
            "SELECT id, company_id, code, name, status FROM warehouses WHERE id IN (40, 41, 42) ORDER BY id;"
        )
        wh_rows = {r[0]: r for r in cur.fetchall()}
        for cfg in WAREHOUSE_SHEETS:
            wh_id = cfg["warehouse_id"]
            if wh_id not in wh_rows or wh_rows[wh_id][1] != COMPANY_ID:
                raise ValueError(f"Warehouse {wh_id} ({cfg['code']}) missing or not owned by company_id={COMPANY_ID}")

        # Fetch JSPL and BKR products
        cur.execute("SELECT id, sku, barcode, name, brand FROM products WHERE company_id = %s ORDER BY sku;", (COMPANY_ID,))
        jspl_products = cur.fetchall()
        cur.execute("SELECT id, sku, barcode, name, brand FROM products WHERE company_id != %s ORDER BY sku;", (COMPANY_ID,))
        other_products = cur.fetchall()

        # Fetch existing inventory rows for WH 40, 41, 42
        cur.execute(
            """
            SELECT id, warehouse_id, product_id, current_qty, reserved_qty, available_qty
            FROM inventory
            WHERE company_id = %s AND warehouse_id IN (40, 41, 42);
            """,
            (COMPANY_ID,),
        )
        existing_inv = {(r[1], r[2]): r for r in cur.fetchall()}

        # Fetch existing idempotency operation_ids
        cur.execute(
            "SELECT operation_id FROM inventory_movements WHERE company_id = %s AND operation_id LIKE %s;",
            (COMPANY_ID, f"{OP_PREFIX}:%"),
        )
        existing_ops = {r[0] for r in cur.fetchall()}

        all_updates = []
        all_inserts = []
        all_movements = []
        all_audits = []
        backdate_updates = []

        for cfg in WAREHOUSE_SHEETS:
            wh_id = cfg["warehouse_id"]
            agg = load_csv_aggregated(cfg["csv_path"], cfg["match_mode"])
            exact, ambiguous, unmapped = resolve_matches(agg, cfg["match_mode"], jspl_products, other_products)

            # Ensure no two distinct keys in the same sheet point to same SKU
            seen_skus = set()
            for key, qty, prod, _, _dt in exact:
                if prod[1] in seen_skus:
                    raise ValueError(f"Collision in {cfg['code']}: SKU {prod[1]} matched multiple sheet keys")
                seen_skus.add(prod[1])

            sheet_qty_matched = sum(qty for _, qty, _, _, _dt in exact)
            print(f"\n=== {cfg['label']} (warehouse_id={wh_id}) ===")
            print(f"Matched 1-to-1: {len(exact)} SKUs | Qty: {sheet_qty_matched}")
            print(f"Ambiguous (skipped): {len(ambiguous)} | Qty: {sum(x[1] for x in ambiguous)}")
            print(f"Unmapped (skipped):  {len(unmapped)} | Qty: {sum(x[1] for x in unmapped)}")

            if ambiguous:
                print("  Ambiguous details:")
                for key, qty, cands, _ in ambiguous:
                    print(f"    {key} (qty={qty}) -> {[(c[1], c[3]) for c in cands]}")

            if unmapped:
                print("  Unmapped details:")
                for key, qty, _, bkr_hits in unmapped:
                    print(f"    {key} (qty={qty}) | BKR candidates: {[(b[1], b[3]) for b in bkr_hits]}")

            wh_applied = 0
            for key, qty, prod, src_rows, count_dt in exact:
                prod_id, sku, _, _, _ = prod
                op_id = f"{OP_PREFIX}:WH{wh_id}:{sku}"
                if op_id in existing_ops:
                    if backdate_existing:
                        backdate_updates.append((count_dt, op_id))
                    else:
                        print(f"  [SKIP ALREADY APPLIED] {op_id}")
                    continue

                inv_row = existing_inv.get((wh_id, prod_id))
                qty_before = inv_row[3] if inv_row else 0
                reserved_qty = (inv_row[4] or 0) if inv_row else 0
                # SET stock to counted sheet quantity (REPLACE semantics)
                qty_after = qty
                qty_changed = qty_after - qty_before
                avail_after = qty_after - reserved_qty

                if inv_row:
                    all_updates.append((qty_after, avail_after, inv_row[0]))
                else:
                    all_inserts.append((COMPANY_ID, prod_id, wh_id, qty_after, reserved_qty, avail_after, 1))

                meta = {
                    "event_type": "REPLACE",
                    "sheet_key": key,
                    "source_rows": [r[0] for r in src_rows],
                    "count_date": count_dt.strftime("%Y-%m-%d"),
                }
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
                    count_dt,
                ))
                wh_applied += 1

            if wh_applied > 0:
                all_audits.append((
                    COMPANY_ID,
                    "WAREHOUSE",
                    wh_id,
                    "STOCK_SHEET_UPLOAD",
                    f"Uploaded physical count stock for {cfg['label']}: {wh_applied} SKUs, {sheet_qty_matched} units (skipped {len(ambiguous)} ambiguous, {len(unmapped)} unmapped).",
                    json.dumps({
                        "warehouse_id": wh_id,
                        "warehouse_code": cfg["code"],
                        "matched_skus": wh_applied,
                        "matched_qty": sheet_qty_matched,
                        "skipped_ambiguous": len(ambiguous),
                        "skipped_unmapped": len(unmapped),
                    }),
                ))

        print("\n" + "=" * 72)
        print(
            f"Summary: {len(all_updates)} inventory UPDATEs, {len(all_inserts)} inventory INSERTs, "
            f"{len(all_movements)} movement logs, {len(backdate_updates)} backdate timestamp UPDATEs, {len(all_audits)} audit logs."
        )

        if not execute:
            print("[DRY-RUN] No database changes committed. Re-run with --execute to apply.")
            return

        if backdate_updates:
            execute_values(
                cur,
                """
                UPDATE inventory_movements AS im
                SET timestamp = v.ts
                FROM (VALUES %s) AS v(ts, op_id)
                WHERE im.company_id = %s AND im.operation_id = v.op_id;
                """ % ("%s", COMPANY_ID),
                backdate_updates,
            )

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
                [(c, p, w, cq, rq, aq, ver) for c, p, w, cq, rq, aq, ver in all_inserts],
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
        print("[COMMITTED] Successfully updated stock across all 3 warehouses.")

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Upload CHD 24/9, 150, 185 stock count CSVs into JSPL warehouses.")
    parser.add_argument("--execute", action="store_true", help="Commit changes to the database (default is dry-run).")
    parser.add_argument("--backdate-existing", action="store_true", help="Update existing Stock_Count_Upload movement timestamps to sheet DATE.")
    args = parser.parse_args()
    main(execute=args.execute, backdate_existing=args.backdate_existing)
