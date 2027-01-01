from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload
from typing import Optional
from app.models.db import get_db
from app.api.dependencies import get_current_user, get_current_company_id
from app.services.fc_dispatch_service import FCDispatchService, FCDispatchBatchRequest
from app.services.fc_scheduler import generate_45_day_return_recommendations
from app.models.schema import User, FCDispatch, Warehouse, Inventory, Product, StockTransfer, CompanyUser
from app.core.features import is_admin_role

router = APIRouter(prefix="/fc-dispatches", tags=["FC Dispatches"])

@router.post("/")
def create_batch_dispatch(
    request: FCDispatchBatchRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id)
):
    """Create single or batch dispatch to Fulfillment Centers"""
        
    try:
        user_id = current_user.id if current_user else 1
        dispatches = FCDispatchService.create_batch_dispatch(db, company_id, request, user_id)
        db.commit()
        return {"message": f"Successfully created {len(dispatches)} dispatches", "dispatches": [{"id": d.id, "dispatch_number": d.dispatch_number} for d in dispatches]}
    except HTTPException:
        db.rollback()
        raise
    except ValueError as ve:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        db.rollback()
        import logging, traceback
        logging.getLogger(__name__).error(f"FC Dispatch error: {str(e)}", exc_info=True)
        try:
            with open("dispatch_error.log", "a") as f:
                f.write(traceback.format_exc() + "\n")
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"Failed to create dispatch: {str(e)}")

@router.get("/")
def get_dispatches(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
    dispatch_type: Optional[str] = Query(None, description="STANDARD or EMERGENCY"),
    source_warehouse_id: Optional[int] = Query(None, description="Filter by source warehouse"),
    skip: int = 0,
    limit: int = 100
):
    try:
        query = (
            db.query(FCDispatch)
            .options(
                joinedload(FCDispatch.warehouse).joinedload(Warehouse.hub),
                joinedload(FCDispatch.invoice),
                joinedload(FCDispatch.delivery_challan)
            )
            .filter(FCDispatch.company_id == company_id)
        )
        
        if dispatch_type:
            query = query.filter(FCDispatch.dispatch_type == dispatch_type)

        dispatches = query.order_by(FCDispatch.created_at.desc()).offset(skip).limit(limit).all()

        # Pre-fetch source warehouse hints via linked StockTransfers and warehouses map
        inv_ids = [d.invoice_id for d in dispatches if d.invoice_id]
        trf_src_by_inv = {}
        if inv_ids:
            for trf in db.query(StockTransfer).filter(StockTransfer.invoice_id.in_(inv_ids)).all():
                trf_src_by_inv[trf.invoice_id] = trf.source_warehouse_id

        wh_rows = db.query(Warehouse).all()
        wh_by_id = {w.id: w for w in wh_rows}
        wh_by_code = {(w.code or "").strip().upper(): w for w in wh_rows if w.code}

        result = []
        for d in dispatches:
            src_wh_id = trf_src_by_inv.get(d.invoice_id)
            src_wh = wh_by_id.get(src_wh_id) if src_wh_id else None
            if not src_wh and d.delivery_challan and d.delivery_challan.remarks:
                # e.g. "STANDARD Dispatch from CHD-24/9"
                remarks = d.delivery_challan.remarks
                if " from " in remarks:
                    code_hint = remarks.split(" from ", 1)[1].strip().upper()
                    src_wh = wh_by_code.get(code_hint)
                    if src_wh:
                        src_wh_id = src_wh.id
            if source_warehouse_id and src_wh_id != source_warehouse_id:
                continue
            result.append({
                "id": d.id,
                "dispatch_number": d.dispatch_number,
                "dispatch_type": d.dispatch_type,
                "dispatch_status": d.dispatch_status,
                "source_warehouse": src_wh.name if src_wh else "Central Warehouse",
                "source_warehouse_id": src_wh_id,
                "warehouse": d.warehouse.name if d.warehouse else "Unknown",
                "hub_code": d.warehouse.hub.hub_code if d.warehouse and d.warehouse.hub else "Unknown",
                "invoice_number": d.invoice.invoice_number if d.invoice else None,
                "challan_number": d.delivery_challan.challan_number if d.delivery_challan else None,
                "created_at": d.created_at.isoformat() if d.created_at else None
            })
        return result
    except HTTPException:
        raise
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(str(e), exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")

@router.get("/next-preview")
def get_dispatch_next_preview(
    hub_id: Optional[int] = Query(None, description="Destination hub ID for dispatch/challan number preview"),
    invoice_prefix: str = Query("GST", description="Invoice series prefix (e.g., GST, JGST)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Preview automated Tax Invoice number, Dispatch/Challan number, and live IST date/time."""
    return FCDispatchService.get_dispatch_preview(
        db=db,
        company_id=company_id,
        hub_id=hub_id,
        invoice_prefix=invoice_prefix,
    )

@router.get("/inventory")
def get_dispatch_inventory(
    source_warehouse_id: int = Query(..., description="ID of the source warehouse"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id)
):
    """Get available inventory for the selected source warehouse"""
    
    try:
        source_warehouse = db.query(Warehouse).filter(
            Warehouse.id == source_warehouse_id,
        ).first()

        if not source_warehouse:
            return []

        if source_warehouse.company_id != company_id and not is_admin_role(getattr(current_user, "role", "")):
            access = db.query(CompanyUser).filter(
                CompanyUser.user_id == current_user.id,
                CompanyUser.company_id == source_warehouse.company_id,
            ).first()
            if not access:
                return []
            
        # For BKR Central (39) or Auto Godown (2), pool inventory
        wh_ids = [39, 2] if source_warehouse.id in (39, 2) else [source_warehouse.id]

        inventory_records = db.query(
            Inventory.product_id,
            func.sum(Inventory.available_qty).label("total_available_qty")
        ).filter(
            Inventory.warehouse_id.in_(wh_ids),
            Inventory.company_id == source_warehouse.company_id,
            Inventory.available_qty > 0
        ).group_by(Inventory.product_id).all()

        prod_ids = [r.product_id for r in inventory_records if r.total_available_qty > 0]
        products_map = {p.id: p for p in db.query(Product).filter(Product.id.in_(prod_ids)).all()} if prod_ids else {}

        return [
            {
                "id": p.id,
                "sku": p.sku,
                "name": p.name,
                "hsn": p.hsn,
                "currentStock": r.total_available_qty,
                "item_rate": p.item_rate or 0.0,
                "gst_rate": p.default_gst_rate or 0.0,
                "recommended": int(r.total_available_qty * 0.1) if r.total_available_qty > 10 else 1
            }
            for r in inventory_records
            if (p := products_map.get(r.product_id)) and r.total_available_qty > 0
        ]
    except HTTPException:
        raise
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(str(e), exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")

@router.get("/recommendations")
def get_45_day_recommendations(
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id)
):
    try:
        """Get the 45-day return recommendations computed dynamically (or from cache in future)"""
        recs = generate_45_day_return_recommendations(company_id=company_id)
        return recs or []
    except HTTPException:
        raise
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(str(e), exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")

from fastapi.responses import PlainTextResponse
import os
@router.get("/debug-log", response_class=PlainTextResponse)
def get_debug_log():
    try:
        with open("dispatch_error.log", "r") as f:
            return f.read()
    except Exception as e:
        return f"Could not read log: {e}"
