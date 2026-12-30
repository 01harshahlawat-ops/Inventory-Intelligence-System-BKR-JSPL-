import os
import io
import re
import json
from datetime import datetime, timedelta, timezone
import pandas as pd
import psycopg2
from psycopg2.extras import execute_values
from dotenv import dotenv_values
from typing import Dict, Any, Optional, List, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ENV_PATH = os.path.join(BASE_DIR, ".env")
env_config = dotenv_values(ENV_PATH) if os.path.exists(ENV_PATH) else {}


def _get_database_url() -> str:
    url = os.getenv("DATABASE_URL") or env_config.get("DATABASE_URL")
    if not url:
        return "postgresql://postgres:postgres@localhost:5432/transformation_engine"
    return url.replace("postgresql+psycopg2://", "postgresql://", 1)


DATABASE_URL = _get_database_url()


def clean_str(val):
    if pd.isna(val) or val is None:
        return None
    s = str(val).strip()
    return s if s and s.lower() not in ("nan", "none", "null") else None


def clean_int(val, default=1):
    try:
        if pd.isna(val) or val is None:
            return default
        return int(float(val))
    except (ValueError, TypeError):
        return default


def clean_float(val):
    try:
        if pd.isna(val) or val is None:
            return None
        return float(val)
    except (ValueError, TypeError):
        return None


def _to_naive_ist(dt_val: datetime) -> datetime:
    if dt_val.tzinfo is not None:
        dt_val = dt_val.astimezone(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)
    return dt_val.replace(microsecond=0)


def clean_dt(val):
    if pd.isna(val) or val is None:
        return None
    if isinstance(val, pd.Timestamp):
        return _to_naive_ist(val.to_pydatetime())
    if isinstance(val, datetime):
        return _to_naive_ist(val)
    try:
        s = str(val).strip()
        is_iso = bool(re.match(r"^\d{4}-\d{2}-\d{2}", s))
        dt = pd.to_datetime(s, dayfirst=not is_iso)
        if pd.isna(dt):
            return None
        return _to_naive_ist(dt.to_pydatetime())
    except Exception:
        return None


def clean_hsn(val):
    if pd.isna(val) or val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none"):
        return None
    try:
        f = float(s)
        return str(int(f))
    except Exception:
        return s


def deduce_warehouse_id(
    inv_num: Optional[str],
    wh_code_to_id: Dict[str, int],
    default_wh: int = 14,
    mtr_wh_code: Optional[str] = None,
    f_channel: Optional[str] = None,
    company_id: int = 3,
):
    if inv_num:
        inv_str = str(inv_num).strip().upper()
        for code, wh_id in wh_code_to_id.items():
            if inv_str.startswith(f"{code}-"):
                return wh_id
        if inv_str.isdigit() and "VSHB" in wh_code_to_id:
            return wh_code_to_id["VSHB"]
    if mtr_wh_code:
        wcode = str(mtr_wh_code).strip().upper()
        if wcode in wh_code_to_id:
            return wh_code_to_id[wcode]
        if company_id == 2:
            if wcode.startswith("BLR") and "KARNATAKA" in wh_code_to_id:
                return wh_code_to_id["KARNATAKA"]
            if wcode in ("VSHB", "IN") and "BKR_CENTRAL" in wh_code_to_id:
                return wh_code_to_id["BKR_CENTRAL"]
    if f_channel and str(f_channel).strip().upper() in ("MFN", "MERCHANT"):
        if company_id == 3 and "IN" in wh_code_to_id:
            return wh_code_to_id["IN"]
        if company_id == 2 and "BKR_CENTRAL" in wh_code_to_id:
            return wh_code_to_id["BKR_CENTRAL"]
    return default_wh


def map_transaction_status(tx_type):
    if not tx_type:
        return "SHIPPED"
    t = str(tx_type).strip().lower()
    if t in ("shipment", "shipped", "delivered", "completed"):
        return "SHIPPED"
    elif t in ("refund", "return", "returned", "refunded"):
        return "RETURNED"
    elif t in ("cancel", "cancelled", "canceled", "freereplacement"):
        return "CANCELLED"
    elif "unshipped" in t:
        return "UNSHIPPED"
    elif "pending" in t:
        return "PENDING"
    elif "cancel" in t:
        return "CANCELLED"
    elif "return" in t or "refund" in t:
        return "RETURNED"
    elif "shipped" in t or "delivered" in t:
        return "SHIPPED"
    return "SHIPPED"


def _load_mtr_dataframe(
    file_bytes: Optional[bytes] = None,
    file_path: Optional[str] = None,
) -> pd.DataFrame:
    if file_bytes:
        if file_bytes[:2] == b"PK":
            import zipfile
            try:
                with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                    names = zf.namelist()
                    is_ooxml = any(n.startswith("xl/") or n == "[Content_Types].xml" for n in names)
                    if not is_ooxml:
                        dfs = []
                        for member in names:
                            ml = member.lower()
                            if member.endswith("/") or "__MACOSX" in member or os.path.basename(member).startswith("."):
                                continue
                            if ml.endswith((".csv", ".tsv", ".txt", ".xlsx", ".xls")):
                                sub_df = _load_mtr_dataframe(file_bytes=zf.read(member))
                                if sub_df is not None and not sub_df.empty:
                                    dfs.append(sub_df)
                        if dfs:
                            return pd.concat(dfs, ignore_index=True) if len(dfs) > 1 else dfs[0]
            except zipfile.BadZipFile:
                pass
        try:
            return pd.read_excel(io.BytesIO(file_bytes))
        except Exception:
            for enc in ("utf-8-sig", "utf-8", "latin1"):
                try:
                    df = pd.read_csv(io.BytesIO(file_bytes), sep="\t", encoding=enc)
                    if len(df.columns) > 1:
                        return df
                    df = pd.read_csv(io.BytesIO(file_bytes), encoding=enc)
                    if len(df.columns) > 1:
                        return df
                except Exception:
                    continue
            return pd.read_csv(io.BytesIO(file_bytes), sep=None, engine="python")
    elif file_path and os.path.exists(file_path):
        if file_path.lower().endswith(".zip"):
            with open(file_path, "rb") as f:
                return _load_mtr_dataframe(file_bytes=f.read())
        if file_path.endswith(".csv"):
            return pd.read_csv(file_path)
        if file_path.endswith((".tsv", ".txt")):
            return pd.read_csv(file_path, sep="\t")
        return pd.read_excel(file_path)
    else:
        raise ValueError("Either file_bytes or a valid file_path must be provided.")


