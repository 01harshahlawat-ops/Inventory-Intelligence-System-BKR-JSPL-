"""
Create BKR's three Chandigarh warehouses mirroring JSPL's 24/9, Plot 150, and Plot 185
using BKR's existing company naming convention ('B K RAMAN AND CO ...') and linked to
BKR's Chandigarh State Hub (hub_id = 13, BKR_CHD).

Uses raw psycopg2 + psycopg2.extras.execute_values per AGENTS.md.
Run without --apply for dry-run; pass --apply to commit.
"""
import argparse
import os
import psycopg2
from psycopg2.extras import execute_values
from dotenv import load_dotenv

BKR_COMPANY_ID = 2
BKR_CHD_HUB_ID = 13

TARGET_WAREHOUSES = [
    (
        BKR_COMPANY_ID,
        BKR_CHD_HUB_ID,
        "B K RAMAN AND CO - 24/9",
        "CHD-24/9",
        "CENTRAL",
        "ACTIVE",
        "Plot no 24/9, Phase-2, Industrial and Business Park, Chandigarh 160002.",
    ),
    (
        BKR_COMPANY_ID,
        BKR_CHD_HUB_ID,
        "B K RAMAN AND CO - Plot 150",
        "CHD - 150",
        "CENTRAL",
        "ACTIVE",
        "Plot no 150, Industrial & Business Park-2, Chandigarh-160002",
    ),
    (
        BKR_COMPANY_ID,
        BKR_CHD_HUB_ID,
        "B K RAMAN AND CO - Plot 185",
        "CHD - 185",
        "CENTRAL",
        "ACTIVE",
        "Plot no 185, Phase-2, Industrial and Business Park, Chandigarh 160002.",
    ),
]


def main():
    parser = argparse.ArgumentParser(description="Create BKR Chandigarh 24/9, Plot 150, Plot 185 warehouses")
    parser.add_argument("--apply", action="store_true", help="Commit inserts to PostgreSQL")
    args = parser.parse_args()

    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL not set in environment or backend/.env")

    conn = psycopg2.connect(db_url)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, code, name FROM warehouses WHERE company_id = %s ORDER BY id", (BKR_COMPANY_ID,))
            existing = cur.fetchall()
            existing_codes = {(r[1] or "").strip().upper() for r in existing}
            print("Existing BKR warehouses:", existing)

            to_insert = [row for row in TARGET_WAREHOUSES if row[3].strip().upper() not in existing_codes]
            print(f"Warehouses to insert ({len(to_insert)}):")
            for r in to_insert:
                print(f"  code={r[3]!r} name={r[2]!r} type={r[4]} hub_id={r[1]}")

            if not args.apply or not to_insert:
                conn.rollback()
                if not to_insert:
                    print("All 3 warehouses already exist for BKR.")
                else:
                    print("Dry-run complete. Re-run with --apply to commit.")
                return

            execute_values(
                cur,
                """
                INSERT INTO warehouses (
                    company_id, hub_id, name, code, warehouse_type, status, address, created_at, updated_at
                ) VALUES %s
                ON CONFLICT (company_id, code) DO NOTHING
                """,
                to_insert,
                template="(%s::int, %s::int, %s, %s, %s::warehousetype, %s::warehousestatus, %s, NOW(), NOW())",
            )
            conn.commit()
            print(f"Committed: inserted {len(to_insert)} BKR Chandigarh warehouses.")

            cur.execute("SELECT id, code, name, warehouse_type, status, hub_id FROM warehouses WHERE company_id = %s ORDER BY id", (BKR_COMPANY_ID,))
            for row in cur.fetchall():
                print(" ", row)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
