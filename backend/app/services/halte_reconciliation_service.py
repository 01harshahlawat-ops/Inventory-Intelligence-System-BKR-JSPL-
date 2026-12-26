"""
HalteDB Daily Sales Reconciliation Service
==========================================
Connects read-only to the external HalteDB PostgreSQL database (Amazon.in, halte.in,
and Non-Amazon sales) to detect orders missing or mismatched in the ERP
(amazon_live_allocations / sales / halte_website_orders), and imports missing Amazon
orders on demand or via daily scheduled job.
"""

import os
import re
import logging
from datetime import datetime, timedelta, date
from typing import Dict, Any, List, Optional, Tuple
from pathlib import Path

import psycopg2
from dotenv import dotenv_values
from sqlalchemy.orm import Session
from sqlalchemy import or_

from app.models.schema import (
    AmazonLiveAllocation,
    AmazonOrderEventLog,
    AmazonNetworkType,
    AllocationStatus,
    HalteWebsiteOrder,
    Product,
    Sale,
    Warehouse,
    WarehouseExternalMapping,
    WarehouseType,
)
from app.services.amazon_service import AmazonService

logger = logging.getLogger(__name__)

_HALTE_STATUS_MAP = {
    "Pending": AllocationStatus.PENDING,
    "Unshipped": AllocationStatus.UNSHIPPED,
    "PartiallyShipped": AllocationStatus.UNSHIPPED,
    "Shipping": AllocationStatus.UNSHIPPED,
    "Shipped": AllocationStatus.SHIPPED,
    "Shipped - Delivered to Buyer": AllocationStatus.SHIPPED,
    "Shipped - Picked Up": AllocationStatus.SHIPPED,
    "Shipped - In Transit": AllocationStatus.SHIPPED,
    "Shipped - Out for Delivery": AllocationStatus.SHIPPED,
    "Delivered": AllocationStatus.SHIPPED,
    "Canceled": AllocationStatus.CANCELLED,
    "Cancelled": AllocationStatus.CANCELLED,
    "InvoiceUnconfirmed": AllocationStatus.UNSHIPPED,
}


def _map_halte_status(raw_status: Optional[str]) -> AllocationStatus:
    s = (raw_status or "").strip()
    if s in _HALTE_STATUS_MAP:
        return _HALTE_STATUS_MAP[s]
    low = s.lower()
    if low.startswith("shipped") or low == "delivered":
        return AllocationStatus.SHIPPED
    if "cancel" in low:
        return AllocationStatus.CANCELLED
    if "unshipped" in low or "shipping" in low or "partial" in low:
        return AllocationStatus.UNSHIPPED
    return AllocationStatus.PENDING


def get_halte_db_url() -> Optional[str]:
    """Resolve HalteDB connection string from HALTE_DB_URL or local HalteDB .env."""
    raw = os.getenv("HALTE_DB_URL") or os.getenv("HALTE_SUPABASE_URL")
    if not raw:
        local_env = Path("/Users/harshahlawat/Documents/data-integeation/HalteDB/.env")
        if local_env.exists():
            raw = dotenv_values(local_env).get("SUPABASE_URL")
    if not raw:
        return None
    return raw.replace("postgresql+asyncpg://", "postgresql://", 1).replace("postgresql+psycopg2://", "postgresql://", 1)


