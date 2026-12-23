from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func, text
from datetime import datetime, date

from app.models.db import get_db
from app.models.schema import (
    Company, Product, Warehouse, Inventory, InventoryMovement, AmazonSyncLog, 
    Alert, JobExecutionLog, Sale, SaleItem, SalesReturn, DeliveryChallan, FCDispatch,
    FCReturn, ServiceRecord
)
from app.models.accounting_schema import AccountingExportBatch
from app.api.dependencies import get_current_company_id

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])

def get_alert_severity(alert_type: str) -> str:
    alert_type_lower = alert_type.lower()
    if "negative" in alert_type_lower or "error" in alert_type_lower:
        return "CRITICAL"
    if "low" in alert_type_lower or "warning" in alert_type_lower:
        return "WARNING"
    return "INFO"

@router.get("/stats")
def get_dashboard_metrics(company_id: int = Depends(get_current_company_id), db: Session = Depends(get_db)):
    """
    Returns KPI metrics and System Health for the Overview Dashboard.
    Batches KPI aggregations into minimal SQL round-trips for fast startup over remote DBs.
    """
    today_start = datetime.combine(date.today(), datetime.min.time())
    tomorrow_start = datetime.combine(date.today(), datetime.max.time())

    # 1. All scalar KPIs + stock health counts in a single SQL round-trip
    kpi_sql = text("""
        WITH prod_stock AS (
            SELECT p.id, p.min_stock_level, COALESCE(SUM(i.current_qty), 0) AS total_qty
            FROM products p
            LEFT JOIN inventory i ON i.product_id = p.id AND i.company_id = :cid
            WHERE p.company_id = :cid
            GROUP BY p.id, p.min_stock_level
        )
        SELECT
            (SELECT COUNT(*) FROM products WHERE company_id = :cid) AS total_products,
            (SELECT COUNT(*) FROM warehouses WHERE company_id = :cid) AS total_warehouses,
            (SELECT COALESCE(SUM(current_qty), 0) FROM inventory WHERE company_id = :cid) AS total_inventory,
            (SELECT COUNT(*) FROM prod_stock WHERE total_qty < 0) AS negative_stock_count,
            (SELECT COUNT(*) FROM prod_stock WHERE total_qty >= 0 AND min_stock_level > 0 AND total_qty < min_stock_level) AS low_stock_count,
            (SELECT COUNT(*) FROM inventory_movements WHERE company_id = :cid AND timestamp >= :t_start AND timestamp <= :t_end) AS today_updates,
            (SELECT COUNT(*) FROM alerts WHERE company_id = :cid AND is_resolved = false) AS active_alerts,
            (SELECT COALESCE(SUM(grand_total), 0) FROM sales WHERE company_id = :cid AND status = 'Completed' AND sale_date >= :t_start AND sale_date <= :t_end) AS pos_revenue_today,
            (SELECT COUNT(*) FROM sales WHERE company_id = :cid AND status = 'Completed' AND sale_date >= :t_start AND sale_date <= :t_end) AS pos_sales_count_today,
            (SELECT COALESCE(SUM(si.quantity), 0) FROM sale_items si JOIN sales s ON s.id = si.sale_id WHERE s.company_id = :cid AND s.status = 'Completed' AND s.sale_date >= :t_start AND s.sale_date <= :t_end) AS pos_products_sold_today,
            (SELECT COUNT(*) FROM sales_returns WHERE company_id = :cid AND status = 'Completed' AND created_at >= :t_start AND created_at <= :t_end) AS sales_returns_today,
            (SELECT COALESCE(SUM(grand_total), 0) FROM sales_returns WHERE company_id = :cid AND status = 'Completed' AND created_at >= :t_start AND created_at <= :t_end) AS sales_return_value_today,
            (SELECT COUNT(*) FROM sales_returns WHERE company_id = :cid AND status = 'Draft') AS pending_sales_returns,
            (SELECT COUNT(*) FROM delivery_challans WHERE company_id = :cid AND created_at >= :t_start AND created_at <= :t_end) AS challans_today,
            (SELECT COUNT(*) FROM fc_dispatches WHERE company_id = :cid AND dispatch_status = 'Draft') AS pending_dispatches,
            (SELECT COUNT(*) FROM amazon_sync_logs WHERE company_id = :cid AND status = 'Failed') AS failed_amazon_syncs,
            (SELECT COUNT(*) FROM acc_export_batches WHERE company_id = :cid AND status = 'Queued') AS pending_accounting_exports,
            (SELECT MAX(timestamp) FROM inventory_movements WHERE company_id = :cid AND source = 'Upload') AS latest_upload_ts,
            (SELECT MAX(start_time) FROM job_execution_logs WHERE company_id = :cid AND job_name LIKE 'Midnight Snapshot%') AS last_snapshot_time,
            (SELECT MAX(start_time) FROM job_execution_logs WHERE company_id = :cid AND job_name LIKE 'Daily Replenishment Report%') AS last_replenishment_report,
            (SELECT EXISTS(SELECT 1 FROM (SELECT status FROM job_execution_logs WHERE company_id = :cid ORDER BY start_time DESC LIMIT 10) rj WHERE status = 'Failed')) AS has_failed_job
    """)
    row = db.execute(kpi_sql, {"cid": company_id, "t_start": today_start, "t_end": tomorrow_start}).mappings().first()

    # 2. Latest Amazon Sync Log row
    latest_amazon_sync = (
        db.query(AmazonSyncLog)
        .filter(AmazonSyncLog.company_id == company_id)
        .order_by(AmazonSyncLog.sync_start_time.desc())
        .first()
    )

    amazon_sync_data = None
    if latest_amazon_sync:
        amazon_sync_data = {
            "sync_start_time": latest_amazon_sync.sync_start_time.isoformat() if latest_amazon_sync.sync_start_time else None,
            "status": latest_amazon_sync.status,
            "orders_processed": latest_amazon_sync.orders_processed,
            "movements_created": latest_amazon_sync.movements_created,
            "skipped_duplicates": latest_amazon_sync.skipped_duplicates,
            "failed_items": latest_amazon_sync.failed_items,
            "unknown_skus": latest_amazon_sync.unknown_skus,
            "next_token": latest_amazon_sync.next_token,
            "errors": latest_amazon_sync.errors,
        }

    latest_upload_ts = row["latest_upload_ts"] if row else None
    last_snapshot_time = row["last_snapshot_time"] if row else None
    last_replen_time = row["last_replenishment_report"] if row else None
    scheduler_status = "Warning" if (row and row["has_failed_job"]) else "Healthy"

    return {
        "kpis": {
            "total_products": int(row["total_products"] or 0) if row else 0,
            "total_warehouses": int(row["total_warehouses"] or 0) if row else 0,
            "total_inventory": int(row["total_inventory"] or 0) if row else 0,
            "negative_stock_products": int(row["negative_stock_count"] or 0) if row else 0,
            "low_stock_products": int(row["low_stock_count"] or 0) if row else 0,
            "todays_inventory_updates": int(row["today_updates"] or 0) if row else 0,
            "active_alerts": int(row["active_alerts"] or 0) if row else 0,
            "pos_revenue_today": float(row["pos_revenue_today"] or 0) if row else 0,
            "pos_sales_count_today": int(row["pos_sales_count_today"] or 0) if row else 0,
            "pos_products_sold_today": int(row["pos_products_sold_today"] or 0) if row else 0,
            "sales_returns_today": int(row["sales_returns_today"] or 0) if row else 0,
            "sales_return_value_today": float(row["sales_return_value_today"] or 0.0) if row else 0.0,
            "pending_sales_returns": int(row["pending_sales_returns"] or 0) if row else 0,
            "challans_today": int(row["challans_today"] or 0) if row else 0,
            "pending_dispatches": int(row["pending_dispatches"] or 0) if row else 0,
            "failed_amazon_syncs": int(row["failed_amazon_syncs"] or 0) if row else 0,
            "pending_accounting_exports": int(row["pending_accounting_exports"] or 0) if row else 0,
        },
        "health": {
            "amazon_sync": amazon_sync_data,
            "latest_inventory_upload": latest_upload_ts.isoformat() if latest_upload_ts else None,
            "scheduler_status": scheduler_status,
            "last_snapshot_time": last_snapshot_time.isoformat() if last_snapshot_time else None,
            "last_replenishment_report": last_replen_time.isoformat() if last_replen_time else None,
        },
    }

