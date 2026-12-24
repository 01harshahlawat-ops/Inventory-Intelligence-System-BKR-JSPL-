from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session, selectinload, joinedload
from typing import List, Optional, Any
from pydantic import BaseModel, ConfigDict, Field
from app.models.db import get_db
from app.api.dependencies import get_current_company_id, get_current_user
from app.services.delivery_challan_service import DeliveryChallanService
from app.services.document_number_service import DocumentNumberService
from app.services.invoice_number_service import _get_fiscal_year_string
from app.models.schema import DeliveryChallan, Sale, User
from app.utils.date_utils import parse_date_param
from sqlalchemy import func

router = APIRouter(prefix="/delivery-challans", tags=["Delivery Challans"])

class DeliveryChallanItemCreate(BaseModel):
    product_id: Optional[int] = None
    sku_snapshot: Optional[str] = None
    product_name_snapshot: Optional[str] = None
    hsn_snapshot: Optional[str] = None
    unit_snapshot: Optional[str] = None
    quantity: int = Field(..., gt=0)
    unit_price: float = 0.0
    tax_rate: float = 0.0
    tax_amount: float = 0.0
    total_price: float = 0.0

class DeliveryChallanCreate(BaseModel):
    challan_number: Optional[str] = None
    sale_id: Optional[int] = None
    seller_snapshot: Optional[dict] = None
    buyer_snapshot: Optional[dict] = None
    shipping_snapshot: Optional[dict] = None
    vehicle_number: Optional[str] = None
    transport_mode: Optional[str] = None
    eway_bill: Optional[str] = None
    remarks: Optional[str] = None
    items: List[DeliveryChallanItemCreate] = []

class DeliveryChallanItemResponse(DeliveryChallanItemCreate):
    id: int
    challan_id: int
    model_config = ConfigDict(from_attributes=True)

from datetime import datetime

class DeliveryChallanResponse(DeliveryChallanCreate):
    id: int
    company_id: int
    status: str
    print_count: int
    challan_date: Optional[datetime] = None
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    last_printed_at: Optional[datetime] = None
    converted_invoice_number: Optional[str] = None
    items: List[DeliveryChallanItemResponse]
    model_config = ConfigDict(from_attributes=True)


class SalesChallanLineInput(BaseModel):
    product_id: Optional[int] = None
    sku: Optional[str] = None
    product_name: Optional[str] = None
    name: Optional[str] = None
    pack_grade: Optional[str] = None
    pack: Optional[str] = None
    hsn_sac: Optional[str] = None
    hsn: Optional[str] = None
    unit: Optional[str] = "PCS"
    quantity: int = Field(..., gt=0)
    free_qty: int = 0
    selling_price: float = 0.0
    cd_percent: float = 0.0
    sch_value: Optional[str] = None
    gst_rate: float = 18.0


class SalesChallanCreateRequest(BaseModel):
    challan_prefix: str = "SCH"
    custom_challan_number: Optional[str] = None
    auto_increment: bool = True
    challan_date: Optional[datetime] = None
    warehouse_id: Optional[int] = None
    godown: Optional[str] = None
    deduct_inventory: bool = True
    save_customer: bool = True
    customer_name: str
    customer_mobile: Optional[str] = None
    customer_phone: Optional[str] = None
    customer_email: Optional[str] = None
    customer_gstin: Optional[str] = None
    customer_address: Optional[str] = None
    customer_state: Optional[str] = "Chandigarh"
    customer_state_code: Optional[str] = "04"
    place_of_supply: Optional[str] = None
    invoice_type: str = "B2C"
    payment_terms: str = "CREDIT"
    salesman: str = "NIL"
    vehicle_number: Optional[str] = None
    transport_mode: Optional[str] = None
    eway_bill: Optional[str] = None
    remarks: Optional[str] = None
    items: List[SalesChallanLineInput]


class ConvertChallanItemInput(BaseModel):
    product_id: Optional[int] = None
    sku: Optional[str] = None
    product_name: Optional[str] = None
    hsn_sac: Optional[str] = None
    unit: Optional[str] = "PCS"
    pack_grade: Optional[str] = None
    quantity: int = Field(..., gt=0)
    selling_price: float = 0.0
    discount_percent: float = 0.0
    gst_rate: float = 18.0


class ConvertChallanToBillRequest(BaseModel):
    invoice_prefix: str = "GST"
    custom_invoice_number: Optional[str] = None
    invoice_type: Optional[str] = None
    payment_method: str = "Credit"
    price_increase_percent: float = 0.0
    items: Optional[List[ConvertChallanItemInput]] = None


