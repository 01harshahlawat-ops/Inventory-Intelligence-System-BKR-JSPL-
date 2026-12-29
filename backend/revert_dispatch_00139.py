"""
Revert FC dispatch BKR/WHT/CHANDIGARH/26-27/00139 (CA0154 x 1).

Restores:
  - JSPL VSHB Central (warehouse_id=14, product_id=622, SKU CA0154): -1 -> -2 (-1)
  - BKR Central (warehouse_id=39, product_id=82, SKU CA0154): 52 -> 53 (+1)
And marks linked dispatch (289), sale GST-715 (818), delivery challan (265),
and stock transfer TR-ST-F8FE23 (210) as Cancelled.

Uses raw psycopg2 + psycopg2.extras.execute_values per AGENTS.md.
Run without --apply for dry-run; pass --apply to commit.
"""
import argparse
import json
import os
import uuid
import psycopg2
from psycopg2.extras import execute_values
from dotenv import load_dotenv

TARGET_DISPATCH_NUMBER = "BKR/WHT/CHANDIGARH/26-27/00139"


def main():
    parser = argparse.ArgumentParser(description=f"Revert {TARGET_DISPATCH_NUMBER}")
    parser.add_argument("--apply", action="store_true", help="Commit changes to PostgreSQL")
    args = parser.parse_args()

    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL not set in environment or backend/.env")

    conn = psycopg2.connect(db_url)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, company_id, warehouse_id, invoice_id, delivery_challan_id, dispatch_status
                FROM fc_dispatches
                WHERE dispatch_number = %s
                FOR UPDATE
                """,
                (TARGET_DISPATCH_NUMBER,),
            )
            disp = cur.fetchone()
            if not disp:
                raise RuntimeError(f"Dispatch {TARGET_DISPATCH_NUMBER} not found")

            disp_id, bkr_co_id, dest_wh_id, sale_id, challan_id, disp_status = disp
            if disp_status == "Cancelled":
                print(f"Dispatch {TARGET_DISPATCH_NUMBER} (id={disp_id}) is already Cancelled. Nothing to do.")
                conn.rollback()
                return

            cur.execute(
                """
                SELECT im.id, im.company_id, im.product_id, p.sku, im.warehouse_id, w.code, im.qty_changed, im.source
                FROM inventory_movements im
                JOIN products p ON p.id = im.product_id
                JOIN warehouses w ON w.id = im.warehouse_id
                WHERE im.reference_id = %s
                ORDER BY im.id ASC
                """,
                (TARGET_DISPATCH_NUMBER,),
            )
            orig_movs = cur.fetchall()
            if not orig_movs:
                raise RuntimeError(f"No inventory_movements found for reference_id={TARGET_DISPATCH_NUMBER}")

            # Lock and read corresponding inventory rows
            wh_pid_pairs = [(m[4], m[2]) for m in orig_movs]
            cur.execute(
                """
                SELECT id, company_id, warehouse_id, product_id, current_qty, reserved_qty, version_id
                FROM inventory
                WHERE (warehouse_id, product_id) IN %s
                FOR UPDATE
                """,
                (tuple(wh_pid_pairs),),
            )
            inv_map = {(r[2], r[3]): {"id": r[0], "company_id": r[1], "cur": r[4], "res": r[5], "ver": r[6]} for r in cur.fetchall()}

            inv_updates = []
            mov_inserts = []
            for mov_id, co_id, pid, sku, wh_id, wh_code, qty_changed, src in orig_movs:
                inv = inv_map.get((wh_id, pid))
                if not inv:
                    raise RuntimeError(f"Missing inventory row for wh_id={wh_id}, product_id={pid}")
                revert_delta = -int(qty_changed)
                qty_before = inv["cur"]
                qty_after = qty_before + revert_delta
                new_avail = qty_after - inv["res"]
                inv_updates.append((inv["id"], qty_after, new_avail, inv["ver"] + 1))

                op_id = f"REVERT_{TARGET_DISPATCH_NUMBER}_{src}_{sku}_{wh_id}_{uuid.uuid4().hex[:6]}"
                meta = json.dumps({
                    "operation_id": op_id,
                    "reverted_movement_id": mov_id,
                    "reverted_source": src,
                    "dispatch_id": disp_id,
                    "reason": f"User requested revert of {TARGET_DISPATCH_NUMBER}",
                })
                mov_inserts.append((
                    co_id,
                    pid,
                    wh_id,
                    qty_before,
                    revert_delta,
                    qty_after,
                    "FC_DISPATCH_REVERSAL",
                    TARGET_DISPATCH_NUMBER,
                    op_id,
                    meta,
                ))
                print(f"Plan: co={co_id} wh={wh_id}({wh_code}) sku={sku} orig={src}({qty_changed:+d}) | {qty_before} -> {qty_after} ({revert_delta:+d})")

            cur.execute("SELECT id, transfer_number, status FROM stock_transfers WHERE invoice_id = %s FOR UPDATE", (sale_id,))
            st_rows = cur.fetchall()
            print(f"Plan cancel: fc_dispatch={disp_id}, sale={sale_id}, challan={challan_id}, stock_transfers={[r[0] for r in st_rows]}")

            if not args.apply:
                conn.rollback()
                print("Dry-run complete. Re-run with --apply to commit.")
                return

            execute_values(
                cur,
                """
                UPDATE inventory AS i
                SET current_qty = v.new_cur,
                    available_qty = v.new_avail,
                    version_id = v.new_ver,
                    last_updated = NOW()
                FROM (VALUES %s) AS v(id, new_cur, new_avail, new_ver)
                WHERE i.id = v.id
                """,
                inv_updates,
                template="(%s::int, %s::int, %s::int, %s::int)",
            )

            execute_values(
                cur,
                """
                INSERT INTO inventory_movements (
                    company_id, product_id, warehouse_id,
                    qty_before, qty_changed, qty_after,
                    source, reference_id, operation_id, metadata_payload
                ) VALUES %s
                """,
                mov_inserts,
                template="(%s::int, %s::int, %s::int, %s::int, %s::int, %s::int, %s, %s, %s, %s::jsonb)",
            )

            cur.execute(
                "UPDATE fc_dispatches SET dispatch_status = 'Cancelled', updated_at = NOW() WHERE id = %s",
                (disp_id,),
            )
            if sale_id:
                cur.execute("UPDATE sales SET status = 'Cancelled' WHERE id = %s", (sale_id,))
            if challan_id:
                cur.execute("UPDATE delivery_challans SET status = 'Cancelled' WHERE id = %s", (challan_id,))
            if st_rows:
                cur.execute("UPDATE stock_transfers SET status = 'Cancelled' WHERE invoice_id = %s", (sale_id,))

            cur.execute(
                """
                INSERT INTO dispatch_timeline (dispatch_id, step, status, performed_at, remarks)
                VALUES (%s, 'Cancelled', 'Reverted', NOW(), %s)
                """,
                (disp_id, f"Reverted transaction {TARGET_DISPATCH_NUMBER} (CA0154 inventory restored)"),
            )

            conn.commit()
            print(f"Committed revert for {TARGET_DISPATCH_NUMBER}: {len(inv_updates)} inventory rows updated, {len(mov_inserts)} reversal movements logged.")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
