import csv
import io
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_company_id, get_current_user
from app.models.db import get_db
from app.models.schema import User
from app.services.halte_reconciliation_service import HalteReconciliationService
from app.services.halte_inventory_sync_service import (
    HalteInventorySyncService,
    get_latest_stock_crosscheck,
)
from app.utils.date_utils import parse_date_param

router = APIRouter(prefix="/halte-reconciliation", tags=["HalteDB Reconciliation"])


class ImportAmazonRequest(BaseModel):
    order_ids: Optional[List[str]] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None


@router.get("/audit")
def get_reconciliation_audit(
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    channel: Optional[str] = Query(None, description="AMAZON, WEBSITE, or ALL"),
    company_id: int = Depends(get_current_company_id),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        d_from = parse_date_param(date_from)
        d_to = parse_date_param(date_to)
        ch = None if (not channel or channel.upper() == "ALL") else channel
        return HalteReconciliationService.reconcile_sales(
            db=db,
            company_id=company_id,
            date_from=d_from,
            date_to=d_to,
            channel_filter=ch,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"HalteDB audit failed: {str(e)}")


@router.post("/import-amazon")
def import_missing_amazon(
    payload: ImportAmazonRequest,
    company_id: int = Depends(get_current_company_id),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        d_from = parse_date_param(payload.date_from)
        d_to = parse_date_param(payload.date_to)
        return HalteReconciliationService.import_missing_amazon_orders(
            db=db,
            company_id=company_id,
            order_ids=payload.order_ids,
            date_from=d_from,
            date_to=d_to,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Import failed: {str(e)}")


@router.get("/export-csv")
def export_discrepancies_csv(
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    channel: Optional[str] = Query(None),
    company_id: int = Depends(get_current_company_id),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        d_from = parse_date_param(date_from)
        d_to = parse_date_param(date_to)
        ch = None if (not channel or channel.upper() == "ALL") else channel
        res = HalteReconciliationService.reconcile_sales(
            db=db,
            company_id=company_id,
            date_from=d_from,
            date_to=d_to,
            channel_filter=ch,
        )
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow([
            "Order ID", "Sales Channel", "Fulfillment", "Issue",
            "Order Date", "HalteDB Status", "ERP Status",
            "Qty", "Amount", "City", "State", "SKUs"
        ])
        for d in res["discrepancies"]:
            writer.writerow([
                d["order_id"],
                d["sales_channel"],
                d["fulfillment_channel"],
                d["issue"],
                (d["purchase_date"] or "")[:10],
                d["halte_status"],
                d["erp_status"],
                d["total_qty"],
                f"{d['total_amount']:.2f}",
                d["ship_city"] or "",
                d["ship_state"] or "",
                d["sku_summary"],
            ])
        return Response(
            content=out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=HalteDB_Missing_Sales_Audit.csv"},
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Export failed: {str(e)}")


@router.get("/stock-audit")
def get_halte_stock_audit(
    cached: bool = Query(False, description="Return latest scheduled cross-check snapshot if available"),
    company_id: int = Depends(get_current_company_id),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        if cached:
            latest = get_latest_stock_crosscheck(db=db, company_id=company_id)
            if latest:
                return {"cached": True, **latest}
        res = HalteInventorySyncService.compare_warehouse_stock(company_id=company_id)
        return {"cached": False, **res}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"HalteDB stock cross-check failed: {str(e)}")


@router.post("/stock-align")
def align_halte_stock(
    dry_run: bool = Query(False),
    company_id: int = Depends(get_current_company_id),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return HalteInventorySyncService.align_warehouse_stock(
            company_id=company_id,
            dry_run=dry_run,
            user_id=current_user.id,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"HalteDB stock alignment failed: {str(e)}")
