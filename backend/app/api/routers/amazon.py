from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Query, UploadFile, File
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import func, or_
from typing import Optional, List
from datetime import datetime, time
import json
import logging
import time as pytime
import uuid

from app.models.db import get_db
from app.api.dependencies import get_current_company_id, get_current_user
from app.models.schema import (
    AmazonLiveAllocation, AmazonOrderEventLog, AmazonSyncLog, AmazonDLQ, User,
    Warehouse, WarehouseExternalMapping, AmazonNetworkType, AllocationStatus, Inventory, Product
)
from app.services.amazon_service import AmazonService
from app.services.amazon_client import get_amazon_client, get_amazon_connection_status
from app.services.amazon_reconciliation_service import AmazonReconciliationService
from app.services.audit_log_service import AuditLogService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/amazon", tags=["amazon"])

@router.get("/live-inventory")
def get_live_inventory(company_id: int = Depends(get_current_company_id), db: Session = Depends(get_db)):
    # Subquery to aggregate available physical/available stock per SKU in this company
    stock_subquery = db.query(
        Product.sku,
        func.coalesce(func.sum(Inventory.available_qty), 0).label("available_stock")
    ).join(
        Inventory, (Product.id == Inventory.product_id) & (Product.company_id == Inventory.company_id)
    ).filter(
        Product.company_id == company_id
    ).group_by(Product.sku).subquery()

    # Group by SKU and Amazon Network
    allocations = db.query(
        AmazonLiveAllocation.sku,
        AmazonLiveAllocation.amazon_network_at_allocation,
        func.sum(AmazonLiveAllocation.allocated_qty).label("total_allocated"),
        func.sum(AmazonLiveAllocation.reconciled_qty).label("total_reconciled"),
        func.count(AmazonLiveAllocation.id).label("active_orders"),
        func.coalesce(stock_subquery.c.available_stock, 0).label("available_stock")
    ).outerjoin(
        stock_subquery, AmazonLiveAllocation.sku == stock_subquery.c.sku
    ).filter(
        AmazonLiveAllocation.company_id == company_id,
        AmazonLiveAllocation.closed == False
    ).group_by(
        AmazonLiveAllocation.sku,
        AmazonLiveAllocation.amazon_network_at_allocation,
        stock_subquery.c.available_stock
    ).order_by(
        AmazonLiveAllocation.sku.asc()
    ).all()
    
    result = []
    for a in allocations:
        stock = int(a.available_stock or 0)
        pending = (a.total_allocated or 0) - (a.total_reconciled or 0)
        
        if stock < 0:
            stock_status = "DEFICIT"
        elif stock == 0:
            stock_status = "OUT_OF_STOCK"
        else:
            stock_status = "IN_STOCK"

        result.append({
            "sku": a.sku,
            "network": a.amazon_network_at_allocation.value if a.amazon_network_at_allocation else "UNMAPPED",
            "allocated_qty": a.total_allocated or 0,
            "reconciled_qty": a.total_reconciled or 0,
            "pending_qty": pending,
            "active_orders": a.active_orders or 0,
            "available_stock": stock,
            "stock_status": stock_status
        })
    return result


@router.get("/sync-status")
def get_sync_status(company_id: int = Depends(get_current_company_id), db: Session = Depends(get_db)):
    """
    Returns latest sync telemetry, running status, and health metrics.
    """
    latest_log = db.query(AmazonSyncLog).filter(
        AmazonSyncLog.company_id == company_id
    ).order_by(AmazonSyncLog.id.desc()).first()

    active_allocations_count = db.query(AmazonLiveAllocation).filter(
        AmazonLiveAllocation.company_id == company_id,
        AmazonLiveAllocation.closed == False
    ).count()

    active_orders_count = db.query(AmazonLiveAllocation.order_id).filter(
        AmazonLiveAllocation.company_id == company_id,
        AmazonLiveAllocation.closed == False
    ).distinct().count()

    dlq_count = db.query(AmazonDLQ).filter(
        AmazonDLQ.company_id == company_id
    ).count()

    unknown_skus = []
    if latest_log and latest_log.unknown_skus:
        try:
            unknown_skus = json.loads(latest_log.unknown_skus)
        except Exception:
            unknown_skus = []

    conn_status = get_amazon_connection_status(company_id=company_id, db=db)

    return {
        "status": latest_log.status if latest_log else ("NOT_CONFIGURED" if not conn_status["configured"] else "NEVER_RUN"),
        "configured": conn_status["configured"],
        "company_code": conn_status["company_code"],
        "seller_id": conn_status["seller_id"],
        "marketplace_id": conn_status["marketplace_id"],
        "missing_fields": conn_status["missing_fields"],
        "required_env_vars": conn_status["required_env_vars"],
        "last_sync_start": latest_log.sync_start_time.isoformat() if latest_log and latest_log.sync_start_time else None,
        "last_sync_end": latest_log.sync_end_time.isoformat() if latest_log and latest_log.sync_end_time else None,
        "orders_processed": latest_log.orders_processed if latest_log else 0,
        "skipped_duplicates": latest_log.skipped_duplicates if latest_log else 0,
        "failed_items": latest_log.failed_items if latest_log else 0,
        "unknown_skus": unknown_skus,
        "error_message": latest_log.errors if latest_log else None,
        "active_allocations_count": active_allocations_count,
        "active_orders_count": active_orders_count,
        "dlq_count": dlq_count
    }


