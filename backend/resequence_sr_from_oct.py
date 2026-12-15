"""Resequence all Completed Offline + Website sales returns from Oct 1, 2026 starting at SR-20."""
import argparse
import os
import uuid
from datetime import datetime
from pathlib import Path
import psycopg2
from psycopg2.extras import execute_values
from dotenv import load_dotenv


def get_conn():
    env_path = Path(__file__).resolve().parent / ".env"
    if env_path.exists():
        load_dotenv(env_path)
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is not set")
    return psycopg2.connect(db_url.replace("postgresql+psycopg2://", "postgresql://", 1))


def main():
    parser = argparse.ArgumentParser(description="Resequence Oct 1+ Offline & Website sales returns starting at SR-20.")
    parser.add_argument("--apply", action="store_true", help="Apply updates to the database.")
    parser.add_argument("--start", type=int, default=20, help="Starting SR sequence number (default: 20).")
    args = parser.parse_args()

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, company_id, return_number, return_type, status,
                       COALESCE(return_date, created_at) AS eff_dt,
                       customer_name, sale_id, grand_total
                FROM sales_returns
                WHERE status = 'Completed'
                  AND UPPER(COALESCE(return_type, '')) NOT LIKE '%%AMAZON%%'
                  AND UPPER(COALESCE(return_type, '')) NOT LIKE '%%GGSR%%'
                  AND COALESCE(return_date, created_at) >= %s
                ORDER BY company_id ASC, COALESCE(return_date, created_at) ASC, id ASC
                """,
                (datetime(2026, 10, 1),),
            )
            rows = cur.fetchall()

        if not rows:
            print("No Completed Offline/Website sales returns found from 2026-10-01 onwards.")
            return

        by_company = {}
        for row in rows:
            by_company.setdefault(row[1], []).append(row)

        temp_updates = []
        final_updates = []
        movement_updates = []
        seq_max_by_company = {}

        for comp_id, comp_rows in by_company.items():
            num = args.start
            print(f"\n=== Company {comp_id} Dry-Run Plan ({len(comp_rows)} returns, starting SR-{args.start}) ===")
            for rid, _cid, old_no, rtype, status, eff_dt, cust, sale_id, total in comp_rows:
                new_no = f"SR-{num}"
                num += 1
                print(
                    f"  ID={rid} | {old_no} -> {new_no} | Type={rtype} | Date={eff_dt.strftime('%d/%m/%Y')} "
                    f"| Customer={cust or f'Sale#{sale_id}'} | Total={round(float(total or 0), 2)}"
                )
                if old_no != new_no:
                    temp_no = f"TMP-SR-{rid}-{uuid.uuid4().hex[:6]}"
                    temp_updates.append((rid, temp_no))
                    final_updates.append((rid, new_no))
                    if old_no:
                        movement_updates.append((comp_id, old_no, new_no))
            seq_max_by_company[comp_id] = num - 1

        if not args.apply:
            print("\nDry-run complete. Re-run with --apply to commit changes.")
            return

        with conn.cursor() as cur:
            if temp_updates:
                execute_values(
                    cur,
                    "UPDATE sales_returns AS sr SET return_number = v.rn FROM (VALUES %s) AS v(id, rn) WHERE sr.id = v.id",
                    temp_updates,
                )
                execute_values(
                    cur,
                    "UPDATE sales_returns AS sr SET return_number = v.rn FROM (VALUES %s) AS v(id, rn) WHERE sr.id = v.id",
                    final_updates,
                )
            if movement_updates:
                execute_values(
                    cur,
                    """
                    UPDATE inventory_movements AS im
                    SET reference_id = v.new_no
                    FROM (VALUES %s) AS v(company_id, old_no, new_no)
                    WHERE im.company_id = v.company_id
                      AND im.source = 'Customer Return'
                      AND im.reference_id = v.old_no
                    """,
                    movement_updates,
                )

            seq_rows = [(cid, "RETURN", "SR", max_no) for cid, max_no in seq_max_by_company.items()]
            execute_values(
                cur,
                """
                UPDATE document_sequences AS ds
                SET last_number = v.last_no
                FROM (VALUES %s) AS v(company_id, doc_type, prefix, last_no)
                WHERE ds.company_id = v.company_id
                  AND ds.document_type = v.doc_type::documenttypeenum
                  AND ds.prefix = v.prefix
                """,
                seq_rows,
            )

        conn.commit()
        print(
            f"\nCommitted: {len(final_updates)} sales_returns renumbered, "
            f"{len(movement_updates)} movement refs synced, "
            f"sequences updated={seq_max_by_company}."
        )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