def _fetch_halte_orders(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    channel_filter: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Query HalteDB.orders (read-only) and group line items by (sales_channel, amazon_order_id)."""
    db_url = get_halte_db_url()
    if not db_url:
        raise ValueError("HALTE_DB_URL is not configured. Set HALTE_DB_URL in environment variables.")

    end_d = date_to or datetime.utcnow().date()
    start_d = date_from or (end_d - timedelta(days=30))
    dt_start = datetime.combine(start_d, datetime.min.time())
    dt_end = datetime.combine(end_d, datetime.max.time())

    conn = psycopg2.connect(db_url, connect_timeout=15)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT last_orders_sync, last_website_orders_sync FROM sync_meta LIMIT 1;")
            sync_row = cur.fetchone()
            sync_meta = {
                "last_orders_sync": sync_row[0].isoformat() if sync_row and sync_row[0] else None,
                "last_website_orders_sync": sync_row[1].isoformat() if sync_row and sync_row[1] else None,
            }

            query = """
                SELECT amazon_order_id, purchase_date, last_updated_date, order_status,
                       fulfillment_channel, sales_channel, sku, asin, item_status,
                       quantity, item_price, item_tax, ship_city, ship_state,
                       ship_postal_code, cogs_price, amazon_fee, profit
                FROM orders
                WHERE purchase_date >= %s AND purchase_date <= %s
                ORDER BY purchase_date DESC, amazon_order_id ASC
            """
            cur.execute(query, (dt_start, dt_end))
            rows = cur.fetchall()
    finally:
        conn.close()

    grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
    ch_clean = (channel_filter or "").strip().upper()

    for (
        oid, pdate, lupdate, ostatus, fch, sch, sku, asin, istatus,
        qty, price, tax, city, state, pincode, cogs, amz_fee, profit
    ) in rows:
        if not oid:
            continue
        sch_str = (sch or "Unknown").strip()
        is_amz = (sch_str.lower() == "amazon.in")
        if ch_clean == "AMAZON" and not is_amz:
            continue
        if ch_clean == "WEBSITE" and is_amz:
            continue

        key = (sch_str, oid.strip())
        if key not in grouped:
            grouped[key] = {
                "order_id": oid.strip(),
                "sales_channel": sch_str,
                "fulfillment_channel": (fch or "").strip(),
                "is_amazon": is_amz,
                "order_status": (ostatus or "").strip(),
                "purchase_date": pdate,
                "last_updated_date": lupdate,
                "ship_city": city,
                "ship_state": state,
                "ship_postal_code": pincode,
                "total_qty": 0,
                "total_amount": 0.0,
                "total_tax": 0.0,
                "total_profit": 0.0,
                "items": [],
            }

        grp = grouped[key]
        q_val = int(qty or 0)
        p_val = float(price or 0.0)
        t_val = float(tax or 0.0)
        grp["total_qty"] += q_val
        grp["total_amount"] = round(grp["total_amount"] + p_val + t_val, 2)
        grp["total_tax"] = round(grp["total_tax"] + t_val, 2)
        if profit is not None:
            grp["total_profit"] = round(grp["total_profit"] + float(profit), 2)
        grp["items"].append({
            "sku": (sku or "").strip().upper(),
            "asin": asin,
            "quantity": q_val,
            "item_price": p_val,
            "item_tax": t_val,
            "item_status": istatus,
        })

    return list(grouped.values()), sync_meta


class HalteReconciliationService:
    @staticmethod
    def reconcile_sales(
        db: Session,
        company_id: int = 3,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        channel_filter: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Cross-check HalteDB.orders against ERP amazon_live_allocations, sales, and halte_website_orders.
        Returns summary KPIs and discrepancy records.
        """
        halte_orders, sync_meta = _fetch_halte_orders(
            date_from=date_from,
            date_to=date_to,
            channel_filter=channel_filter,
        )

        # Load ERP Amazon allocations
        allocs = db.query(AmazonLiveAllocation).filter(
            AmazonLiveAllocation.company_id == company_id
        ).all()
        alloc_by_order: Dict[str, List[AmazonLiveAllocation]] = {}
        for a in allocs:
            if a.order_id:
                alloc_by_order.setdefault(a.order_id.strip(), []).append(a)

        # Load ERP Sales references (matching buyer_order_no, invoice_number, bill_number, delivery_note)
        erp_sales = db.query(
            Sale.id, Sale.bill_number, Sale.invoice_number, Sale.buyer_order_no, Sale.delivery_note, Sale.grand_total, Sale.status
        ).filter(
            Sale.company_id == company_id,
            Sale.status != "Cancelled",
        ).all()
        sale_ref_map: Dict[str, Dict[str, Any]] = {}
        for sid, bno, ino, bono, dnote, gtot, sst in erp_sales:
            meta = {"sale_id": sid, "invoice": ino or bno, "grand_total": float(gtot or 0.0), "status": sst}
            for raw_ref in (bno, ino, bono, dnote):
                if raw_ref and str(raw_ref).strip():
                    sale_ref_map[str(raw_ref).strip().upper()] = meta

        # Load HalteWebsiteOrder IDs (HN-10370 -> 10370)
        web_orders = db.query(HalteWebsiteOrder.order_id, HalteWebsiteOrder.order_state, HalteWebsiteOrder.inventory_status).all()
        web_order_map = {str(w[0]): {"order_state": w[1], "inventory_status": w[2]} for w in web_orders}

        counts = {
            "halte_total": len(halte_orders),
            "matched": 0,
            "missing_amazon": 0,
            "missing_website": 0,
            "status_mismatch": 0,
            "uninvoiced_amazon": 0,
        }
        discrepancies: List[Dict[str, Any]] = []

        for h in halte_orders:
            oid = h["order_id"]
            h_status = h["order_status"]
            mapped_expected = _map_halte_status(h_status)
            sku_summary = ", ".join(f"{it['sku']} x{it['quantity']}" for it in h["items"][:4])
            if len(h["items"]) > 4:
                sku_summary += f" (+{len(h['items']) - 4} more)"

            issue = None
            erp_status = None
            erp_invoice = None

            if h["is_amazon"]:
                erp_rows = alloc_by_order.get(oid, [])
                if not erp_rows:
                    issue = "MISSING_AMAZON"
                    erp_status = "Not Recorded"
                    counts["missing_amazon"] += 1
                else:
                    erp_statuses = {r.status for r in erp_rows}
                    invs = [r.invoice_number for r in erp_rows if r.invoice_number]
                    erp_invoice = invs[0] if invs else None
                    erp_status = ", ".join(sorted(s.value if hasattr(s, "value") else str(s) for s in erp_statuses))
                    if (
                        mapped_expected == AllocationStatus.SHIPPED
                        and AllocationStatus.SHIPPED not in erp_statuses
                        and AllocationStatus.RETURNED not in erp_statuses
                    ):
                        issue = "STATUS_MISMATCH"
                        counts["status_mismatch"] += 1
                    elif (
                        mapped_expected == AllocationStatus.CANCELLED
                        and AllocationStatus.CANCELLED not in erp_statuses
                    ):
                        issue = "STATUS_MISMATCH"
                        counts["status_mismatch"] += 1
                    else:
                        counts["matched"] += 1
                        if not erp_invoice and mapped_expected == AllocationStatus.SHIPPED:
                            counts["uninvoiced_amazon"] += 1
            else:
                oid_upper = oid.upper()
                matched_sale = sale_ref_map.get(oid_upper)
                num_match = re.search(r'(\d+)$', oid_upper)
                matched_web = web_order_map.get(num_match.group(1)) if (num_match and oid_upper.startswith("HN-")) else None
                if matched_sale:
                    erp_status = matched_sale["status"]
                    erp_invoice = matched_sale["invoice"]
                    counts["matched"] += 1
                elif matched_web:
                    erp_status = f"Web Sync ({matched_web['inventory_status']})"
                    counts["matched"] += 1
                else:
                    issue = "MISSING_WEBSITE"
                    erp_status = "Not Recorded"
                    counts["missing_website"] += 1

            if issue:
                discrepancies.append({
                    "order_id": oid,
                    "sales_channel": h["sales_channel"],
                    "fulfillment_channel": h["fulfillment_channel"],
                    "is_amazon": h["is_amazon"],
                    "issue": issue,
                    "purchase_date": h["purchase_date"].isoformat() if h["purchase_date"] else None,
                    "halte_status": h_status,
                    "erp_status": erp_status,
                    "erp_invoice": erp_invoice,
                    "total_qty": h["total_qty"],
                    "total_amount": h["total_amount"],
                    "ship_city": h["ship_city"],
                    "ship_state": h["ship_state"],
                    "sku_summary": sku_summary,
                    "items": h["items"],
                })

        return {
            "summary": counts,
            "sync_meta": sync_meta,
            "discrepancies": discrepancies,
        }

    @staticmethod
    def import_missing_amazon_orders(
        db: Session,
        company_id: int = 3,
        order_ids: Optional[List[str]] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
    ) -> Dict[str, Any]:
        """
        Import missing Amazon.in orders and update status mismatches from HalteDB into
        amazon_live_allocations. Skips unknown SKUs safely without failing the batch.
        """
        audit = HalteReconciliationService.reconcile_sales(
            db=db,
            company_id=company_id,
            date_from=date_from,
            date_to=date_to,
            channel_filter="AMAZON",
        )
        target_set = set(order_ids) if order_ids else None

        # Resolve AFN & MFN warehouses for company (prefer VSHB for AFN so VSHB invoices match VSHB warehouse reports)
        afn_wh = db.query(Warehouse).filter(
            Warehouse.company_id == company_id,
            Warehouse.code == "VSHB",
            Warehouse.status == "ACTIVE",
        ).first()
        if not afn_wh:
            afn_wh = db.query(Warehouse).join(
                WarehouseExternalMapping, Warehouse.id == WarehouseExternalMapping.warehouse_id
            ).filter(
                Warehouse.company_id == company_id,
                WarehouseExternalMapping.amazon_network == AmazonNetworkType.AFN,
                Warehouse.status == "ACTIVE",
            ).first()
        mfn_wh = db.query(Warehouse).filter(
            Warehouse.company_id == company_id,
            Warehouse.code.in_(("IN", "BKR_CENTRAL")),
            Warehouse.status == "ACTIVE",
        ).first()
        if not mfn_wh:
            mfn_wh = db.query(Warehouse).join(
                WarehouseExternalMapping, Warehouse.id == WarehouseExternalMapping.warehouse_id
            ).filter(
                Warehouse.company_id == company_id,
                WarehouseExternalMapping.amazon_network == AmazonNetworkType.MFN,
                Warehouse.status == "ACTIVE",
            ).first()
        afn_wh_id = afn_wh.id if afn_wh else (mfn_wh.id if mfn_wh else None)
        mfn_wh_id = mfn_wh.id if mfn_wh else afn_wh_id

        products = db.query(Product.sku, Product.name, Product.default_gst_rate).filter(Product.company_id == company_id).all()
        known_skus = {p.sku.strip().upper(): p.sku for p in products if p.sku}
        name_to_sku = {p.name.strip().upper(): p.sku for p in products if p.name and p.sku}
        gst_by_sku = {p.sku.strip().upper(): float(p.default_gst_rate) for p in products if p.sku and p.default_gst_rate is not None}

        imported_orders = 0
        imported_items = 0
        updated_statuses = 0
        skipped_unknown_skus: List[str] = []

        for d in audit["discrepancies"]:
            oid = d["order_id"]
            if target_set is not None and oid not in target_set:
                continue

            mapped_status = _map_halte_status(d["halte_status"])
            if d["issue"] == "STATUS_MISMATCH":
                existing_rows = db.query(AmazonLiveAllocation).filter(
                    AmazonLiveAllocation.company_id == company_id,
                    AmazonLiveAllocation.order_id == oid,
                ).all()
                for er in existing_rows:
                    er_line_u = (er.amazon_line_item_id or "").upper()
                    if (
                        er.status in (AllocationStatus.RETURNED, AllocationStatus.REFUNDED)
                        or bool(er.closed)
                        or bool((er.invoice_number or "").strip())
                        or "_CANCEL" in er_line_u
                        or "_REF" in er_line_u
                        or "_REPL" in er_line_u
                    ):
                        continue
                    if er.status != mapped_status:
                        prev = er.status.value if hasattr(er.status, "value") else str(er.status)
                        er.status = mapped_status
                        er.updated_at = datetime.utcnow()
                        if mapped_status == AllocationStatus.CANCELLED:
                            er.closed = True
                        elif mapped_status == AllocationStatus.SHIPPED:
                            # Never synthesize fake sequential VSHB-/IN- invoice numbers;
                            # wait for official Amazon GST MTR or manual upload to supply invoice_number.
                            if not er.invoice_date:
                                er.invoice_date = er.order_date or datetime.utcnow()
                            if not er.shipment_date:
                                er.shipment_date = er.invoice_date or er.order_date or datetime.utcnow()
                        db.add(AmazonOrderEventLog(
                            allocation_id=er.id,
                            previous_status=prev,
                            new_status=mapped_status.value,
                            timestamp=datetime.utcnow(),
                        ))
                        updated_statuses += 1
                continue

            if d["issue"] != "MISSING_AMAZON":
                continue

            is_afn = (d["fulfillment_channel"] or "").strip().lower() in ("amazon", "afn")
            network = AmazonNetworkType.AFN if is_afn else AmazonNetworkType.MFN
            wh_id = afn_wh_id if is_afn else mfn_wh_id
            p_dt = datetime.fromisoformat(d["purchase_date"]).replace(tzinfo=None) if d["purchase_date"] else datetime.utcnow()
            # Never synthesize fake VSHB-/IN- bill numbers when importing from HalteDB;
            # real Amazon GST invoice numbers come from Amazon MTR.
            order_inv_no = None

            order_added = False
            for idx, it in enumerate(d["items"], start=1):
                raw_qty = int(it.get("quantity") or 0)
                item_stat = str(it.get("item_status") or "").strip().lower()
                if mapped_status != AllocationStatus.CANCELLED and (raw_qty <= 0 or "cancel" in item_stat):
                    continue
                norm_sku = AmazonService.normalize_amazon_sku(it["sku"], known_skus, name_to_sku=name_to_sku)
                if not norm_sku:
                    skipped_unknown_skus.append(f"{oid}:{it['sku']}")
                    continue
                line_id = f"HALTE_{oid}_{norm_sku}_{idx}"
                exists = db.query(AmazonLiveAllocation.id).filter(
                    AmazonLiveAllocation.order_id == oid,
                    AmazonLiveAllocation.sku == norm_sku,
                    AmazonLiveAllocation.amazon_line_item_id == line_id,
                ).first()
                if exists:
                    continue

                closed = mapped_status in (AllocationStatus.CANCELLED, AllocationStatus.RETURNED, AllocationStatus.REFUNDED)
                qty = 0 if closed else raw_qty
                raw_price = round(float(it["item_price"] or 0.0), 2)
                raw_tax = round(float(it["item_tax"] or 0.0), 2)
                if raw_tax == 0.0 and raw_price > 0:
                    gst_pct = gst_by_sku.get(norm_sku.strip().upper(), 18.0)
                    if gst_pct > 0:
                        gross_amt = round(raw_price / (1.0 + (gst_pct / 100.0)), 2)
                        tax_amt = round(raw_price - gross_amt, 2)
                        net_amt = round(raw_price, 2)
                    else:
                        gross_amt, tax_amt, net_amt = raw_price, 0.0, raw_price
                else:
                    gross_amt = raw_price
                    tax_amt = raw_tax
                    net_amt = round(gross_amt + tax_amt, 2)

                alloc = AmazonLiveAllocation(
                    company_id=company_id,
                    order_id=oid,
                    sku=norm_sku,
                    amazon_line_item_id=line_id,
                    warehouse_id=wh_id,
                    amazon_network_at_allocation=network,
                    allocated_qty=qty,
                    status=mapped_status,
                    closed=closed,
                    order_date=p_dt,
                    invoice_number=order_inv_no,
                    invoice_date=p_dt,
                    shipment_date=None,
                    gross_amount=gross_amt,
                    tax_amount=tax_amt,
                    net_amount=net_amt,
                    state_name=d["ship_state"],
                    created_at=p_dt,
                    updated_at=datetime.utcnow(),
                )
                db.add(alloc)
                db.flush()
                db.add(AmazonOrderEventLog(
                    allocation_id=alloc.id,
                    previous_status=None,
                    new_status=mapped_status.value,
                    timestamp=datetime.utcnow(),
                ))
                imported_items += 1
                order_added = True

            if order_added:
                imported_orders += 1

        db.commit()
        return {
            "imported_orders": imported_orders,
            "imported_items": imported_items,
            "updated_statuses": updated_statuses,
            "skipped_unknown_skus": skipped_unknown_skus[:20],
        }

    @staticmethod
    def _next_amazon_invoice_number(db: Session, company_id: int, prefix: str) -> str:
        from app.models.schema import DocumentSequence
        from sqlalchemy import text

        seq = db.query(DocumentSequence).filter(
            DocumentSequence.company_id == company_id,
            DocumentSequence.document_type == "SALE",
            DocumentSequence.prefix == prefix,
        ).with_for_update().first()
        if not seq:
            max_row = db.execute(
                text(
                    "SELECT COALESCE(MAX(CAST(SUBSTRING(invoice_number FROM :pat) AS INTEGER)), 0) "
                    "FROM amazon_live_allocations "
                    "WHERE company_id = :cid AND invoice_number ~ :reg"
                ),
                {"pat": f"^{prefix}-([0-9]+)$", "cid": company_id, "reg": f"^{prefix}-[0-9]+$"},
            ).scalar()
            seq = DocumentSequence(
                company_id=company_id,
                document_type="SALE",
                fiscal_year="26-27",
                prefix=prefix,
                last_number=int(max_row or 0),
            )
            db.add(seq)
            db.flush()
        seq.last_number = (seq.last_number or 0) + 1
        db.flush()
        return f"{prefix}-{seq.last_number}"


def run_daily_halte_reconciliation(db: Session, company_id: int = 3) -> Dict[str, Any]:
    """Scheduled daily job: checks last 7 days against HalteDB and auto-imports missing Amazon orders."""
    if not get_halte_db_url():
        logger.info("HALTE_DB_URL not set; skipping daily HalteDB reconciliation.")
        return {"skipped": True}

    end_d = datetime.utcnow().date()
    start_d = end_d - timedelta(days=7)
    res = HalteReconciliationService.import_missing_amazon_orders(
        db=db,
        company_id=company_id,
        date_from=start_d,
        date_to=end_d,
    )
    audit = HalteReconciliationService.reconcile_sales(
        db=db,
        company_id=company_id,
        date_from=start_d,
        date_to=end_d,
    )
    logger.info(
        f"Daily HalteDB reconciliation (Co: {company_id}): imported={res['imported_orders']}, "
        f"updated={res['updated_statuses']}, remaining_missing_website={audit['summary']['missing_website']}"
    )
    return {
        "import_result": res,
        "remaining_summary": audit["summary"],
    }