def run_background_sync(company_id: int, since_dt: Optional[datetime], force_backfill: bool, max_pages: Optional[int]):
    from app.models.db import SessionLocal
    sync_db = SessionLocal()
    try:
        logger.info(f"Starting background Amazon sync for company {company_id}...")
        AmazonService.sync_orders(
            db=sync_db,
            company_id=company_id,
            since=since_dt,
            force_backfill=force_backfill,
            max_pages=max_pages
        )
        logger.info(f"Background Amazon sync completed for company {company_id}.")
    except Exception as e:
        logger.error(f"Background Amazon sync failed for company {company_id}: {e}", exc_info=True)
    finally:
        sync_db.close()


@router.post("/sync")
def trigger_amazon_sync(
    background_tasks: BackgroundTasks,
    backfill: bool = Query(False, description="Set to true for full backfill from August 1, 2026"),
    since: Optional[str] = Query(None, description="Custom ISO start date (e.g. 2026-08-01)"),
    max_pages: Optional[int] = Query(None, description="Max pages to fetch in this batch"),
    async_mode: bool = Query(True, description="Run in background to prevent HTTP timeouts"),
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user)
):
    """
    Triggers an Amazon SP-API Order synchronization (runs asynchronously in background by default).
    """
    from datetime import timedelta

    conn_status = get_amazon_connection_status(company_id=company_id, db=db)
    if not conn_status["configured"]:
        raise HTTPException(
            status_code=400,
            detail=f"Amazon SP-API credentials are not configured for {conn_status['company_code']}. Set {', '.join(conn_status['missing_fields'])} in environment variables."
        )

    # Check if a sync is already actively running in the last 20 minutes
    active_sync = db.query(AmazonSyncLog).filter(
        AmazonSyncLog.company_id == company_id,
        AmazonSyncLog.status == "IN_PROGRESS",
        AmazonSyncLog.sync_start_time >= datetime.utcnow() - timedelta(minutes=20)
    ).first()

    if active_sync:
        return {
            "message": "An Amazon sync is already running in the background.",
            "status": "IN_PROGRESS",
            "sync_id": active_sync.order_id
        }

    since_dt = None
    if since:
        try:
            since_dt = datetime.fromisoformat(since)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid 'since' date format. Use ISO format (YYYY-MM-DD).")

    conn_status = get_amazon_connection_status(company_id=company_id, db=db)
    if not conn_status["configured"]:
        raise HTTPException(
            status_code=400,
            detail=f"Amazon SP-API credentials are not configured for {conn_status['company_code']}. Set {', '.join(conn_status['missing_fields'])} in environment variables."
        )

    if async_mode:
        background_tasks.add_task(run_background_sync, company_id, since_dt, backfill, max_pages)
        return {
            "message": "Amazon sync has been started in the background. Monitor status via /sync-status.",
            "status": "IN_PROGRESS"
        }

    try:
        result = AmazonService.sync_orders(
            db=db,
            company_id=company_id,
            since=since_dt,
            force_backfill=backfill,
            max_pages=max_pages
        )
        return {
            "message": "Amazon sync completed successfully",
            "details": result
        }
    except Exception as e:
        logger.error(f"Manual Amazon sync failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Amazon sync failed: {str(e)}")


@router.get("/dlq")
def get_amazon_dlq_records(
    limit: int = 50,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db)
):
    """
    Returns quarantined items from the Dead Letter Queue (e.g. unknown SKUs).
    """
    records = db.query(AmazonDLQ).filter(
        AmazonDLQ.company_id == company_id
    ).order_by(AmazonDLQ.id.desc()).limit(limit).all()

    return [
        {
            "id": r.id,
            "order_id": r.reference_id,
            "dlq_type": r.dlq_type.value if hasattr(r.dlq_type, 'value') else str(r.dlq_type),
            "error_message": r.error_message,
            "payload": r.payload,
            "created_at": r.created_at.isoformat() if r.created_at else None
        }
        for r in records
    ]


def run_background_fc_shipment_reconciliation(company_id: int, start_date: datetime, end_date: datetime):
    from app.models.db import SessionLocal
    sync_db = SessionLocal()
    try:
        logger.info(f"Starting automated SP-API shipment report pull for company {company_id}...")
        client = get_amazon_client(company_id=company_id, db=sync_db)
        if not hasattr(client, "request_and_download_shipment_report"):
            logger.error("Client does not support request_and_download_shipment_report")
            return
            
        doc_content = client.request_and_download_shipment_report(start_date=start_date, end_date=end_date)
        res = AmazonReconciliationService.reconcile_fc_shipment_report(
            db=sync_db,
            company_id=company_id,
            report_data=doc_content,
            allow_negative_stock=True
        )
        logger.info(f"FC shipment reconciliation completed: {res}")
    except Exception as e:
        logger.error(f"FC shipment reconciliation failed: {e}", exc_info=True)
    finally:
        sync_db.close()


