"""
Dry-run / Apply script to revert un-acknowledged duplicate inventory additions in JSPL (company_id = 3).

Root cause identified:
  Between Nov 13 and Dec 10, 2026, editing 11 BKR -> JSPL inter-company StockTransfer invoices
  triggered `warehouse_changed = True` in `pos.py` without reversing prior JSPL receipts, causing
  `INVOICE_EDIT` (+qty) to be added multiple times into JSPL FCs (`VSHB`, `MAA4`, `BOM5`, `BLR4`,
  `AMD2`, `LKO1`) for the same invoice while BKR `SaleItem` quantities remained single-counted.
  (`GST-657` was already reconciled on 2026-12-10 via `INVENTORY_RECONCILIATION` -89.)

Invariant verified per (BKR -> JSPL invoice, destination warehouse, SKU):
  JSPL_actual = SUM(FC_DISPATCH_IN + INVOICE_EDIT + INVENTORY_RECONCILIATION + INVOICE_EDIT_WH_REVERSAL)
  Expected    = BKR SaleItem.quantity (excluding SERVICE CHARGE)
  Excess      = JSPL_actual - Expected

Uses raw psycopg2 + psycopg2.extras.execute_values per AGENTS.md.
Run without --apply for dry-run preview; pass --apply to commit changes.
"""
import argparse
import json
import os
import uuid
import psycopg2
from psycopg2.extras import execute_values
from dotenv import load_dotenv

TARGET_INVOICES = [
    "GST-592",
    "GST-625",
    "GST-626",
    "GST-628",
    "GST-636",
    "GST-637",
    "GST-639",
    "GST-640",
    "GST-643",
    "GST-652",
    "GST-660",
]


def compute_jspl_excess_items(cur):
    """Return per-(invoice, warehouse, product) excess list and aggregated per-(wh, product) revert totals."""
    cur.execute("""
        SELECT DISTINCT s.id, s.invoice_number, st.id, st.transfer_number
        FROM stock_transfers st
        JOIN sales s ON s.id = st.invoice_id
        WHERE st.to_company_id = 3
          AND s.company_id = 2
          AND s.invoice_number = ANY(%s)
        ORDER BY s.id
    """, (TARGET_INVOICES,))
    doc_rows = cur.fetchall()

    cur.execute("SELECT invoice_id, dispatch_number FROM fc_dispatches WHERE invoice_id IS NOT NULL")
    disp_by_sale = {}
    for inv_id, d_no in cur.fetchall():
        disp_by_sale.setdefault(inv_id, []).append(d_no)

    cur.execute("""
        SELECT im.reference_id, w.id, w.code, im.product_id, UPPER(p.sku), im.source, SUM(im.qty_changed)
        FROM inventory_movements im
        JOIN warehouses w ON w.id = im.warehouse_id
        JOIN products p ON p.id = im.product_id
        WHERE im.company_id = 3
          AND im.source IN ('FC_DISPATCH_IN', 'INVOICE_EDIT', 'INVENTORY_RECONCILIATION', 'INVOICE_EDIT_WH_REVERSAL')
        GROUP BY im.reference_id, w.id, w.code, im.product_id, UPPER(p.sku), im.source
    """)
    mv_by_ref = {}
    for ref, wh_id, wh_code, pid, sku, src, qsum in cur.fetchall():
        mv_by_ref.setdefault(ref, []).append((wh_id, wh_code, pid, sku, src, int(qsum)))

    doc_excess = []
    agg_by_wh_pid = {}

    for s_id, inv_no, st_id, trf_no in doc_rows:
        cur.execute("""
            SELECT UPPER(COALESCE(si.sku, p.sku)), SUM(si.quantity)
            FROM sale_items si
            LEFT JOIN products p ON p.id = si.product_id
            WHERE si.sale_id = %s
            GROUP BY 1
        """, (s_id,))
        sale_map = {k: int(round(float(v or 0))) for k, v in cur.fetchall() if k and k != "SERVICE CHARGE"}

        refs = [r for r in ([inv_no, trf_no] + disp_by_sale.get(s_id, [])) if r]
        jspl_act = {}
        wh_pid_for_sku = {}
        for ref in refs:
            for wh_id, wh_code, pid, sku, src, qsum in mv_by_ref.get(ref, []):
                jspl_act[sku] = jspl_act.get(sku, 0) + qsum
                wh_pid_for_sku[sku] = (wh_id, wh_code, pid)

        for sku in sorted(set(sale_map) | set(jspl_act)):
            exp_qty = sale_map.get(sku, 0)
            act_qty = jspl_act.get(sku, 0)
            excess = act_qty - exp_qty
            if excess > 0:
                wh_id, wh_code, pid = wh_pid_for_sku[sku]
                doc_excess.append({
                    "invoice_number": inv_no,
                    "warehouse_id": wh_id,
                    "warehouse_code": wh_code,
                    "product_id": pid,
                    "sku": sku,
                    "expected_qty": exp_qty,
                    "actual_qty": act_qty,
                    "excess_qty": excess,
                })
                key = (wh_id, wh_code, pid, sku)
                ent = agg_by_wh_pid.setdefault(key, {"excess": 0, "refs": []})
                ent["excess"] += excess
                ent["refs"].append(f"{inv_no}(+{excess})")

    return doc_excess, agg_by_wh_pid


