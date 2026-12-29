from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func
from sqlalchemy.orm import Session
from typing import List, Optional
from pydantic import BaseModel, ConfigDict
from datetime import datetime, time

from app.models.db import get_db
from app.models.schema import AmazonReturn, AmazonReturnSyncLog, DefectiveInventory, AuditLog, Product, Warehouse, AmazonLiveAllocation, SalesReturn, SalesReturnItem, DocumentTypeEnum
from app.api.dependencies import get_current_company_id, get_current_user
from app.services.amazon_returns_scheduler import run_amazon_returns_sync_job
from app.services.amazon_client import get_amazon_connection_status
from app.services.inventory_event_engine import InventoryEventEngine
from app.core.limiter import limiter

router = APIRouter(prefix="/amazon-returns", tags=["Amazon Returns"])

class AmazonReturnBase(BaseModel):
    amazon_return_id: str
    amazon_order_id: str
    order_item_id: str
    sku: str
    asin: Optional[str] = None
    product_name: Optional[str] = None
    quantity: int
    return_reason: Optional[str] = None
    return_status: str
    requested_at: Optional[datetime] = None
    received_at: Optional[datetime] = None
    last_synced_at: Optional[datetime] = None
    
    # Inspection fields
    inspection_status: Optional[str] = None
    inspection_notes: Optional[str] = None
    inspection_images: Optional[list] = None
    inspected_by: Optional[int] = None
    inspected_at: Optional[datetime] = None

class InspectRequest(BaseModel):
    decision: str  # RESTOCK, DEFECTIVE, REJECTED
    warehouse_id: Optional[int] = None
    notes: Optional[str] = None
    images: Optional[list] = []
    custom_return_number: Optional[str] = None

class InspectResponse(BaseModel):
    updated_return: AmazonReturnResponse
    inventory_event_id: Optional[int] = None
    inspection_status: str
    inventory_quantity: Optional[int] = None
    audit_id: int
    return_number: Optional[str] = None

class AmazonReturnResponse(AmazonReturnBase):
    id: int
    company_id: int
    invoice_number: Optional[str] = None
    return_series: Optional[str] = None
    return_number: Optional[str] = None
    effective_date: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True)

class SyncStatusResponse(BaseModel):
    last_run: Optional[datetime] = None
    next_run: Optional[datetime] = None
    records_created_last_run: int = 0
    records_updated_last_run: int = 0
    status: str = "Unknown"
    configured: bool = True
    company_code: Optional[str] = None
    missing_fields: List[str] = []