@router.post("/request-fc-shipments")
def request_fc_shipments(
    background_tasks: BackgroundTasks,
    days_back: int = Query(7, description="Number of past days of shipments to reconcile"),
    async_mode: bool = Query(True, description="Run in background"),
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user)
):
    """
    Requests Amazon Fulfilled Shipments Report via SP-API Reports API, downloads it,
    and deducts physical inventory from the respective FC warehouses.
    """
    from datetime import timedelta
    start_dt = datetime.utcnow() - timedelta(days=days_back)
    end_dt = datetime.utcnow()

    conn_status = get_amazon_connection_status(company_id=company_id, db=db)
    if not conn_status["configured"]:
        raise HTTPException(
            status_code=400,
            detail=f"Amazon SP-API credentials are not configured for {conn_status['company_code']}. Set {', '.join(conn_status['missing_fields'])} in environment variables."
        )

    if async_mode:
        background_tasks.add_task(run_background_fc_shipment_reconciliation, company_id, start_dt, end_dt)
        return {
            "message": f"Amazon Fulfilled Shipments Report requested for the past {days_back} days. Processing and FC inventory deduction running in background.",
            "status": "IN_PROGRESS"
        }

    try:
        client = get_amazon_client(company_id=company_id, db=db)
        doc_content = client.request_and_download_shipment_report(start_date=start_dt, end_date=end_dt)
        res = AmazonReconciliationService.reconcile_fc_shipment_report(
            db=db,
            company_id=company_id,
            report_data=doc_content,
            allow_negative_stock=True
        )
        return {
            "message": "FC shipment reconciliation completed successfully",
            "details": res
        }
    except Exception as e:
        logger.error(f"Manual FC shipment reconciliation failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/upload-fc-shipments")
async def upload_fc_shipments(
    file: UploadFile = File(...),
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user)
):
    """
    Manual upload of an Amazon Fulfilled Shipments Report or Settlement Report (CSV, TSV, XLSX).
    Parses FC codes and deducts inventory from the respective FC warehouses.
    """
    content = await file.read()
    try:
        if file.filename.endswith(".xlsx") or file.filename.endswith(".xls"):
            import pandas as pd
            import io
            df = pd.read_excel(io.BytesIO(content))
            res = AmazonReconciliationService.reconcile_fc_shipment_report(db, company_id, df)
        else:
            res = AmazonReconciliationService.reconcile_fc_shipment_report(db, company_id, content)

        return {
            "message": "Shipment report processed successfully",
            "details": res
        }
    except Exception as e:
        logger.error(f"Failed processing uploaded shipment file: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed processing file: {str(e)}")


@router.get("/fc-inventory-summary")
def get_fc_inventory_summary(
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db)
):
    """
    Returns live physical stock, available units, and active soft allocations across all Amazon FCs.
    """
    fc_warehouses = db.query(Warehouse).join(
        WarehouseExternalMapping, Warehouse.id == WarehouseExternalMapping.warehouse_id
    ).filter(
        Warehouse.company_id == company_id,
        WarehouseExternalMapping.amazon_network == AmazonNetworkType.AFN
    ).order_by(Warehouse.code.asc()).all()

    summary = []
    for wh in fc_warehouses:
        total_skus = db.query(func.count(Inventory.id)).filter(
            Inventory.company_id == company_id,
            Inventory.warehouse_id == wh.id,
            Inventory.current_qty > 0
        ).scalar() or 0

        physical_units = db.query(func.sum(Inventory.current_qty)).filter(
            Inventory.company_id == company_id,
            Inventory.warehouse_id == wh.id
        ).scalar() or 0

        available_units = db.query(func.sum(Inventory.available_qty)).filter(
            Inventory.company_id == company_id,
            Inventory.warehouse_id == wh.id
        ).scalar() or 0

        # Active allocations assigned to this FC
        active_allocs = db.query(func.sum(AmazonLiveAllocation.allocated_qty - AmazonLiveAllocation.reconciled_qty)).filter(
            AmazonLiveAllocation.company_id == company_id,
            AmazonLiveAllocation.warehouse_id == wh.id,
            AmazonLiveAllocation.closed == False
        ).scalar() or 0

        summary.append({
            "warehouse_id": wh.id,
            "fc_code": wh.code,
            "name": wh.name,
            "total_skus": total_skus,
            "physical_units": int(physical_units),
            "available_units": int(available_units),
            "active_allocations": int(active_allocs)
        })

    return summary