@router.get("/next-number")
def get_next_sales_challan_number(
    prefix: str = Query("SCH"),
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    fy = _get_fiscal_year_string(datetime.today().date())
    return DocumentNumberService.get_sales_challan_preview(db=db, company_id=company_id, fiscal_year=fy, prefix=prefix)


@router.post("/sales-challan", response_model=DeliveryChallanResponse)
def create_sales_challan(
    payload: SalesChallanCreateRequest,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        challan = DeliveryChallanService.create_sales_challan(db, company_id, payload.model_dump(), user.id)
        db.commit()
        db.refresh(challan)
        return challan
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to create Sales Challan: {str(e)}")


@router.put("/{challan_id}/sales-challan", response_model=DeliveryChallanResponse)
def update_sales_challan(
    challan_id: int,
    payload: SalesChallanCreateRequest,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        challan = DeliveryChallanService.update_sales_challan(db, company_id, challan_id, payload.model_dump(), user.id)
        db.commit()
        db.refresh(challan)
        return challan
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to update Sales Challan: {str(e)}")


@router.get("/sales-challans", response_model=List[DeliveryChallanResponse])
def list_sales_challans(
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    dt_from = parse_date_param(date_from)
    dt_to = parse_date_param(date_to)
    q = (
        db.query(DeliveryChallan)
        .options(selectinload(DeliveryChallan.items))
        .filter(DeliveryChallan.company_id == company_id)
    )
    date_col = func.coalesce(DeliveryChallan.challan_date, DeliveryChallan.created_at)
    if dt_from:
        q = q.filter(date_col >= datetime.combine(dt_from, datetime.min.time()))
    if dt_to:
        q = q.filter(date_col <= datetime.combine(dt_to, datetime.max.time()))
    rows = q.order_by(DeliveryChallan.id.desc()).all()
    sales_challans = [
        r for r in rows
        if (isinstance(r.shipping_snapshot, dict) and r.shipping_snapshot.get("challan_type") == "SALES_CHALLAN")
        or (r.challan_number or "").upper().startswith(("SCH-", "CH-"))
    ]
    sale_ids = [r.sale_id for r in sales_challans if r.sale_id]
    inv_map = {}
    if sale_ids:
        for sid, ino, bno in db.query(Sale.id, Sale.invoice_number, Sale.bill_number).filter(Sale.id.in_(sale_ids)).all():
            inv_map[sid] = ino or bno
    for r in sales_challans:
        setattr(r, "converted_invoice_number", inv_map.get(r.sale_id) if r.sale_id else None)
    return sales_challans


@router.post("/{challan_id}/convert-to-bill")
def convert_challan_to_bill(
    challan_id: int,
    payload: ConvertChallanToBillRequest,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        res = DeliveryChallanService.convert_challan_to_bill(db, company_id, challan_id, payload.model_dump(), user)
        db.commit()
        return res
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to convert Sales Challan to bill: {str(e)}")

@router.post("/", response_model=DeliveryChallanResponse)
def create_challan(
    data: DeliveryChallanCreate,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user)
):
    challan = DeliveryChallanService.create_challan(db, company_id, data.model_dump(), user.id)
    db.commit()
    db.refresh(challan)
    return challan

@router.post("/{challan_id}/print", response_model=DeliveryChallanResponse)
def print_challan(
    challan_id: int,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user)
):
    try:
        challan = DeliveryChallanService.print_challan(db, company_id, challan_id)
        db.commit()
        db.refresh(challan)
        return challan
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/{challan_id}/cancel", response_model=DeliveryChallanResponse)
def cancel_challan(
    challan_id: int,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user)
):
    try:
        challan = DeliveryChallanService.cancel_challan(db, company_id, challan_id, user.id)
        db.commit()
        db.refresh(challan)
        return challan
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/", response_model=List[DeliveryChallanResponse])
def list_challans(
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db)
):
    return db.query(DeliveryChallan).options(selectinload(DeliveryChallan.items)).filter(DeliveryChallan.company_id == company_id).order_by(DeliveryChallan.id.desc()).all()

@router.get("/{challan_id}", response_model=DeliveryChallanResponse)
def get_challan(
    challan_id: int,
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db)
):
    challan = db.query(DeliveryChallan).options(joinedload(DeliveryChallan.items)).filter(
        DeliveryChallan.id == challan_id,
        DeliveryChallan.company_id == company_id
    ).first()
    if not challan:
        raise HTTPException(status_code=404, detail="Challan not found")
    return challan