_ORDER_ID_RE = re.compile(r"(?:^|[^A-Za-z0-9])(\d{3}-\d{7}-\d{7}|S\d{2}-\d{7}-\d{7})(?=$|[^A-Za-z0-9])", re.IGNORECASE)


def _extract_existing_deducted_keys(cur, company_ids: List[int]) -> set:
    """Return {(company_id, product_id, order_id_upper)} for existing Amazon/sales stock deductions."""
    if not company_ids:
        return set()
    cur.execute(
        """
        SELECT company_id, product_id, reference_id, operation_id
        FROM inventory_movements
        WHERE company_id = ANY(%s)
          AND qty_changed < 0
          AND (
              source IN ('Amazon_FBA_Shipment', 'Amazon_MFN_Shipment', 'Amazon_MTR_Shipment', 'WEBSITE_HALTE')
              OR operation_id LIKE 'FBA_DEDUCT_%%'
              OR operation_id LIKE 'MTR_DEDUCT_%%'
          );
        """,
        (list(company_ids),),
    )
    keys = set()
    for cid, pid, ref_id, op_id in cur.fetchall():
        for raw_txt in (ref_id, op_id):
            if not raw_txt:
                continue
            m = _ORDER_ID_RE.search(str(raw_txt))
            if m:
                keys.add((cid, pid, m.group(1).upper()))
    return keys