@router.get("/", response_model=List[AmazonReturnResponse])
def get_returns(
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    status: Optional[str] = None,
    inspection_status: Optional[str] = None,
    sku: Optional[str] = None,
    search: Optional[str] = None,
    series_filter: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
):
    query = db.query(AmazonReturn).filter(AmazonReturn.company_id == company_id)
    effective_dt_col = func.coalesce(
        AmazonReturn.received_at,
        AmazonReturn.requested_at,
        AmazonReturn.created_at,
    )

    if date_from:
        try:
            df = datetime.strptime(date_from.strip(), "%Y-%m-%d").date()
            query = query.filter(effective_dt_col >= datetime.combine(df, time.min))
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date_from format; expected YYYY-MM-DD")
    if date_to:
        try:
            dt = datetime.strptime(date_to.strip(), "%Y-%m-%d").date()
            query = query.filter(effective_dt_col <= datetime.combine(dt, time.max))
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date_to format; expected YYYY-MM-DD")

    if status:
        query = query.filter(AmazonReturn.return_status == status)
    if inspection_status:
        if inspection_status.upper() in ["PENDING", "UNVERIFIED"]:
            query = query.filter(
                (AmazonReturn.inspection_status.is_(None)) | 
                (AmazonReturn.inspection_status == "") | 
                (AmazonReturn.inspection_status == "PENDING")
            )
        else:
            query = query.filter(AmazonReturn.inspection_status == inspection_status.upper())
    if sku:
        query = query.filter(AmazonReturn.sku.ilike(f"%{sku}%"))
    if search:
        s_term = search.strip()
        inv_order_ids = [
            row[0]
            for row in db.query(AmazonLiveAllocation.order_id)
            .filter(
                AmazonLiveAllocation.company_id == company_id,
                AmazonLiveAllocation.invoice_number.ilike(f"%{s_term}%")
            )
            .distinct()
            .all()
            if row[0]
        ]
        search_clauses = [
            AmazonReturn.amazon_return_id.ilike(f"%{s_term}%"),
            AmazonReturn.amazon_order_id.ilike(f"%{s_term}%"),
            AmazonReturn.product_name.ilike(f"%{s_term}%"),
            AmazonReturn.sku.ilike(f"%{s_term}%"),
            AmazonReturn.return_reason.ilike(f"%{s_term}%"),
        ]
        if inv_order_ids:
            search_clauses.append(AmazonReturn.amazon_order_id.in_(inv_order_ids))
        from sqlalchemy import or_
        query = query.filter(or_(*search_clauses))
        
    results = query.order_by(effective_dt_col.desc().nulls_last(), AmazonReturn.id.desc()).all()
    order_ids = list({r.amazon_order_id for r in results if r.amazon_order_id})
    inv_map_pair = {}
    inv_map_order = {}
    if order_ids:
        alloc_rows = (
            db.query(AmazonLiveAllocation.order_id, AmazonLiveAllocation.sku, AmazonLiveAllocation.invoice_number)
            .filter(
                AmazonLiveAllocation.company_id == company_id,
                AmazonLiveAllocation.order_id.in_(order_ids),
                AmazonLiveAllocation.invoice_number.isnot(None),
                AmazonLiveAllocation.invoice_number != ""
            )
            .all()
        )
        for o_id, a_sku, inv_no in alloc_rows:
            if o_id and inv_no:
                key = (o_id.strip(), (a_sku or "").strip().upper())
                if key not in inv_map_pair:
                    inv_map_pair[key] = inv_no
                if o_id.strip() not in inv_map_order:
                    inv_map_order[o_id.strip()] = inv_no

    import re
    ggsr_prefix_re = re.compile(r'^(?:VSHB|IN|KWZ)[A-Z0-9]*-', re.IGNORECASE)
    sf_clean = (series_filter or "").strip().upper()
    amz_keys = [f"AMZ_RET_{r.id}" for r in results]
    confirmed_ret_map = {}
    if amz_keys:
        sr_rows = db.query(SalesReturn.idempotency_key, SalesReturn.return_number).filter(
            SalesReturn.company_id == company_id,
            SalesReturn.idempotency_key.in_(amz_keys),
            SalesReturn.status == "Completed"
        ).all()
        confirmed_ret_map = {k: v for k, v in sr_rows}

    enriched = []
    seen_order_skus = set()
    for r in results:
        resp = AmazonReturnResponse.model_validate(r)
        o_key = (r.amazon_order_id or "").strip()
        s_key = (r.sku or "").strip().upper()
        if o_key and s_key:
            if (o_key, s_key) in seen_order_skus:
                continue
            seen_order_skus.add((o_key, s_key))
        inv_no = inv_map_pair.get((o_key, s_key)) or inv_map_order.get(o_key)
        if not inv_no and r.return_reason:
            m = re.search(r'\b([A-Z]{2,6}\d?-\d+)\b', r.return_reason)
            if m:
                inv_no = m.group(1)
        resp.invoice_number = inv_no
        is_ggsr = bool(inv_no and ggsr_prefix_re.match(inv_no.strip()))
        resp.return_series = "GGSR" if is_ggsr else None
        resp.return_number = confirmed_ret_map.get(f"AMZ_RET_{r.id}")
        resp.effective_date = r.received_at or r.requested_at or r.created_at
        if sf_clean == "GGSR" and not is_ggsr:
            continue
        elif sf_clean == "OTHER" and is_ggsr:
            continue
        enriched.append(resp)
    return enriched

@router.get("/status", response_model=SyncStatusResponse)
def get_sync_status(
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db)
):
    conn_status = get_amazon_connection_status(company_id=company_id, db=db)
    last_log = (
        db.query(AmazonReturnSyncLog)
        .filter(AmazonReturnSyncLog.company_id == company_id)
        .order_by(AmazonReturnSyncLog.started_at.desc())
        .first()
    )

    if not last_log:
        return SyncStatusResponse(
            status="Not Configured" if not conn_status["configured"] else "Never Run",
            configured=conn_status["configured"],
            company_code=conn_status["company_code"],
            missing_fields=conn_status["missing_fields"],
        )

    return SyncStatusResponse(
        last_run=last_log.started_at,
        records_created_last_run=last_log.records_created or 0,
        records_updated_last_run=last_log.records_updated or 0,
        status=last_log.status,
        configured=conn_status["configured"],
        company_code=conn_status["company_code"],
        missing_fields=conn_status["missing_fields"],
    )