@router.get("/feed")
def get_recent_activity(company_id: int = Depends(get_current_company_id), db: Session = Depends(get_db)):
    """
    Returns latest activities for the dashboard activity feed across multiple operational tables
    in a single UNION ALL SQL query.
    """
    feed_sql = text("""
        SELECT id, ts, kind, ref_str, extra_num, extra_status FROM (
            (SELECT 'inv_' || im.id AS id, im.timestamp AS ts, 'inv' AS kind,
                    COALESCE(p.sku, '') AS ref_str, COALESCE(im.qty_changed, 0) AS extra_num, '' AS extra_status
             FROM inventory_movements im
             LEFT JOIN products p ON p.id = im.product_id
             WHERE im.company_id = :cid AND im.source = 'Upload'
             ORDER BY im.timestamp DESC LIMIT 5)
            UNION ALL
            (SELECT 'disp_' || id AS id, created_at AS ts, 'disp' AS kind,
                    COALESCE(dispatch_number, '') AS ref_str, 0 AS extra_num, '' AS extra_status
             FROM fc_dispatches WHERE company_id = :cid
             ORDER BY created_at DESC LIMIT 5)
            UNION ALL
            (SELECT 'ret_' || id AS id, created_at AS ts, 'ret' AS kind,
                    COALESCE(return_number, '') AS ref_str, 0 AS extra_num, '' AS extra_status
             FROM fc_returns WHERE company_id = :cid AND status = 'Completed'
             ORDER BY created_at DESC LIMIT 5)
            UNION ALL
            (SELECT 'sync_' || id AS id, sync_start_time AS ts, 'sync' AS kind,
                    '' AS ref_str, COALESCE(orders_processed, 0) AS extra_num, COALESCE(status, '') AS extra_status
             FROM amazon_sync_logs WHERE company_id = :cid
             ORDER BY sync_start_time DESC LIMIT 5)
            UNION ALL
            (SELECT 'srv_' || id AS id, created_at AS ts, 'srv' AS kind,
                    COALESCE(service_number, '') AS ref_str, 0 AS extra_num, COALESCE(customer_name_snapshot, '') AS extra_status
             FROM service_records WHERE company_id = :cid AND status = 'Completed'
             ORDER BY created_at DESC LIMIT 5)
        ) combined
        WHERE ts IS NOT NULL
        ORDER BY ts DESC
        LIMIT 15
    """)
    rows = db.execute(feed_sql, {"cid": company_id}).mappings().all()
    activity_feed = []
    for r in rows:
        kind = r["kind"]
        if kind == "inv":
            activity_feed.append({
                "id": r["id"], "timestamp": r["ts"], "type": "Inventory Upload",
                "description": f"Inventory updated via Excel upload for {r['ref_str']}",
                "status": "Success", "metadata": {"sku": r["ref_str"], "qty_changed": r["extra_num"]},
            })
        elif kind == "disp":
            activity_feed.append({
                "id": r["id"], "timestamp": r["ts"], "type": "Dispatch Created",
                "description": f"Dispatch {r['ref_str']} created",
                "status": "Success", "metadata": {"dispatch_number": r["ref_str"]},
            })
        elif kind == "ret":
            activity_feed.append({
                "id": r["id"], "timestamp": r["ts"], "type": "Return Completed",
                "description": f"Return {r['ref_str']} marked as completed",
                "status": "Success", "metadata": {"return_number": r["ref_str"]},
            })
        elif kind == "sync":
            activity_feed.append({
                "id": r["id"], "timestamp": r["ts"], "type": "Amazon Sync",
                "description": f"Amazon Sync: {r['extra_num']} orders processed",
                "status": "Success" if r["extra_status"] == "Success" else "Warning",
                "metadata": {"status": r["extra_status"]},
            })
        elif kind == "srv":
            activity_feed.append({
                "id": r["id"], "timestamp": r["ts"], "type": "Service Completed",
                "description": f"Service {r['ref_str']} completed for {r['extra_status']}",
                "status": "Success", "metadata": {"service_number": r["ref_str"]},
            })

    return {"recent_activity": activity_feed}

@router.get("/alerts")
def get_active_alerts(company_id: int = Depends(get_current_company_id), db: Session = Depends(get_db)):
    """
    Returns active alerts for the dashboard with severity.
    """
    recent_alerts = db.query(Alert).filter(Alert.company_id == company_id, Alert.is_resolved == False).order_by(Alert.timestamp.desc()).limit(10).all()
    alerts_feed = [
        {
            "id": a.id, 
            "type": a.alert_type, 
            "message": a.message, 
            "timestamp": a.timestamp,
            "resolved": a.is_resolved,
            "severity": get_alert_severity(a.alert_type)
        } for a in recent_alerts
    ]
    return {"recent_alerts": alerts_feed}

@router.put("/alerts/{alert_id}/resolve")
def resolve_alert(alert_id: int, company_id: int = Depends(get_current_company_id), db: Session = Depends(get_db)):
    alert = db.query(Alert).filter(Alert.id == alert_id, Alert.company_id == company_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
        
    alert.is_resolved = True
    db.commit()
    return {"message": "Alert marked as resolved", "id": alert_id}