def _parse_mtr_context(
    df: pd.DataFrame,
    target_company_id: Optional[int] = 3,
    sku_overrides: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Parse an MTR DataFrame against DB warehouses, products (strict variant isolation), and prior deductions."""
    from app.services.amazon_service import AmazonService

    col_lookup = {}
    for c in df.columns:
        norm_c = re.sub(r"[^a-z0-9]+", "", str(c).lstrip("\ufeff").strip().lower())
        if norm_c and norm_c not in col_lookup:
            col_lookup[norm_c] = c

    def _get(row_obj, *aliases):
        for alias in aliases:
            if alias in row_obj:
                return row_obj.get(alias)
            key = re.sub(r"[^a-z0-9]+", "", alias.lower())
            orig_col = col_lookup.get(key)
            if orig_col is not None:
                return row_obj.get(orig_col)
        return None

    is_mtr_file = any(
        k in col_lookup for k in ("transactiontype", "invoicenumber", "creditnoteno", "taxexclusivegross")
    )

    overrides_clean: Dict[str, str] = {}
    if sku_overrides:
        for k, v in sku_overrides.items():
            if k and v:
                overrides_clean[" ".join(str(k).strip().upper().split())] = " ".join(str(v).strip().upper().split())

    conn = psycopg2.connect(_get_database_url(), connect_timeout=20)
    try:
        cur = conn.cursor()

        # Load active warehouses scoped per company
        cur.execute("SELECT id, UPPER(code), name, company_id FROM warehouses WHERE status = 'ACTIVE';")
        wh_by_company: Dict[int, Dict[str, int]] = {}
        wh_meta_by_id: Dict[int, Dict[str, Any]] = {}
        for wid, wcode, wname, wcomp in cur.fetchall():
            if wcode:
                wh_by_company.setdefault(wcomp, {})[wcode] = wid
            wh_meta_by_id[wid] = {"id": wid, "code": wcode or f"WH{wid}", "name": wname or wcode or f"Warehouse {wid}", "company_id": wcomp}

        # Load catalog per company (strict SKU variant matching)
        cur.execute("SELECT id, company_id, sku, name, brand, barcode, default_gst_rate, hsn FROM products;")
        known_skus_by_comp: Dict[int, Dict[str, str]] = {}
        name_to_sku_by_comp: Dict[int, Dict[str, str]] = {}
        prod_id_by_comp_sku: Dict[Tuple[int, str], int] = {}
        prod_meta_by_comp_sku: Dict[Tuple[int, str], Tuple[float, Optional[str]]] = {}
        catalog_by_comp: Dict[int, List[Dict[str, Any]]] = {}
        for pid, pcomp, psku, pname, pbrand, pbarcode, pgst, phsn in cur.fetchall():
            if not psku:
                continue
            sk_u = " ".join(psku.strip().upper().split())
            known_skus_by_comp.setdefault(pcomp, {})[sk_u] = psku.strip()
            prod_id_by_comp_sku[(pcomp, sk_u)] = pid
            prod_meta_by_comp_sku[(pcomp, sk_u)] = (float(pgst) if pgst is not None else 18.0, clean_hsn(phsn))
            if pname:
                name_to_sku_by_comp.setdefault(pcomp, {})[pname.strip().upper()] = psku.strip()
            catalog_by_comp.setdefault(pcomp, []).append({
                "id": pid,
                "sku": psku.strip(),
                "name": pname or psku.strip(),
                "brand": pbrand or "",
                "barcode": pbarcode or "",
            })

        # Preload existing allocations scoped by company_id
        cur.execute("""
            SELECT id, company_id, order_id, sku, amazon_line_item_id, warehouse_id, status, closed, invoice_number
            FROM amazon_live_allocations;
        """)
        existing_records = cur.fetchall()

        db_by_order_sku_status = {}
        db_by_line_item_id = {}
        locked_db_ids = set()
        for row in existing_records:
            rec_id, rec_comp_id, o_id, sku_db, line_id, wid, stat, is_cl, inv_db = row
            o_clean = (o_id or "").strip()
            s_clean = " ".join((sku_db or "").strip().upper().split())
            l_clean = (line_id or "").strip()
            stat_clean = (stat or "").strip().upper()
            if is_cl or (inv_db and str(inv_db).strip()):
                locked_db_ids.add(rec_id)
            if o_clean and s_clean and stat_clean:
                if (rec_comp_id, o_clean, s_clean, stat_clean) not in db_by_order_sku_status:
                    db_by_order_sku_status[(rec_comp_id, o_clean, s_clean, stat_clean)] = rec_id
            if l_clean:
                db_by_line_item_id[l_clean] = (rec_id, stat_clean)

        unified_records: Dict[Tuple[int, str, str], Dict[str, Any]] = {}
        ref_counts: Dict[Tuple[str, str], int] = {}
        cancel_counts: Dict[Tuple[str, str], int] = {}
        repl_counts: Dict[Tuple[str, str], int] = {}
        row_count = 0
        detected_company_ids = set()
        min_dt: Optional[datetime] = None
        max_dt: Optional[datetime] = None
        ship_month_counts: Dict[Tuple[int, int], int] = {}
        unmapped_map: Dict[str, Dict[str, Any]] = {}

        for _, row in df.iterrows():
            order_id = clean_str(_get(row, "Order Id", "order-id", "amazon-order-id"))
            raw_sku = clean_str(_get(row, "Sku", "sku", "Seller Sku", "merchant-sku"))
            if not order_id or not raw_sku:
                continue

            raw_sku_upper = " ".join(raw_sku.upper().split())
            item_desc = clean_str(_get(row, "Item Description", "item-description", "Product Name", "product-name")) or ""

            seller_gstin = (clean_str(_get(row, "Seller Gstin", "seller-gstin")) or "").upper()
            if "AEFPS" in seller_gstin:
                company_id = 2
            elif "AAFCJ" in seller_gstin:
                company_id = 3
            else:
                company_id = target_company_id or 3
            detected_company_ids.add(company_id)

            known_skus = known_skus_by_comp.get(company_id, {})
            name_to_sku = name_to_sku_by_comp.get(company_id, {})

            # Apply cashier SKU override if provided, otherwise strictly normalize preserving variants
            if raw_sku_upper in overrides_clean and overrides_clean[raw_sku_upper] in known_skus:
                canonical_sku = known_skus[overrides_clean[raw_sku_upper]]
            else:
                canonical_sku = AmazonService.normalize_amazon_sku(
                    raw_sku_upper, known_skus, name_to_sku=name_to_sku, title=item_desc
                )

            sku_upper = " ".join((canonical_sku or raw_sku_upper).strip().upper().split())
            mapped_prod_id = prod_id_by_comp_sku.get((company_id, sku_upper))
            prod_gst_pct, prod_hsn = prod_meta_by_comp_sku.get((company_id, sku_upper), (18.0, None))

            raw_line_id = clean_str(_get(row, "Shipment Item Id", "shipment-item-id", "Order Item Id", "order-item-id"))
            if raw_line_id and "." in raw_line_id:
                try:
                    raw_line_id = str(int(float(raw_line_id)))
                except Exception:
                    pass
            inv_num = clean_str(_get(row, "Invoice Number", "invoice-number"))
            if not raw_line_id:
                prefix_tag = "MTR" if is_mtr_file else "ORD"
                raw_line_id = f"{prefix_tag}_{order_id}_{sku_upper}_{inv_num or 'NOINV'}"

            tx_type = clean_str(_get(row, "Transaction Type", "transaction-type"))
            if not tx_type and not is_mtr_file:
                tx_type = clean_str(_get(row, "Order Status", "order-status", "Item Status", "item-status", "Status", "status"))
            status = map_transaction_status(tx_type)
            tx_lower = (tx_type or "").lower()

            if status == "RETURNED":
                cnt = ref_counts.get((order_id, raw_line_id), 0) + 1
                ref_counts[(order_id, raw_line_id)] = cnt
                line_item_id = f"{raw_line_id}_REF_{cnt}" if cnt > 1 else f"{raw_line_id}_REF"
            elif tx_lower == "freereplacement":
                cnt = repl_counts.get((order_id, raw_line_id), 0) + 1
                repl_counts[(order_id, raw_line_id)] = cnt
                line_item_id = f"{raw_line_id}_REPL_{cnt}" if cnt > 1 else f"{raw_line_id}_REPL"
            elif status == "CANCELLED":
                cnt = cancel_counts.get((order_id, raw_line_id), 0) + 1
                cancel_counts[(order_id, raw_line_id)] = cnt
                line_item_id = f"{raw_line_id}_CANCEL_{cnt}" if cnt > 1 else f"{raw_line_id}_CANCEL"
            else:
                line_item_id = raw_line_id

            order_date = clean_dt(_get(row, "Order Date", "order-date", "Purchase Date", "purchase-date"))
            inv_date = clean_dt(_get(row, "Invoice Date", "invoice-date"))
            ship_date = clean_dt(_get(row, "Shipment Date", "shipment-date"))
            if not is_mtr_file:
                last_upd = clean_dt(_get(row, "Last Updated Date", "last-updated-date", "Dispatch Date", "dispatch-date"))
                if not ship_date and status in ("SHIPPED", "RETURNED"):
                    ship_date = last_upd or order_date
                if not inv_date:
                    inv_date = ship_date or order_date
            if not order_date:
                order_date = inv_date or ship_date
            if status == "RETURNED":
                cn_date = clean_dt(_get(row, "Credit Note Date", "credit-note-date"))
                if cn_date:
                    ship_date = cn_date
            if ship_date and status in ("SHIPPED", "RETURNED"):
                ship_month_counts[(ship_date.year, ship_date.month)] = ship_month_counts.get((ship_date.year, ship_date.month), 0) + 1

            for dt_cand in (ship_date, inv_date, order_date):
                if dt_cand:
                    if min_dt is None or dt_cand < min_dt:
                        min_dt = dt_cand
                    if max_dt is None or dt_cand > max_dt:
                        max_dt = dt_cand

            wh_code_to_id = dict(wh_by_company.get(company_id) or {})
            if company_id == 3:
                wh_code_to_id.setdefault("IN", 38)
                wh_code_to_id.setdefault("VSHB", 14)
                default_wh_id = 14
            elif company_id == 2:
                default_wh_id = wh_code_to_id.get("BKR_CENTRAL") or next(iter(wh_code_to_id.values()), 39)
            else:
                default_wh_id = next(iter(wh_code_to_id.values()), 14)

            mtr_wh_code = clean_str(_get(row, "Warehouse Id", "warehouse-id", "Fulfillment Center Id", "fc"))
            f_channel = clean_str(_get(row, "Fulfillment Channel", "fulfillment-channel")) or ""
            warehouse_id = deduce_warehouse_id(
                inv_num,
                wh_code_to_id,
                default_wh=default_wh_id,
                mtr_wh_code=mtr_wh_code,
                f_channel=f_channel,
                company_id=company_id,
            )

            is_mfn = (
                (company_id == 3 and warehouse_id == 38) or
                (company_id == 2 and warehouse_id == wh_code_to_id.get("BKR_CENTRAL") and f_channel.upper() != "AMAZON") or
                (inv_num and inv_num.startswith("IN-")) or
                f_channel.upper() in ("MFN", "MERCHANT")
            )
            amazon_network = "MFN" if is_mfn else "AFN"

            qty = clean_int(
                _get(row, "Quantity", "quantity", "Quantity Purchased", "quantity-purchased", "Shipped Quantity", "quantity-shipped", "Qty"),
                1,
            )
            if status == "CANCELLED":
                gross_amt = 0.0
                tax_amt = 0.0
                net_amt = 0.0
            else:
                gross_amt = clean_float(_get(row, "Tax Exclusive Gross", "tax-exclusive-gross"))
                tax_amt = clean_float(_get(row, "Total Tax Amount", "total-tax-amount"))
                net_amt = clean_float(_get(row, "Invoice Amount", "invoice-amount"))

                if net_amt is None and gross_amt is None and not is_mtr_file:
                    item_price = clean_float(_get(row, "Item Price", "item-price", "Selling Price", "Amount", "Total", "Total Amount", "Grand Total"))
                    ship_price = clean_float(_get(row, "Shipping Price", "shipping-price")) or 0.0
                    item_tax = clean_float(_get(row, "Item Tax", "item-tax", "Tax Amount", "Tax"))
                    ship_tax = clean_float(_get(row, "Shipping Tax", "shipping-tax")) or 0.0
                    if item_price is not None:
                        if item_tax is not None and item_tax > 0:
                            gross_amt = round(item_price + ship_price, 2)
                            tax_amt = round(item_tax + ship_tax, 2)
                            net_amt = round(gross_amt + tax_amt, 2)
                        else:
                            net_amt = round(item_price + ship_price, 2)
                            gross_amt = round(net_amt / (1.0 + (prod_gst_pct / 100.0)), 2) if prod_gst_pct > 0 else net_amt
                            tax_amt = round(net_amt - gross_amt, 2)

                if net_amt is not None and gross_amt is None:
                    gst_pct = prod_gst_pct
                    gst_val = _get(row, "gst_rate", "Gst Rate")
                    if gst_val is not None and pd.notna(gst_val):
                        gst_pct = clean_float(gst_val) or prod_gst_pct
                    gross_amt = round(net_amt / (1.0 + (gst_pct / 100.0)), 2)
                    tax_amt = round(net_amt - gross_amt, 2)

            if not mapped_prod_id and status == "SHIPPED":
                u_entry = unmapped_map.setdefault(raw_sku_upper, {
                    "raw_sku": raw_sku_upper,
                    "rows_count": 0,
                    "total_qty": 0,
                    "sample_order_id": order_id,
                    "description": item_desc[:120] if item_desc else "",
                })
                u_entry["rows_count"] += 1
                u_entry["total_qty"] += abs(qty)

            buyer_name = clean_str(_get(row, "Buyer Name", "buyer-name", "Ship To Name", "Recipient Name"))
            state_name = clean_str(_get(row, "Ship To State", "ship-to-state", "Ship State", "ship-state", "Customer Ship To State"))
            hsn_code = clean_hsn(_get(row, "Hsn/sac", "hsn-sac", "Hsn")) or prod_hsn
            cust_gstin = clean_str(_get(row, "Customer Bill To Gstid", "Customer Ship To Gstid", "Buyer Gstin", "customer-bill-to-gstid"))

            is_closed_rec = bool(is_mtr_file or inv_num)
            item_key = (company_id, order_id, line_item_id)
            unified_records[item_key] = {
                "company_id": company_id,
                "order_id": order_id,
                "line_item_id": line_item_id,
                "raw_line_id": raw_line_id,
                "sku_upper": sku_upper,
                "raw_sku_upper": raw_sku_upper,
                "product_id": mapped_prod_id,
                "warehouse_id": warehouse_id,
                "warehouse_code": (wh_meta_by_id.get(warehouse_id) or {}).get("code") or mtr_wh_code or ("BKR_CENTRAL" if company_id == 2 else "VSHB"),
                "amazon_network": amazon_network,
                "qty": qty,
                "status": status,
                "closed": is_closed_rec,
                "order_date": order_date,
                "inv_num": inv_num,
                "inv_date": inv_date,
                "ship_date": ship_date,
                "gross_amt": gross_amt,
                "tax_amt": tax_amt,
                "net_amt": net_amt,
                "buyer_name": buyer_name,
                "state_name": state_name,
                "hsn_code": hsn_code,
                "cust_gstin": cust_gstin,
            }
            row_count += 1

        existing_deducted_keys = _extract_existing_deducted_keys(cur, list(detected_company_ids or [target_company_id or 3]))

        # Assign MTR period start timestamp onto Cancel rows whose invoice_date is from an earlier month
        # (e.g. Oct-dated Credit Note cancelled in Nov MTR) so MTR report filtering keeps them in their MTR month
        # while the CSV/Excel exporter still emits None for Cancel Shipment Date.
        dominant_ym = max(ship_month_counts.items(), key=lambda kv: kv[1])[0] if ship_month_counts else None
        if dominant_ym:
            period_anchor = datetime(dominant_ym[0], dominant_ym[1], 1, 0, 0, 0)
            for rec in unified_records.values():
                if rec["status"] == "CANCELLED" and not rec["ship_date"] and rec["inv_date"] and rec["inv_date"] < period_anchor:
                    rec["ship_date"] = period_anchor
    finally:
        conn.close()

    return {
        "row_count": row_count,
        "is_mtr_file": is_mtr_file,
        "file_mode": "mtr" if is_mtr_file else "orders_report",
        "detected_company_ids": sorted(detected_company_ids),
        "unified_records": unified_records,
        "db_by_order_sku_status": db_by_order_sku_status,
        "db_by_line_item_id": db_by_line_item_id,
        "locked_db_ids": locked_db_ids,
        "wh_meta_by_id": wh_meta_by_id,
        "existing_deducted_keys": existing_deducted_keys,
        "unmapped_skus": sorted(unmapped_map.values(), key=lambda x: (-x["rows_count"], x["raw_sku"])),
        "products_catalog": catalog_by_comp.get(target_company_id or 3, []),
        "date_from": min_dt.strftime("%Y-%m-%d") if min_dt else None,
        "date_to": max_dt.strftime("%Y-%m-%d") if max_dt else None,
        "dominant_ym": dominant_ym,
    }


def preview_amazon_mtr(
    file_bytes: bytes,
    filename: str = "mtr",
    target_company_id: int = 3,
    sku_overrides: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Read-only Bot preview for an uploaded Amazon MTR file (reports + inventory plan)."""
    df = _load_mtr_dataframe(file_bytes=file_bytes)
    if df is None or df.empty:
        return {
            "filename": filename,
            "total_rows_parsed": 0,
            "date_from": None,
            "date_to": None,
            "shipments": {"count": 0, "quantity": 0, "gross_amount": 0.0, "tax_amount": 0.0, "net_amount": 0.0},
            "refunds": {"count": 0, "quantity": 0, "gross_amount": 0.0, "tax_amount": 0.0, "net_amount": 0.0},
            "cancellations": {"count": 0, "quantity": 0},
            "inventory_plan": {
                "pending_deductions_count": 0,
                "pending_deduction_units": 0,
                "already_reconciled_count": 0,
                "already_reconciled_units": 0,
                "unmapped_sku_shipments_count": 0,
                "refunds_for_inspection_count": 0,
                "by_warehouse": [],
            },
            "unmapped_skus": [],
            "products_catalog": [],
        }

    ctx = _parse_mtr_context(df, target_company_id=target_company_id, sku_overrides=sku_overrides)
    records = list(ctx["unified_records"].values())
    existing_deducted = ctx["existing_deducted_keys"]
    wh_meta = ctx["wh_meta_by_id"]

    shipments = [r for r in records if r["status"] == "SHIPPED"]
    refunds = [r for r in records if r["status"] == "RETURNED"]
    cancels = [r for r in records if r["status"] == "CANCELLED"]

    pending_cnt = 0
    pending_units = 0
    reconciled_cnt = 0
    reconciled_units = 0
    unmapped_ship_cnt = 0
    by_wh: Dict[int, Dict[str, Any]] = {}
    seen_batch_deduct = set()

    for r in shipments:
        wid = r["warehouse_id"]
        w_info = wh_meta.get(wid) or {"code": r["warehouse_code"], "name": r["warehouse_code"]}
        entry = by_wh.setdefault(wid, {
            "warehouse_id": wid,
            "warehouse_code": w_info["code"],
            "warehouse_name": w_info["name"],
            "shipments_count": 0,
            "shipments_qty": 0,
            "pending_deduct_qty": 0,
            "already_deducted_qty": 0,
            "net_amount": 0.0,
        })
        q = abs(int(r["qty"] or 0))
        entry["shipments_count"] += 1
        entry["shipments_qty"] += q
        entry["net_amount"] = round(entry["net_amount"] + float(r["net_amt"] or 0.0), 2)

        pid = r["product_id"]
        if not pid:
            unmapped_ship_cnt += 1
            continue
        dkey = (r["company_id"], pid, r["order_id"].upper())
        if dkey in existing_deducted or dkey in seen_batch_deduct:
            reconciled_cnt += 1
            reconciled_units += q
            entry["already_deducted_qty"] += q
        else:
            seen_batch_deduct.add(dkey)
            pending_cnt += 1
            pending_units += q
            entry["pending_deduct_qty"] += q

    return {
        "filename": filename,
        "file_mode": ctx.get("file_mode", "mtr"),
        "total_rows_parsed": ctx["row_count"],
        "date_from": ctx["date_from"],
        "date_to": ctx["date_to"],
        "shipments": {
            "count": len(shipments),
            "quantity": sum(abs(int(r["qty"] or 0)) for r in shipments),
            "gross_amount": round(sum(float(r["gross_amt"] or 0.0) for r in shipments), 2),
            "tax_amount": round(sum(float(r["tax_amt"] or 0.0) for r in shipments), 2),
            "net_amount": round(sum(float(r["net_amt"] or 0.0) for r in shipments), 2),
        },
        "refunds": {
            "count": len(refunds),
            "quantity": sum(abs(int(r["qty"] or 0)) for r in refunds),
            "gross_amount": round(sum(float(r["gross_amt"] or 0.0) for r in refunds), 2),
            "tax_amount": round(sum(float(r["tax_amt"] or 0.0) for r in refunds), 2),
            "net_amount": round(sum(float(r["net_amt"] or 0.0) for r in refunds), 2),
        },
        "cancellations": {
            "count": len(cancels),
            "quantity": sum(abs(int(r["qty"] or 0)) for r in cancels),
        },
        "inventory_plan": {
            "pending_deductions_count": pending_cnt,
            "pending_deduction_units": pending_units,
            "already_reconciled_count": reconciled_cnt,
            "already_reconciled_units": reconciled_units,
            "unmapped_sku_shipments_count": unmapped_ship_cnt,
            "refunds_for_inspection_count": len(refunds),
            "by_warehouse": sorted(by_wh.values(), key=lambda x: -x["shipments_count"]),
        },
        "unmapped_skus": ctx["unmapped_skus"],
        "products_catalog": ctx["products_catalog"],
    }


def ingest_amazon_mtr(
    file_bytes: Optional[bytes] = None,
    file_path: Optional[str] = None,
    target_company_id: Optional[int] = 3,
    sku_overrides: Optional[Dict[str, str]] = None,
    sync_inventory: bool = False,
    user_id: Optional[int] = None,
    filename: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Ingests an Amazon Merchant Tax Report (MTR) Excel or CSV file.
    Follows AGENTS.md:
    - Raw psycopg2 and execute_values for high-performance single-query batch execution.
    - Strict SKU variant isolation.
    - Full transaction disambiguation (Shipment, Refund, Cancel, FreeReplacement).
    - Optional Bot inventory reconciliation (`sync_inventory=True`) deducting un-reconciled shipments cleanly.
    """
    df = _load_mtr_dataframe(file_bytes=file_bytes, file_path=file_path)

    if df is None or df.empty:
        return {
            "success": True,
            "total_rows_parsed": 0,
            "records_updated": 0,
            "records_inserted": 0,
            "date_from": None,
            "date_to": None,
            "shipments": {"count": 0, "quantity": 0, "gross_amount": 0.0, "tax_amount": 0.0, "net_amount": 0.0},
            "refunds": {"count": 0, "quantity": 0, "gross_amount": 0.0, "tax_amount": 0.0, "net_amount": 0.0},
            "inventory_sync": {"enabled": sync_inventory, "deductions_applied": 0, "units_deducted": 0, "already_reconciled_skipped": 0, "unmapped_skipped": 0},
        }

    ctx = _parse_mtr_context(df, target_company_id=target_company_id, sku_overrides=sku_overrides)
    is_mtr_file = ctx["is_mtr_file"]
    unified_records = ctx["unified_records"]
    db_by_order_sku_status = ctx["db_by_order_sku_status"]
    db_by_line_item_id = ctx["db_by_line_item_id"]
    locked_db_ids = ctx["locked_db_ids"]
    existing_deducted_keys = ctx["existing_deducted_keys"]
    row_count = ctx["row_count"]

    conn = psycopg2.connect(_get_database_url(), connect_timeout=20)
    cur = conn.cursor()

    to_insert = []
    to_update = []
    matched_db_ids = set()

    for item_key, item in unified_records.items():
        order_id = item["order_id"]
        line_item_id = item["line_item_id"]
        raw_line_id = item["raw_line_id"]
        sku_upper = item["sku_upper"]
        item_status = item["status"]

        matched_id = None
        if line_item_id in db_by_line_item_id and db_by_line_item_id[line_item_id][0] not in matched_db_ids:
            matched_id = db_by_line_item_id[line_item_id][0]
        elif (
            item_status == "CANCELLED"
            and raw_line_id in db_by_line_item_id
            and db_by_line_item_id[raw_line_id][1] == "CANCELLED"
            and db_by_line_item_id[raw_line_id][0] not in matched_db_ids
        ):
            matched_id = db_by_line_item_id[raw_line_id][0]
        elif (item["company_id"], order_id, sku_upper, item_status) in db_by_order_sku_status:
            cand_id = db_by_order_sku_status[(item["company_id"], order_id, sku_upper, item_status)]
            if cand_id not in matched_db_ids:
                matched_id = cand_id
        elif item_status == "SHIPPED":
            for cand_st in ("PENDING", "UNSHIPPED"):
                if (item["company_id"], order_id, sku_upper, cand_st) in db_by_order_sku_status:
                    cand_id = db_by_order_sku_status[(item["company_id"], order_id, sku_upper, cand_st)]
                    if cand_id not in matched_db_ids:
                        matched_id = cand_id
                        break

        elif not is_mtr_file and item_status in ("CANCELLED", "RETURNED"):
            for cand_st in ("PENDING", "UNSHIPPED", "SHIPPED"):
                if (item["company_id"], order_id, sku_upper, cand_st) in db_by_order_sku_status:
                    cand_id = db_by_order_sku_status[(item["company_id"], order_id, sku_upper, cand_st)]
                    if cand_id not in matched_db_ids:
                        matched_id = cand_id
                        break

        if matched_id:
            if not is_mtr_file and not item["inv_num"] and matched_id in locked_db_ids:
                matched_db_ids.add(matched_id)
                continue
            matched_db_ids.add(matched_id)
            to_update.append((
                matched_id,
                sku_upper,
                line_item_id,
                item["warehouse_id"],
                item["amazon_network"],
                item["qty"],
                item["qty"],
                item["status"],
                item["closed"],
                item["order_date"],
                item["inv_num"],
                item["inv_date"],
                item["ship_date"],
                item["gross_amt"],
                item["tax_amt"],
                item["net_amt"],
                item["buyer_name"],
                item["state_name"],
                item["hsn_code"],
                item["cust_gstin"]
            ))
        else:
            to_insert.append((
                item["company_id"],
                order_id,
                line_item_id,
                sku_upper,
                item["warehouse_id"],
                item["amazon_network"],
                item["qty"],
                item["qty"],
                item["status"],
                item["closed"],
                item["order_date"],
                item["inv_num"],
                item["inv_date"],
                item["ship_date"],
                item["gross_amt"],
                item["tax_amt"],
                item["net_amt"],
                item["buyer_name"],
                item["state_name"],
                item["hsn_code"],
                item["cust_gstin"]
            ))

    # Execute Updates
    if to_update:
        update_query = """
            UPDATE amazon_live_allocations AS a
            SET
                sku = v.sku,
                amazon_line_item_id = v.amazon_line_item_id,
                warehouse_id = v.warehouse_id,
                amazon_network_at_allocation = v.amazon_network_at_allocation::"amazonnetworktype",
                allocated_qty = v.allocated_qty,
                reconciled_qty = v.reconciled_qty,
                status = v.status::"allocationstatus",
                closed = v.closed,
                order_date = v.order_date,
                invoice_number = v.invoice_number,
                invoice_date = v.invoice_date,
                shipment_date = v.shipment_date,
                gross_amount = v.gross_amount,
                tax_amount = v.tax_amount,
                net_amount = v.net_amount,
                party_name = v.party_name,
                state_name = v.state_name,
                hsn_code = v.hsn_code,
                customer_gstin = v.customer_gstin,
                updated_at = NOW()
            FROM (VALUES %s) AS v(
                id, sku, amazon_line_item_id, warehouse_id, amazon_network_at_allocation,
                allocated_qty, reconciled_qty, status, closed, order_date,
                invoice_number, invoice_date, shipment_date, gross_amount,
                tax_amount, net_amount, party_name, state_name, hsn_code, customer_gstin
            )
            WHERE a.id = v.id;
        """
        for i in range(0, len(to_update), 1000):
            chunk = to_update[i:i + 1000]
            execute_values(cur, update_query, chunk, page_size=1000)
            conn.commit()

    # Execute Inserts
    if to_insert:
        insert_query = """
            INSERT INTO amazon_live_allocations (
                company_id, order_id, amazon_line_item_id, sku, warehouse_id,
                amazon_network_at_allocation, allocated_qty, reconciled_qty,
                status, closed, order_date, invoice_number, invoice_date,
                shipment_date, gross_amount, tax_amount, net_amount,
                party_name, state_name, hsn_code, customer_gstin,
                created_at, updated_at
            ) VALUES %s
            ON CONFLICT (order_id, sku, amazon_line_item_id)
            DO UPDATE SET
                warehouse_id = EXCLUDED.warehouse_id,
                amazon_network_at_allocation = EXCLUDED.amazon_network_at_allocation,
                allocated_qty = EXCLUDED.allocated_qty,
                reconciled_qty = EXCLUDED.reconciled_qty,
                status = EXCLUDED.status,
                closed = EXCLUDED.closed,
                order_date = EXCLUDED.order_date,
                invoice_number = EXCLUDED.invoice_number,
                invoice_date = EXCLUDED.invoice_date,
                shipment_date = EXCLUDED.shipment_date,
                gross_amount = EXCLUDED.gross_amount,
                tax_amount = EXCLUDED.tax_amount,
                net_amount = EXCLUDED.net_amount,
                party_name = EXCLUDED.party_name,
                state_name = EXCLUDED.state_name,
                hsn_code = EXCLUDED.hsn_code,
                customer_gstin = EXCLUDED.customer_gstin,
                updated_at = NOW();
        """
        insert_payload = [
            (
                r[0], r[1], r[2], r[3], r[4],
                r[5], r[6], r[7], r[8], r[9],
                r[10], r[11], r[12], r[13], r[14],
                r[15], r[16], r[17], r[18], r[19],
                r[20], pd.Timestamp.now().to_pydatetime(), pd.Timestamp.now().to_pydatetime()
            )
            for r in to_insert
        ]
        for i in range(0, len(insert_payload), 1000):
            chunk = insert_payload[i:i + 1000]
            execute_values(cur, insert_query, chunk, page_size=1000)
            conn.commit()

    # Bot cleanup: close un-invoiced SP-API/Halte stubs superseded by official MTR rows
    if is_mtr_file:
        covered_order_skus = list({(v["company_id"], v["order_id"], v["sku_upper"]) for v in unified_records.values()})
        if covered_order_skus:
            execute_values(
                cur,
                """
                UPDATE amazon_live_allocations AS a
                SET status = 'CANCELLED'::"allocationstatus",
                    closed = TRUE,
                    allocated_qty = 0,
                    updated_at = NOW()
                FROM (VALUES %s) AS v(company_id, order_id, sku)
                WHERE a.company_id = v.company_id
                  AND a.order_id = v.order_id
                  AND UPPER(TRIM(a.sku)) = v.sku
                  AND (a.invoice_number IS NULL OR TRIM(a.invoice_number) = '')
                  AND COALESCE(a.amazon_line_item_id, '') NOT ILIKE '%%_REF%%'
                  AND COALESCE(a.amazon_line_item_id, '') NOT ILIKE '%%_CANCEL%%'
                  AND COALESCE(a.amazon_line_item_id, '') NOT ILIKE '%%_REPL%%'
                  AND a.status::text IN ('PENDING', 'UNSHIPPED', 'SHIPPED');
                """,
                covered_order_skus,
                page_size=1000,
            )
            conn.commit()

        b2c_shipment_cnt = sum(
            1 for v in unified_records.values()
            if v["status"] == "SHIPPED" and not (v.get("cust_gstin") or "").strip()
        )
        dominant_ym = ctx.get("dominant_ym")
        if b2c_shipment_cnt >= 5 and dominant_ym:
            import calendar
            last_day = calendar.monthrange(dominant_ym[0], dominant_ym[1])[1]
            ym_start = f"{dominant_ym[0]:04d}-{dominant_ym[1]:02d}-01"
            ym_end = f"{dominant_ym[0]:04d}-{dominant_ym[1]:02d}-{last_day:02d}"
            comp_list = list({v["company_id"] for v in unified_records.values()})
            cur.execute(
                """
                UPDATE amazon_live_allocations
                SET status = 'CANCELLED'::"allocationstatus",
                    closed = TRUE,
                    allocated_qty = 0,
                    updated_at = NOW()
                WHERE company_id = ANY(%s)
                  AND order_id ILIKE 'S02-%%'
                  AND (invoice_number IS NULL OR TRIM(invoice_number) = '')
                  AND status::text IN ('PENDING', 'UNSHIPPED', 'SHIPPED')
                  AND COALESCE(shipment_date, invoice_date, order_date) >= %s::timestamp
                  AND COALESCE(shipment_date, invoice_date, order_date) <= (%s::date + INTERVAL '1 day' - INTERVAL '1 second');
                """,
                (comp_list, ym_start, ym_end),
            )
            conn.commit()

    # Calculate summary
    shipment_items = [v for v in unified_records.values() if v["status"] == "SHIPPED"]
    refund_items = [v for v in unified_records.values() if v["status"] == "RETURNED"]

    total_shipment_qty = sum(v["qty"] for v in shipment_items)
    total_shipment_gross = sum(v["gross_amt"] or 0.0 for v in shipment_items)
    total_shipment_tax = sum(v["tax_amt"] or 0.0 for v in shipment_items)
    total_shipment_net = sum(v["net_amt"] or 0.0 for v in shipment_items)

    total_refund_qty = sum(v["qty"] for v in refund_items)
    total_refund_gross = sum(v["gross_amt"] or 0.0 for v in refund_items)
    total_refund_tax = sum(v["tax_amt"] or 0.0 for v in refund_items)
    total_refund_net = sum(v["net_amt"] or 0.0 for v in refund_items)

    # Sync refund items into amazon_returns table
    if refund_items:
        ret_insert_query = """
            INSERT INTO amazon_returns (
                company_id, amazon_return_id, amazon_order_id, order_item_id,
                sku, asin, product_name, quantity, return_reason,
                return_status, requested_at, received_at, last_synced_at,
                created_at, updated_at
            ) VALUES %s
            ON CONFLICT (company_id, amazon_return_id, order_item_id)
            DO NOTHING;
        """
        ret_payload = [
            (
                r["company_id"],
                f"{'MFN' if (r['amazon_network'] == 'MFN' or r['warehouse_id'] == 38 or (r['inv_num'] and r['inv_num'].startswith('IN-'))) else 'AFN'}-{r['inv_num'] or r['order_id']}",
                r["order_id"],
                r["line_item_id"],
                r["sku_upper"],
                None,
                r["sku_upper"],
                abs(r["qty"] or 1),
                f"{'MFN' if (r['amazon_network'] == 'MFN' or r['warehouse_id'] == 38 or (r['inv_num'] and r['inv_num'].startswith('IN-'))) else 'AFN'} Customer Return ({r['inv_num'] or 'Standard'})",
                "Received",
                r["order_date"] or r["ship_date"],
                r["ship_date"] or r["order_date"],
                pd.Timestamp.now().to_pydatetime(),
                pd.Timestamp.now().to_pydatetime(),
                pd.Timestamp.now().to_pydatetime()
            )
            for r in refund_items
        ]
        execute_values(cur, ret_insert_query, ret_payload, page_size=1000)
        conn.commit()

    cur.close()
    conn.close()

    # Bot Inventory Reconciliation: deduct any un-reconciled SHIPPED orders cleanly without double-deduction
    inv_sync_stats = {
        "enabled": bool(sync_inventory),
        "deductions_applied": 0,
        "units_deducted": 0,
        "already_reconciled_skipped": 0,
        "unmapped_skipped": 0,
        "errors": [],
    }
    if sync_inventory and shipment_items:
        from app.models.db import SessionLocal
        from app.services.inventory_event_engine import InventoryEventEngine
        from app.services.audit_log_service import AuditLogService

        inv_db = SessionLocal()
        try:
            seen_batch_deduct = set()
            for r in shipment_items:
                pid = r.get("product_id")
                q = abs(int(r.get("qty") or 0))
                if q <= 0:
                    continue
                if not pid:
                    inv_sync_stats["unmapped_skipped"] += 1
                    continue
                dkey = (r["company_id"], pid, r["order_id"].upper())
                if dkey in existing_deducted_keys or dkey in seen_batch_deduct:
                    inv_sync_stats["already_reconciled_skipped"] += 1
                    continue
                seen_batch_deduct.add(dkey)
                wh_code = r.get("warehouse_code") or "VSHB"
                op_id = f"MTR_DEDUCT_{r['order_id']}_{r['sku_upper']}_{wh_code}_{r['line_item_id']}".strip("_")
                try:
                    InventoryEventEngine.process_event(
                        db=inv_db,
                        company_id=r["company_id"],
                        product_sku=r["sku_upper"],
                        warehouse_id=r["warehouse_id"],
                        quantity=q,
                        event_type="DEDUCT",
                        source="Amazon_MTR_Shipment",
                        reference_id=f"{r['order_id']}_{wh_code}",
                        user_id=user_id,
                        metadata_payload={
                            "order_id": r["order_id"],
                            "invoice_number": r.get("inv_num"),
                            "warehouse_code": wh_code,
                            "upload_channel": "MTR Bot",
                            "filename": filename or "amazon-mtr",
                            "operation_id": op_id,
                        },
                        allow_negative_stock=True,
                    )
                    inv_sync_stats["deductions_applied"] += 1
                    inv_sync_stats["units_deducted"] += q
                except Exception as inv_err:
                    inv_sync_stats["errors"].append(f"{r['order_id']}/{r['sku_upper']}: {inv_err}")

            AuditLogService.log(
                inv_db,
                company_id=target_company_id or 3,
                entity_type="Inventory",
                entity_id=target_company_id or 3,
                event_type="MTR_BOT_UPLOAD",
                message=(
                    f"MTR Bot processed {row_count} rows ({len(shipment_items)} shipments, "
                    f"{len(refund_items)} returns), deducted {inv_sync_stats['units_deducted']} units"
                ),
                metadata={
                    "filename": filename or "amazon-mtr",
                    "user_id": user_id,
                    "date_from": ctx["date_from"],
                    "date_to": ctx["date_to"],
                    "inventory_sync": inv_sync_stats,
                },
            )
            inv_db.commit()
        finally:
            inv_db.close()

    return {
        "success": True,
        "total_rows_parsed": row_count,
        "records_updated": len(to_update),
        "records_inserted": len(to_insert),
        "companies_detected": ctx.get("detected_company_ids") or ([target_company_id] if target_company_id else []),
        "date_from": ctx["date_from"],
        "date_to": ctx["date_to"],
        "unmapped_skus": ctx["unmapped_skus"],
        "shipments": {
            "count": len(shipment_items),
            "quantity": total_shipment_qty,
            "gross_amount": round(total_shipment_gross, 2),
            "tax_amount": round(total_shipment_tax, 2),
            "net_amount": round(total_shipment_net, 2)
        },
        "refunds": {
            "count": len(refund_items),
            "quantity": total_refund_qty,
            "gross_amount": round(total_refund_gross, 2),
            "tax_amount": round(total_refund_tax, 2),
            "net_amount": round(total_refund_net, 2)
        },
        "inventory_sync": inv_sync_stats,
    }