@router.post("/sync")
@limiter.limit("5/minute")
def trigger_manual_sync(
    request: Request,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db)
):
    conn_status = get_amazon_connection_status(company_id=company_id, db=db)
    if not conn_status["configured"]:
        raise HTTPException(
            status_code=400,
            detail=f"Amazon SP-API credentials are not configured for {conn_status['company_code']}. Set {', '.join(conn_status['missing_fields'])} in environment variables."
        )
    try:
        run_amazon_returns_sync_job(company_id=company_id)
        return {"status": "Success", "message": "Manual sync completed."}
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(str(e), exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/{return_id}/inspect", response_model=InspectResponse)
def inspect_return(
    return_id: int,
    request: InspectRequest,
    company_id: int = Depends(get_current_company_id),
    current_user = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    amazon_return = db.query(AmazonReturn).filter(
        AmazonReturn.id == return_id,
        AmazonReturn.company_id == company_id
    ).first()
    
    if not amazon_return:
        raise HTTPException(status_code=404, detail="Return not found")
        
    if amazon_return.inspection_status in ["RESTOCKED", "DEFECTIVE", "REJECTED"]:
        raise HTTPException(status_code=400, detail="Return has already been verified and inspected")
        
    valid_decisions = ["RESTOCK", "DEFECTIVE", "REJECTED"]
    if request.decision.upper() not in valid_decisions:
        raise HTTPException(status_code=400, detail=f"Invalid decision. Must be one of: {valid_decisions}")

    dec = request.decision.upper()
    try:
        amazon_return.inspection_status = "RESTOCKED" if dec == "RESTOCK" else dec
        amazon_return.inspection_notes = request.notes
        amazon_return.inspection_images = request.images or []
        amazon_return.inspected_by = current_user.id
        amazon_return.inspected_at = datetime.utcnow()
        
        # Mark as received once inspected
        if amazon_return.return_status != "Received":
            amazon_return.return_status = "Received"
            if not amazon_return.received_at:
                amazon_return.received_at = datetime.utcnow()

        product = db.query(Product).filter(
            Product.sku == amazon_return.sku,
            Product.company_id == company_id
        ).first()
        
        if not product:
            product = Product(sku=amazon_return.sku, name=amazon_return.product_name or f"Unknown ({amazon_return.sku})", company_id=company_id)
            db.add(product)
            db.flush()
            
        inventory_event_id = None
        inventory_quantity = None
        
        audit_log = None
        if dec == "RESTOCK":
            target_wh_id = request.warehouse_id
            if target_wh_id:
                wh = db.query(Warehouse).filter(
                    Warehouse.id == target_wh_id,
                    Warehouse.company_id == company_id,
                    Warehouse.status == "ACTIVE"
                ).first()
                if not wh:
                    raise HTTPException(status_code=400, detail="Selected warehouse is not valid or active for this company")
                warehouse_id = wh.id
                wh_name = wh.name
            else:
                warehouses = db.query(Warehouse).filter(
                    Warehouse.company_id == company_id,
                    Warehouse.status == "ACTIVE"
                ).order_by(Warehouse.id.asc()).all()
                if not warehouses:
                    raise HTTPException(status_code=400, detail="No active warehouse configured for company")
                    
                warehouse_id = warehouses[0].id
                wh_name = warehouses[0].name
                for w in warehouses:
                    code = (w.code or "").strip().upper()
                    name = (w.name or "").strip().lower()
                    if code in ["DEFAULT", "MAIN", "POS"] or "default" in name or "main" in name:
                        warehouse_id = w.id
                        wh_name = w.name
                        break
                    
            # Process RESTOCK via InventoryEventEngine
            movement = InventoryEventEngine.process_event(
                db=db,
                company_id=company_id,
                product_sku=amazon_return.sku,
                warehouse_id=warehouse_id,
                quantity=amazon_return.quantity,
                event_type="ADD",
                source="Amazon Return",
                reference_id=amazon_return.amazon_return_id,
                user_id=current_user.id,
                metadata_payload={"notes": request.notes, "warehouse_name": wh_name},
                allow_negative_stock=True
            )
            inventory_event_id = movement.id
            inventory_quantity = movement.qty_after
            
            # Create Audit Log for restock
            audit_log = AuditLog(
                company_id=company_id,
                entity_type="AmazonReturn",
                entity_id=amazon_return.id,
                event_type="INSPECTION_RESTOCKED",
                message=f"Return {amazon_return.amazon_return_id} inspected & verified by {current_user.username}: Restocked {amazon_return.quantity} to {wh_name}",
                metadata_payload={"movement_id": movement.id, "warehouse_id": warehouse_id}
            )
            db.add(audit_log)
            
        elif dec == "DEFECTIVE":
            # Add to DefectiveInventory
            defective = DefectiveInventory(
                company_id=company_id,
                amazon_return_id=amazon_return.id,
                product_id=product.id,
                sku_snapshot=product.sku,
                product_name_snapshot=product.name,
                quantity=amazon_return.quantity,
                return_reason=amazon_return.return_reason,
                inspection_notes=request.notes,
                inspection_images=request.images or [],
                inspector_id=current_user.id,
                inspection_date=datetime.utcnow(),
                status="NEW"
            )
            db.add(defective)
            
            # Create Audit Log for defective
            audit_log = AuditLog(
                company_id=company_id,
                entity_type="AmazonReturn",
                entity_id=amazon_return.id,
                event_type="INSPECTION_DEFECTIVE",
                message=f"Return {amazon_return.amazon_return_id} marked defective by {current_user.username}",
                metadata_payload={"notes": request.notes}
            )
            db.add(audit_log)

        elif dec == "REJECTED":
            # Create Audit Log for rejected return (no inventory movement)
            audit_log = AuditLog(
                company_id=company_id,
                entity_type="AmazonReturn",
                entity_id=amazon_return.id,
                event_type="INSPECTION_REJECTED",
                message=f"Return {amazon_return.amazon_return_id} rejected by {current_user.username}: No inventory reverted",
                metadata_payload={"notes": request.notes}
            )
            db.add(audit_log)

        generated_return_number = None
        if dec in ("RESTOCK", "DEFECTIVE"):
            idem_key = f"AMZ_RET_{amazon_return.id}"
            existing_sr = db.query(SalesReturn).filter(
                SalesReturn.company_id == company_id,
                SalesReturn.idempotency_key == idem_key
            ).first()
            if existing_sr:
                generated_return_number = existing_sr.return_number
            else:
                from app.services.document_number_service import DocumentNumberService
                from app.services.invoice_number_service import _get_fiscal_year_string
                ret_dt = amazon_return.received_at or amazon_return.requested_at or datetime.utcnow()
                fy = _get_fiscal_year_string(ret_dt.date())
                generated_return_number = DocumentNumberService.resolve_and_sync_return_number(
                    db=db,
                    company_id=company_id,
                    prefix="GGSR",
                    fiscal_year=fy,
                    custom_number=req.custom_return_number
                )
                unit_rate = float(getattr(product, "item_rate", 0.0) or 0.0)
                gst_rate = float(getattr(product, "default_gst_rate", 18.0) or 18.0)
                qty_ret = int(amazon_return.quantity or 1)
                taxable_val = round(unit_rate * qty_ret, 2)
                tax_val = round(taxable_val * (gst_rate / 100.0), 2)
                sr_entry = SalesReturn(
                    company_id=company_id,
                    idempotency_key=idem_key,
                    return_number=generated_return_number,
                    return_type="AMAZON",
                    return_date=ret_dt,
                    customer_name=f"Amazon Customer (Order: {amazon_return.amazon_order_id})",
                    total_taxable_amount=taxable_val,
                    total_tax=tax_val,
                    grand_total=round(taxable_val + tax_val, 2),
                    status="Completed",
                    created_by=current_user.id,
                )
                db.add(sr_entry)
                db.flush()
                db.add(SalesReturnItem(
                    return_id=sr_entry.id,
                    product_id=product.id,
                    sku_snapshot=amazon_return.sku,
                    product_name_snapshot=amazon_return.product_name or product.name,
                    hsn_snapshot=getattr(product, "hsn", None) or "84248200",
                    unit_snapshot=getattr(product, "unit", None) or "PCS",
                    returned_quantity=qty_ret,
                    return_reason=amazon_return.return_reason or dec,
                    unit_price=unit_rate,
                    tax_rate=gst_rate,
                    tax_amount=tax_val,
                    total_price=round(taxable_val + tax_val, 2),
                ))

        db.commit()
        db.refresh(amazon_return)
        audit_id = 0
        if audit_log:
            db.refresh(audit_log)
            audit_id = audit_log.id

        resp_obj = AmazonReturnResponse.model_validate(amazon_return)
        resp_obj.return_number = generated_return_number
        return InspectResponse(
            updated_return=resp_obj,
            inventory_event_id=inventory_event_id,
            inspection_status=amazon_return.inspection_status,
            inventory_quantity=inventory_quantity,
            audit_id=audit_id,
            return_number=generated_return_number,
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