@router.get("/spapi-permissions")
def check_amazon_spapi_permissions(
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """
    Plan A readiness check: inspects company-scoped SP-API env config and probes
    whether GST MTR, Orders, Finances, Fulfilled Shipments, Returns, and Ledger are authorized.
    """
    conn = get_amazon_connection_status(company_id=company_id, db=db)
    if not conn.get("configured"):
        return {
            "connection": conn,
            "permissions": {},
            "mtr_ready": False,
            "message": f"Missing SP-API credentials for {conn.get('company_code')}: {', '.join(conn.get('missing_fields') or [])}",
        }

    client = get_amazon_client(company_id=company_id, db=db)
    if not hasattr(client, "check_spapi_permissions"):
        return {
            "connection": conn,
            "permissions": {},
            "mtr_ready": False,
            "message": "SP-API client not initialized",
        }

    perms = client.check_spapi_permissions()
    mtr_ready = bool(perms.get("gst_mtr_b2c", {}).get("authorized")) and bool(perms.get("gst_mtr_b2b", {}).get("authorized"))
    return {
        "connection": conn,
        "permissions": perms,
        "mtr_ready": mtr_ready,
    }


_HALTE_FC_STOCK_CACHE: Dict[str, Any] = {"ts": 0.0, "data": {}}

_REGIONAL_FC_BY_STATE: Dict[str, set] = {
    "MAHARASHTRA": {"BOM5", "BOM7", "PNQ3", "ISK3"},
    "KARNATAKA": {"BLR4", "BLR7", "BLR8", "BLX1"},
    "KERALA": {"BLR4", "BLR7", "BLR8", "CJB1", "MAA4"},
    "TAMIL NADU": {"MAA4", "CJB1"},
    "GUJARAT": {"AMD2"},
    "WEST BENGAL": {"CCX1", "CCX2", "CCU1"},
    "BIHAR": {"CCX1", "CCX2", "LKO1"},
    "JHARKHAND": {"CCX1", "CCX2", "CCU1"},
    "ODISHA": {"CCX1", "CCX2", "CCU1"},
    "TELANGANA": {"HYD3", "HYD8"},
    "ANDHRA PRADESH": {"HYD3", "HYD8", "MAA4"},
    "UTTAR PRADESH": {"LKO1"},
    "MADHYA PRADESH": {"IDX2"},
    "ASSAM": {"CCX1", "CCX2"},
}


def _get_halte_fc_stock_map() -> Dict[str, Dict[str, int]]:
    """5-minute cached map of UPPER(sku) -> {FC_CODE: sellable_qty} from HalteDB."""
    now_ts = pytime.time()
    if _HALTE_FC_STOCK_CACHE["data"] and (now_ts - _HALTE_FC_STOCK_CACHE["ts"]) < 300:
        return _HALTE_FC_STOCK_CACHE["data"]

    import os
    h_url = (os.getenv("HALTE_DB_URL") or os.getenv("HALTE_SUPABASE_URL") or "").strip()
    if not h_url:
        return {}
    if h_url.startswith("postgres://"):
        h_url = "postgresql://" + h_url[len("postgres://"):]

    try:
        import psycopg2
        conn = psycopg2.connect(h_url, connect_timeout=3)
        cur = conn.cursor()
        cur.execute(
            """
            SELECT UPPER(sku), UPPER(fulfillment_center_id), SUM(fulfillable_quantity)
            FROM inventory
            WHERE condition = 'SELLABLE' AND fulfillable_quantity > 0
              AND sku IS NOT NULL AND fulfillment_center_id IS NOT NULL
            GROUP BY UPPER(sku), UPPER(fulfillment_center_id)
            """
        )
        stock_map: Dict[str, Dict[str, int]] = {}
        for sku_u, fc_u, qty_v in cur.fetchall():
            if sku_u and fc_u:
                stock_map.setdefault(sku_u, {})[fc_u] = int(qty_v or 0)
        cur.close()
        conn.close()
        _HALTE_FC_STOCK_CACHE["data"] = stock_map
        _HALTE_FC_STOCK_CACHE["ts"] = now_ts
        return stock_map
    except Exception as e:
        logger.warning(f"Optional HalteDB FC stock lookup skipped: {e}")
        return _HALTE_FC_STOCK_CACHE["data"] or {}


def _build_pending_afn_hint(
    sku: str,
    state_name: Optional[str],
    fc_stock_map: Dict[str, Dict[str, int]],
) -> Optional[Dict[str, Any]]:
    """
    Classify a Pending/Unshipped AFN order using live Seller Central stock across VSHB vs National FCs
    so cashiers immediately know why an order appears here even when Seller Flex shows fewer orders.
    """
    fc_dict = fc_stock_map.get((sku or "").strip().upper())
    if not fc_dict:
        return None
    vshb_qty = int(fc_dict.get("VSHB", 0))
    other_fcs = {fc: q for fc, q in fc_dict.items() if fc != "VSHB" and q > 0}
    fc_qty = sum(other_fcs.values())

    if vshb_qty == 0 and fc_qty > 0:
        sample_fcs = ", ".join(sorted(other_fcs.keys())[:4])
        more = f" +{len(other_fcs) - 4}" if len(other_fcs) > 4 else ""
        return {
            "code": "NATIONAL_FC_ONLY",
            "label": "National FBA FC Only (Not in Seller Flex)",
            "detail": f"0 in VSHB · {fc_qty} in FCs ({sample_fcs}{more})",
            "vshb_qty": vshb_qty,
            "fc_qty": fc_qty,
        }

    if vshb_qty > 0 and fc_qty == 0:
        return {
            "code": "SELLER_FLEX_ONLY",
            "label": "Likely Seller Flex (VSHB Only)",
            "detail": f"{vshb_qty} in VSHB · 0 in National FCs",
            "vshb_qty": vshb_qty,
            "fc_qty": fc_qty,
        }

    if vshb_qty > 0 and fc_qty > 0:
        st_u = (state_name or "").strip().upper()
        zone_fcs = _REGIONAL_FC_BY_STATE.get(st_u, set())
        local_matches = sorted(fc for fc in other_fcs if fc in zone_fcs)
        if local_matches:
            local_summary = ", ".join(f"{fc}:{other_fcs[fc]}" for fc in local_matches[:2])
            return {
                "code": "LIKELY_NATIONAL_FC",
                "label": "Likely National FC (Pending)",
                "detail": f"Local FC stock ({local_summary}) · VSHB: {vshb_qty}",
                "vshb_qty": vshb_qty,
                "fc_qty": fc_qty,
            }
        return {
            "code": "BOTH_POSSIBLE",
            "label": "Seller Flex or National FC",
            "detail": f"VSHB: {vshb_qty} · National FCs: {fc_qty}",
            "vshb_qty": vshb_qty,
            "fc_qty": fc_qty,
        }
    return None


@router.get("/orders")
def get_amazon_orders(
    date_from: Optional[str] = Query(None, description="YYYY-MM-DD"),
    date_to: Optional[str] = Query(None, description="YYYY-MM-DD"),
    status: Optional[str] = Query(None, description="Shipped, Pending, Unshipped, Cancelled, Returned"),
    network: Optional[str] = Query(None, description="AFN or MFN"),
    warehouse_id: Optional[int] = Query(None),
    search: Optional[str] = Query(None),
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
):
    """
    Daily view endpoint for Amazon orders (latest on top) filtered by date interval,
    fulfillment channel, warehouse/FC, status, or search term.
    """
    effective_dt = func.coalesce(
        AmazonLiveAllocation.order_date,
        AmazonLiveAllocation.shipment_date,
        AmazonLiveAllocation.invoice_date,
        AmazonLiveAllocation.created_at,
    )

    q = db.query(AmazonLiveAllocation).filter(
        AmazonLiveAllocation.company_id == company_id,
    )

    if date_from:
        try:
            df = datetime.strptime(date_from.strip(), "%Y-%m-%d").date()
            q = q.filter(effective_dt >= datetime.combine(df, time.min))
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date_from format; expected YYYY-MM-DD")
    if date_to:
        try:
            dt = datetime.strptime(date_to.strip(), "%Y-%m-%d").date()
            q = q.filter(effective_dt <= datetime.combine(dt, time.max))
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date_to format; expected YYYY-MM-DD")

    if status:
        st_u = status.strip().upper()
        if st_u == "SHIPPED":
            q = q.filter(AmazonLiveAllocation.status == "Shipped")
        elif st_u == "PENDING":
            q = q.filter(AmazonLiveAllocation.status == "Pending")
        elif st_u == "UNSHIPPED":
            q = q.filter(AmazonLiveAllocation.status == "Unshipped")
        elif st_u == "CANCELLED":
            q = q.filter(AmazonLiveAllocation.status == "Cancelled")
        elif st_u == "RETURNED":
            q = q.filter(AmazonLiveAllocation.status.in_(["Returned", "Refunded"]))
    else:
        # Exclude child refund rows from the default Orders view (Returns has its own daily tab)
        q = q.filter(
            or_(
                AmazonLiveAllocation.amazon_line_item_id.is_(None),
                ~AmazonLiveAllocation.amazon_line_item_id.ilike("%_REF%"),
            )
        )

    if network and network.strip().upper() in ("AFN", "MFN"):
        q = q.filter(AmazonLiveAllocation.amazon_network_at_allocation == network.strip().upper())

    if warehouse_id:
        q = q.filter(AmazonLiveAllocation.warehouse_id == warehouse_id)

    if search and search.strip():
        s_term = f"%{search.strip()}%"
        q = q.filter(
            or_(
                AmazonLiveAllocation.order_id.ilike(s_term),
                AmazonLiveAllocation.invoice_number.ilike(s_term),
                AmazonLiveAllocation.sku.ilike(s_term),
                AmazonLiveAllocation.party_name.ilike(s_term),
                AmazonLiveAllocation.state_name.ilike(s_term),
            )
        )

    rows = q.order_by(effective_dt.desc().nulls_last(), AmazonLiveAllocation.id.desc()).limit(2500).all()

    whs = db.query(Warehouse).filter(Warehouse.company_id == company_id).order_by(Warehouse.code.asc()).all()
    wh_map = {w.id: w for w in whs}
    has_vshb = any((w.code or "").upper() == "VSHB" for w in whs)
    prod_rows = db.query(Product.sku, Product.name, Product.hsn, Product.default_gst_rate).filter(Product.company_id == company_id).order_by(Product.sku.asc()).all()
    prod_map = {p.sku.strip().upper(): p.name for p in prod_rows if p.sku}
    fc_stock_map = _get_halte_fc_stock_map() if has_vshb else {}

    latest_sync = (
        db.query(AmazonSyncLog)
        .filter(AmazonSyncLog.company_id == company_id)
        .order_by(AmazonSyncLog.id.desc())
        .first()
    )
    max_order_dt = db.query(func.max(AmazonLiveAllocation.order_date)).filter(
        AmazonLiveAllocation.company_id == company_id
    ).scalar()

    orders_out = []
    for a in rows:
        wh = wh_map.get(a.warehouse_id)
        wh_code = wh.code if wh else None
        eff = a.order_date or a.shipment_date or a.invoice_date or a.created_at
        st_val = a.status.value if hasattr(a.status, "value") else str(a.status or "")
        net_val = (
            a.amazon_network_at_allocation.value
            if hasattr(a.amazon_network_at_allocation, "value")
            else str(a.amazon_network_at_allocation or "")
        )
        inv_u = (a.invoice_number or "").strip().upper()
        hint = None
        if (
            has_vshb
            and (net_val or "AFN") == "AFN"
            and st_val.lower() in ("pending", "unshipped")
            and not inv_u.startswith("VSHB-")
            and (not wh_code or wh_code.upper() == "VSHB")
        ):
            hint = _build_pending_afn_hint(a.sku, a.state_name, fc_stock_map)

        orders_out.append({
            "id": a.id,
            "order_id": a.order_id,
            "amazon_line_item_id": a.amazon_line_item_id,
            "sku": a.sku,
            "product_name": prod_map.get((a.sku or "").strip().upper()) or a.sku,
            "warehouse_id": a.warehouse_id,
            "warehouse_code": wh_code,
            "warehouse_name": wh.name if wh else None,
            "network": net_val or "AFN",
            "qty": int(a.allocated_qty if a.allocated_qty is not None else (a.reconciled_qty or 0)),
            "status": st_val,
            "closed": bool(a.closed),
            "invoice_number": a.invoice_number,
            "order_date": a.order_date.isoformat() if a.order_date else None,
            "shipment_date": a.shipment_date.isoformat() if a.shipment_date else None,
            "invoice_date": a.invoice_date.isoformat() if a.invoice_date else None,
            "effective_date": eff.isoformat() if eff else None,
            "gross_amount": float(a.gross_amount) if a.gross_amount is not None else None,
            "tax_amount": float(a.tax_amount) if a.tax_amount is not None else None,
            "net_amount": float(a.net_amount) if a.net_amount is not None else None,
            "party_name": a.party_name,
            "state_name": a.state_name,
            "hsn_code": a.hsn_code,
            "customer_gstin": a.customer_gstin,
            "fulfillment_hint": hint,
        })

    return {
        "orders": orders_out,
        "count": len(orders_out),
        "latest_order_date": max_order_dt.isoformat() if max_order_dt else None,
        "last_spapi_sync": latest_sync.sync_start_time.isoformat() if latest_sync and latest_sync.sync_start_time else None,
        "warehouses": [{"id": w.id, "code": w.code, "name": w.name} for w in whs],
        "products": [
            {
                "sku": p.sku,
                "name": p.name,
                "hsn": p.hsn or "",
                "gst_rate": float(p.default_gst_rate if p.default_gst_rate is not None else 18.0),
            }
            for p in prod_rows if p.sku
        ],
    }


class AmazonOrderPayload(BaseModel):
    order_id: str
    sku: str
    warehouse_id: Optional[int] = None
    network: str = "AFN"
    status: str = "Shipped"
    qty: int = 1
    invoice_number: Optional[str] = None
    order_date: Optional[str] = None
    invoice_date: Optional[str] = None
    shipment_date: Optional[str] = None
    gross_amount: Optional[float] = None
    tax_amount: Optional[float] = None
    net_amount: Optional[float] = None
    party_name: Optional[str] = None
    state_name: Optional[str] = None
    hsn_code: Optional[str] = None
    customer_gstin: Optional[str] = None
    closed: Optional[bool] = None


def _parse_iso_dt_nullable(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not str(raw).strip():
        return None
    s = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(s, fmt)
            except ValueError:
                continue
        raise HTTPException(status_code=400, detail=f"Invalid datetime format: {raw}")


def _resolve_status_enum(raw_status: Optional[str]) -> AllocationStatus:
    s = (raw_status or "Shipped").strip().lower()
    mapping = {
        "shipped": AllocationStatus.SHIPPED,
        "pending": AllocationStatus.PENDING,
        "unshipped": AllocationStatus.UNSHIPPED,
        "cancelled": AllocationStatus.CANCELLED,
        "canceled": AllocationStatus.CANCELLED,
        "returned": AllocationStatus.RETURNED,
        "refunded": AllocationStatus.REFUNDED,
    }
    if s not in mapping:
        raise HTTPException(status_code=400, detail=f"Unsupported order status: {raw_status}")
    return mapping[s]


def _serialize_amazon_order(a: AmazonLiveAllocation, wh_map: dict, prod_map: dict) -> dict:
    wh = wh_map.get(a.warehouse_id)
    eff = a.order_date or a.shipment_date or a.invoice_date or a.created_at
    st_val = a.status.value if hasattr(a.status, "value") else str(a.status or "")
    net_val = (
        a.amazon_network_at_allocation.value
        if hasattr(a.amazon_network_at_allocation, "value")
        else str(a.amazon_network_at_allocation or "")
    )
    return {
        "id": a.id,
        "order_id": a.order_id,
        "amazon_line_item_id": a.amazon_line_item_id,
        "sku": a.sku,
        "product_name": prod_map.get((a.sku or "").strip().upper()) or a.sku,
        "warehouse_id": a.warehouse_id,
        "warehouse_code": wh.code if wh else None,
        "warehouse_name": wh.name if wh else None,
        "network": net_val or "AFN",
        "qty": int(a.allocated_qty if a.allocated_qty is not None else (a.reconciled_qty or 0)),
        "status": st_val,
        "closed": bool(a.closed),
        "invoice_number": a.invoice_number,
        "order_date": a.order_date.isoformat() if a.order_date else None,
        "shipment_date": a.shipment_date.isoformat() if a.shipment_date else None,
        "invoice_date": a.invoice_date.isoformat() if a.invoice_date else None,
        "effective_date": eff.isoformat() if eff else None,
        "gross_amount": float(a.gross_amount) if a.gross_amount is not None else None,
        "tax_amount": float(a.tax_amount) if a.tax_amount is not None else None,
        "net_amount": float(a.net_amount) if a.net_amount is not None else None,
        "party_name": a.party_name,
        "state_name": a.state_name,
        "hsn_code": a.hsn_code,
        "customer_gstin": a.customer_gstin,
    }


def _compute_amounts_with_gst(
    status_enum: AllocationStatus,
    gross_in: Optional[float],
    tax_in: Optional[float],
    net_in: Optional[float],
    gst_rate: float,
):
    if status_enum == AllocationStatus.CANCELLED:
        return 0.0, 0.0, 0.0
    sign = -1.0 if status_enum in (AllocationStatus.RETURNED, AllocationStatus.REFUNDED) else 1.0
    gross_v = float(gross_in) if gross_in is not None else None
    tax_v = float(tax_in) if tax_in is not None else None
    net_v = float(net_in) if net_in is not None else None

    if net_v is not None and gross_v is None:
        gross_v = round(abs(net_v) / (1.0 + (gst_rate / 100.0)), 2) if gst_rate > 0 else round(abs(net_v), 2)
        tax_v = round(abs(net_v) - gross_v, 2)
    elif gross_v is not None and net_v is None:
        tax_v = round(abs(gross_v) * (gst_rate / 100.0), 2) if tax_v is None else round(abs(tax_v), 2)
        net_v = round(abs(gross_v) + tax_v, 2)
    elif gross_v is not None and net_v is not None and tax_v is None:
        tax_v = round(abs(net_v) - abs(gross_v), 2)

    if gross_v is None and tax_v is None and net_v is None:
        return None, None, None

    g_abs = round(abs(gross_v or 0.0), 2)
    t_abs = round(abs(tax_v or 0.0), 2)
    n_abs = round(abs(net_v if net_v is not None else (g_abs + t_abs)), 2)
    return sign * g_abs, sign * t_abs, sign * n_abs


@router.post("/orders")
def create_amazon_order(
    payload: AmazonOrderPayload,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Manually add an Amazon order/invoice row reflected immediately in Orders & all Reports."""
    order_id = (payload.order_id or "").strip()
    sku = " ".join((payload.sku or "").strip().upper().split())
    if not order_id or not sku:
        raise HTTPException(status_code=400, detail="Order ID and SKU are required.")

    status_enum = _resolve_status_enum(payload.status)
    network_enum = AmazonNetworkType.MFN if (payload.network or "").strip().upper() == "MFN" else AmazonNetworkType.AFN

    prod = db.query(Product).filter(Product.company_id == company_id, func.upper(Product.sku) == sku).first()
    canonical_sku = prod.sku if prod else sku
    gst_rate = float(prod.default_gst_rate) if (prod and prod.default_gst_rate is not None) else 18.0

    wh_id = payload.warehouse_id
    if not wh_id:
        default_wh = (
            db.query(Warehouse)
            .filter(Warehouse.company_id == company_id, Warehouse.status == "ACTIVE")
            .order_by(Warehouse.id.asc())
            .first()
        )
        wh_id = default_wh.id if default_wh else None

    o_dt = _parse_iso_dt_nullable(payload.order_date) or datetime.utcnow().replace(microsecond=0)
    s_dt = _parse_iso_dt_nullable(payload.shipment_date)
    i_dt = _parse_iso_dt_nullable(payload.invoice_date) or s_dt or o_dt
    inv_no = (payload.invoice_number or "").strip() or None
    if status_enum in (AllocationStatus.SHIPPED, AllocationStatus.RETURNED) and not s_dt:
        s_dt = i_dt

    g_amt, t_amt, n_amt = _compute_amounts_with_gst(
        status_enum, payload.gross_amount, payload.tax_amount, payload.net_amount, gst_rate
    )
    qty_val = max(0, int(payload.qty or 0))
    is_closed = bool(payload.closed) if payload.closed is not None else bool(inv_no or status_enum == AllocationStatus.CANCELLED)

    line_item_id = f"MANUAL_{int(pytime.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    if status_enum in (AllocationStatus.RETURNED, AllocationStatus.REFUNDED):
        line_item_id = f"{line_item_id}_REF"

    alloc = AmazonLiveAllocation(
        company_id=company_id,
        order_id=order_id,
        amazon_line_item_id=line_item_id,
        sku=canonical_sku,
        warehouse_id=wh_id,
        amazon_network_at_allocation=network_enum,
        allocated_qty=qty_val,
        reconciled_qty=qty_val if is_closed else 0,
        status=status_enum,
        closed=is_closed,
        order_date=o_dt,
        invoice_number=inv_no,
        invoice_date=i_dt,
        shipment_date=s_dt,
        gross_amount=g_amt,
        tax_amount=t_amt,
        net_amount=n_amt,
        party_name=(payload.party_name or "").strip() or None,
        state_name=(payload.state_name or "").strip() or None,
        hsn_code=(payload.hsn_code or "").strip() or (prod.hsn if prod else None),
        customer_gstin=(payload.customer_gstin or "").strip() or None,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    db.add(alloc)
    db.flush()
    AuditLogService.log(
        db,
        company_id=company_id,
        entity_type="AmazonOrder",
        entity_id=alloc.id,
        event_type="AMAZON_ORDER_MANUAL_CREATE",
        message=f"Added Amazon order {order_id} ({canonical_sku}, {status_enum.value}, Inv: {inv_no or 'Pending'})",
        metadata={"order_id": order_id, "sku": canonical_sku, "user_id": getattr(current_user, "id", None)},
    )
    db.commit()
    db.refresh(alloc)

    wh_map = {w.id: w for w in db.query(Warehouse).filter(Warehouse.company_id == company_id).all()}
    prod_map = {p.sku.strip().upper(): p.name for p in db.query(Product.sku, Product.name).filter(Product.company_id == company_id).all() if p.sku}
    return {"success": True, "order": _serialize_amazon_order(alloc, wh_map, prod_map)}


@router.put("/orders/{alloc_id}")
def update_amazon_order(
    alloc_id: int,
    payload: AmazonOrderPayload,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Edit any report/order field on an Amazon order row and lock it from sync overwrites."""
    alloc = db.query(AmazonLiveAllocation).filter(
        AmazonLiveAllocation.id == alloc_id,
        AmazonLiveAllocation.company_id == company_id,
    ).first()
    if not alloc:
        raise HTTPException(status_code=404, detail="Amazon order not found")

    order_id = (payload.order_id or "").strip()
    sku = " ".join((payload.sku or "").strip().upper().split())
    if not order_id or not sku:
        raise HTTPException(status_code=400, detail="Order ID and SKU are required.")

    status_enum = _resolve_status_enum(payload.status)
    network_enum = AmazonNetworkType.MFN if (payload.network or "").strip().upper() == "MFN" else AmazonNetworkType.AFN
    prod = db.query(Product).filter(Product.company_id == company_id, func.upper(Product.sku) == sku).first()
    canonical_sku = prod.sku if prod else sku
    gst_rate = float(prod.default_gst_rate) if (prod and prod.default_gst_rate is not None) else 18.0

    o_dt = _parse_iso_dt_nullable(payload.order_date) or alloc.order_date
    i_dt = _parse_iso_dt_nullable(payload.invoice_date)
    s_dt = _parse_iso_dt_nullable(payload.shipment_date)
    inv_no = (payload.invoice_number or "").strip() or None
    if status_enum in (AllocationStatus.SHIPPED, AllocationStatus.RETURNED) and not s_dt:
        s_dt = i_dt or o_dt

    g_amt, t_amt, n_amt = _compute_amounts_with_gst(
        status_enum, payload.gross_amount, payload.tax_amount, payload.net_amount, gst_rate
    )
    qty_val = max(0, int(payload.qty or 0))
    prev_status = alloc.status.value if hasattr(alloc.status, "value") else str(alloc.status or "")

    alloc.order_id = order_id
    alloc.sku = canonical_sku
    if payload.warehouse_id:
        alloc.warehouse_id = payload.warehouse_id
    alloc.amazon_network_at_allocation = network_enum
    alloc.allocated_qty = qty_val
    alloc.status = status_enum
    alloc.invoice_number = inv_no
    alloc.order_date = o_dt
    alloc.invoice_date = i_dt
    alloc.shipment_date = s_dt
    alloc.gross_amount = g_amt
    alloc.tax_amount = t_amt
    alloc.net_amount = n_amt
    alloc.party_name = (payload.party_name or "").strip() or None
    alloc.state_name = (payload.state_name or "").strip() or None
    alloc.hsn_code = (payload.hsn_code or "").strip() or alloc.hsn_code or (prod.hsn if prod else None)
    alloc.customer_gstin = (payload.customer_gstin or "").strip() or None
    alloc.closed = bool(payload.closed) if payload.closed is not None else True
    alloc.updated_at = datetime.utcnow()

    if prev_status != status_enum.value:
        db.add(AmazonOrderEventLog(
            allocation_id=alloc.id,
            previous_status=prev_status,
            new_status=status_enum.value,
            timestamp=datetime.utcnow(),
        ))

    AuditLogService.log(
        db,
        company_id=company_id,
        entity_type="AmazonOrder",
        entity_id=alloc.id,
        event_type="AMAZON_ORDER_MANUAL_EDIT",
        message=f"Edited Amazon order {order_id} ({canonical_sku}, {status_enum.value}, Inv: {inv_no or 'None'}, Net: {n_amt})",
        metadata={"order_id": order_id, "sku": canonical_sku, "user_id": getattr(current_user, "id", None)},
    )
    db.commit()
    db.refresh(alloc)

    wh_map = {w.id: w for w in db.query(Warehouse).filter(Warehouse.company_id == company_id).all()}
    prod_map = {p.sku.strip().upper(): p.name for p in db.query(Product.sku, Product.name).filter(Product.company_id == company_id).all() if p.sku}
    return {"success": True, "order": _serialize_amazon_order(alloc, wh_map, prod_map)}


@router.delete("/orders/{alloc_id}")
def delete_amazon_order(
    alloc_id: int,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Delete an Amazon order row so it is removed from Amazon Orders and all Reports."""
    alloc = db.query(AmazonLiveAllocation).filter(
        AmazonLiveAllocation.id == alloc_id,
        AmazonLiveAllocation.company_id == company_id,
    ).first()
    if not alloc:
        raise HTTPException(status_code=404, detail="Amazon order not found")

    oid, sku, inv = alloc.order_id, alloc.sku, alloc.invoice_number
    db.query(AmazonOrderEventLog).filter(AmazonOrderEventLog.allocation_id == alloc.id).delete()
    db.delete(alloc)
    AuditLogService.log(
        db,
        company_id=company_id,
        entity_type="AmazonOrder",
        entity_id=alloc_id,
        event_type="AMAZON_ORDER_MANUAL_DELETE",
        message=f"Deleted Amazon order {oid} ({sku}, Inv: {inv or 'None'})",
        metadata={"order_id": oid, "sku": sku, "invoice_number": inv, "user_id": getattr(current_user, "id", None)},
    )
    db.commit()
    return {"success": True, "deleted_id": alloc_id, "order_id": oid}