def main():
    parser = argparse.ArgumentParser(description="Revert un-acknowledged JSPL duplicate INVOICE_EDIT additions")
    parser.add_argument("--apply", action="store_true", help="Commit inventory reverts to PostgreSQL")
    args = parser.parse_args()

    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL not found in environment/.env")

    conn = psycopg2.connect(db_url)
    try:
        cur = conn.cursor()
        doc_excess, agg_by_wh_pid = compute_jspl_excess_items(cur)

        if not doc_excess:
            print("No un-acknowledged duplicate INVOICE_EDIT excess found in JSPL (company_id = 3). Nothing to do.")
            return

        wh_pid_pairs = [(k[0], k[2]) for k in agg_by_wh_pid]
        cur.execute("""
            SELECT i.id, i.warehouse_id, i.product_id, i.current_qty, COALESCE(i.reserved_qty, 0), i.available_qty, i.version_id
            FROM inventory i
            JOIN (VALUES %s) AS v(wh_id, pid) ON i.warehouse_id = v.wh_id AND i.product_id = v.pid
            WHERE i.company_id = 3
            FOR UPDATE OF i
        """ % ",".join(f"({w},{p})" for w, p in wh_pid_pairs))
        inv_map = {
            (r[1], r[2]): {
                "id": r[0],
                "current_qty": int(r[3] or 0),
                "reserved_qty": int(r[4] or 0),
                "available_qty": int(r[5] or 0),
                "version_id": int(r[6] or 1),
            }
            for r in cur.fetchall()
        }

        print(f"=== JSPL DUPLICATE ADDITIONS DRY-RUN ({len(doc_excess)} doc-sku lines, {len(agg_by_wh_pid)} unique (wh, sku) rows) ===")
        by_wh_totals = {}
        neg_after = []
        for (wh_id, wh_code, pid, sku), info in sorted(agg_by_wh_pid.items(), key=lambda x: (x[0][1], x[0][3])):
            inv = inv_map.get((wh_id, pid))
            cur_qty = inv["current_qty"] if inv else 0
            after_qty = cur_qty - info["excess"]
            by_wh_totals[wh_code] = by_wh_totals.get(wh_code, 0) + info["excess"]
            if after_qty < 0:
                neg_after.append((wh_code, sku, cur_qty, info["excess"], after_qty, info["refs"]))
            print(f"  wh={wh_code:5s} sku={sku:10s} cur={cur_qty:4d} revert=-{info['excess']:4d} -> after={after_qty:4d} | {','.join(info['refs'])}")

        print(f"\nTotals by warehouse: {by_wh_totals} | GRAND TOTAL REVERT = -{sum(by_wh_totals.values())} units")
        print(f"SKUs becoming negative after revert ({len(neg_after)}):")
        for r in neg_after:
            print(f"  [NEG] wh={r[0]:5s} sku={r[1]:10s} cur={r[2]} revert=-{r[3]} -> after={r[4]} ({','.join(r[5])})")

        if not args.apply:
            conn.rollback()
            print("\nDry-run complete. No database changes applied. Re-run with --apply to commit.")
            return

        # Build bulk updates for `inventory` and sequential ledger movements per (wh, pid)
        inv_updates = []
        running_qty = {}
        for (wh_id, wh_code, pid, sku), info in agg_by_wh_pid.items():
            inv = inv_map.get((wh_id, pid))
            if not inv:
                raise RuntimeError(f"Missing inventory row for JSPL wh={wh_id} ({wh_code}), pid={pid} ({sku})")
            new_cur = inv["current_qty"] - info["excess"]
            new_avail = new_cur - inv["reserved_qty"]
            inv_updates.append((inv["id"], new_cur, new_avail, inv["version_id"] + 1))
            running_qty[(wh_id, pid)] = inv["current_qty"]

        movement_rows = []
        for item in doc_excess:
            wh_id = item["warehouse_id"]
            pid = item["product_id"]
            qty_before = running_qty[(wh_id, pid)]
            qty_changed = -item["excess_qty"]
            qty_after = qty_before + qty_changed
            running_qty[(wh_id, pid)] = qty_after

            inv_no = item["invoice_number"]
            op_id = f"REVERT_DUP_EDIT_{inv_no}_{item['warehouse_code']}_{item['sku']}_{uuid.uuid4().hex[:6]}"
            meta = json.dumps({
                "operation_id": op_id,
                "reason": "Revert un-acknowledged duplicate INVOICE_EDIT additions",
                "expected_sale_qty": item["expected_qty"],
                "prior_jspl_qty": item["actual_qty"],
                "reverted_qty": item["excess_qty"],
            })
            movement_rows.append((
                3,                      # company_id = JSPL
                pid,
                wh_id,
                qty_before,
                qty_changed,
                qty_after,
                "INVENTORY_RECONCILIATION",
                inv_no,
                op_id,
                meta,
            ))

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
                source, reference_id, operation_id, metadata_payload, timestamp
            ) VALUES %s
            """,
            movement_rows,
            template="(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW())",
        )

        execute_values(
            cur,
            """
            INSERT INTO audit_logs (
                company_id, entity_type, entity_id, event_type, message, metadata_payload, created_at
            ) VALUES %s
            """,
            [(
                3,
                "Inventory",
                0,
                "INVENTORY_RECONCILIATION",
                f"Reverted {sum(by_wh_totals.values())} duplicate INVOICE_EDIT units across {len(agg_by_wh_pid)} JSPL warehouse/SKU rows",
                json.dumps({"by_warehouse": by_wh_totals, "invoices": TARGET_INVOICES, "doc_lines": len(doc_excess)}),
            )],
            template="(%s, %s, %s, %s, %s, %s::jsonb, NOW())",
        )

        conn.commit()
        print(f"\nCOMMITTED: Updated {len(inv_updates)} inventory rows, inserted {len(movement_rows)} inventory_movements, logged 1 audit entry.")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
