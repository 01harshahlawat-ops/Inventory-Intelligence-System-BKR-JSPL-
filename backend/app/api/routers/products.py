from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import or_
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator
import logging
import io
import csv
from datetime import datetime
import os
import shutil
import tempfile
import sys

from app.models.db import get_db
from app.models.schema import Product
from app.api.dependencies import get_current_company_id, require_admin, get_current_user
from app.api.routers.auth import verify_admin_action_password
from app.services.audit_log_service import AuditLogService
from app.models.schema import Inventory, InventoryMovement, SaleItem, SalesReturnItem, DeliveryChallanItem, StockTransferItem, ServiceRecordItem, User, DamageClaim, DefectiveInventory, FCDispatchItem, FCReturnItem, Warehouse, WarehouseType

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/products", tags=["Products"])

class ProductCreate(BaseModel):
    sku: str
    name: str
    category: Optional[str] = None
    brand: Optional[str] = None
    item_rate: Optional[float] = 0.0
    min_stock_level: Optional[int] = 0
    status: Optional[str] = "Active"
    hsn: Optional[str] = None
    barcode: Optional[str] = None
    unit: Optional[str] = None
    reorder_level: Optional[int] = None
    safety_stock: Optional[int] = None
    default_gst_rate: Optional[float] = None
    admin_password: Optional[str] = Field(default=None, exclude=True)

class ProductResponse(BaseModel):
    id: int
    sku: str
    name: str
    category: Optional[str] = None
    brand: Optional[str] = None
    item_rate: Optional[float] = 0.0
    min_stock_level: Optional[int] = 0
    status: Optional[str] = "Active"
    hsn: Optional[str] = None
    barcode: Optional[str] = None
    unit: Optional[str] = None
    reorder_level: Optional[int] = None
    safety_stock: Optional[int] = None
    default_gst_rate: Optional[float] = None
    model_config = ConfigDict(from_attributes=True)

    @field_validator("min_stock_level", mode="before")
    @classmethod
    def validate_min_stock(cls, v):
        return v if v is not None else 0

    @field_validator("item_rate", mode="before")
    @classmethod
    def validate_item_rate(cls, v):
        return float(v) if v is not None else 0.0

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, v):
        return v if v else "Active"

@router.get("/filters")
def get_product_filters(company_id: int = Depends(get_current_company_id), db: Session = Depends(get_db)):
    categories = [r[0] for r in db.query(Product.category).filter(Product.company_id == company_id).distinct().all() if r[0]]
    brands = [r[0] for r in db.query(Product.brand).filter(Product.company_id == company_id).distinct().all() if r[0]]
    return {"categories": categories, "brands": brands}

@router.get("/", response_model=List[ProductResponse])
@router.get("", response_model=List[ProductResponse], include_in_schema=False)
def get_products(company_id: int = Depends(get_current_company_id), db: Session = Depends(get_db)):
    return db.query(Product).filter(Product.company_id == company_id).all()

@router.post("/", response_model=ProductResponse)
@router.post("", response_model=ProductResponse, include_in_schema=False)
def create_product(product: ProductCreate, company_id: int = Depends(get_current_company_id), current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    existing = db.query(Product).filter(Product.sku == product.sku, Product.company_id == company_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Product with this SKU already exists")
    new_prod = Product(**product.model_dump(), company_id=company_id)
    db.add(new_prod)
    db.flush()

    # Initialize a 0-qty Inventory row in the company's primary/central warehouse
    # so newly created products appear immediately when searched in Inventory.
    default_wh = (
        db.query(Warehouse)
        .filter(
            Warehouse.company_id == company_id,
            Warehouse.status == "ACTIVE",
            Warehouse.warehouse_type == WarehouseType.CENTRAL,
        )
        .order_by(Warehouse.id.asc())
        .first()
        or db.query(Warehouse)
        .filter(Warehouse.company_id == company_id, Warehouse.status == "ACTIVE")
        .order_by(Warehouse.id.asc())
        .first()
    )
    if default_wh:
        init_inv = Inventory(
            company_id=company_id,
            product_id=new_prod.id,
            warehouse_id=default_wh.id,
            last_updated=datetime.utcnow(),
        )
        init_inv._allow_mutation = True
        init_inv.current_qty = 0
        init_inv.reserved_qty = 0
        init_inv.available_qty = 0
        init_inv._allow_mutation = False
        db.add(init_inv)

    db.commit()
    db.refresh(new_prod)
    logger.info({
        "action": "CREATE_PRODUCT",
        "user_id": current_user.id,
        "company_id": company_id,
        "sku": product.sku,
        "timestamp": datetime.utcnow().isoformat()
    })
    return new_prod

@router.get("/template")
def download_product_template():
    base_backend = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    template_path = os.path.join(base_backend, "product_import_template.xlsx")
    if not os.path.exists(template_path):
        try:
            from generate_product_template import create_product_import_template
            create_product_import_template(template_path)
        except Exception as e:
            logger.error(f"Failed to generate template: {e}")
            raise HTTPException(status_code=500, detail="Could not generate product template")
    return FileResponse(
        template_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="product_import_template.xlsx"
    )

@router.post("/bulk-import")
async def bulk_import_products_endpoint(
    file: UploadFile = File(...),
    dry_run: bool = Form(False),
    update_existing: bool = Form(False),
    init_stock: bool = Form(True),
    company_id: int = Depends(get_current_company_id),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    safe_filename = os.path.basename(file.filename or "upload.xlsx")
    suffix = os.path.splitext(safe_filename)[1].lower()
    if suffix not in [".xlsx", ".xls", ".csv"]:
        raise HTTPException(status_code=400, detail="Only .xlsx, .xls, and .csv files are supported")
        
    temp_dir = tempfile.gettempdir()
    temp_file = os.path.join(temp_dir, f"bulk_prod_{datetime.utcnow().timestamp()}_{safe_filename}")
    
    with open(temp_file, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
        
    try:
        try:
            from bulk_import_products import run_bulk_import
        except ImportError:
            sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
            from bulk_import_products import run_bulk_import

        result = run_bulk_import(
            file_path=temp_file,
            company_id=company_id,
            dry_run=dry_run,
            update_existing=update_existing,
            init_stock=init_stock
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except Exception:
                pass

@router.get("/export")
def export_products(
    format: str = Query("xlsx", description="Export format: xlsx or csv"),
    search: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    brand: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db)
):
    query = db.query(Product).filter(Product.company_id == company_id)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.filter(
            or_(
                Product.sku.ilike(term),
                Product.name.ilike(term),
                Product.brand.ilike(term),
                Product.barcode.ilike(term),
            )
        )
    if category:
        query = query.filter(Product.category == category)
    if brand:
        query = query.filter(Product.brand == brand)
    if status:
        query = query.filter(Product.status == status)

    products = query.order_by(Product.sku.asc()).all()
    headers = [
        "SKU", "Product Name", "Category", "Brand", "HSN", "Barcode",
        "Unit", "Default GST (%)", "Item Rate", "Min Stock", "Reorder Level",
        "Safety Stock", "Status"
    ]
    rows = [
        [
            p.sku or "",
            p.name or "",
            p.category or "",
            p.brand or "",
            p.hsn or "",
            p.barcode or "",
            p.unit or "",
            float(p.default_gst_rate) if p.default_gst_rate is not None else "",
            round(float(p.item_rate or 0.0), 2),
            int(p.min_stock_level or 0),
            int(p.reorder_level) if p.reorder_level is not None else "",
            int(p.safety_stock) if p.safety_stock is not None else "",
            p.status or "Active",
        ]
        for p in products
    ]

    timestamp_str = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    if format.lower() == "csv":
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(headers)
        writer.writerows(rows)
        return Response(
            content=output.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="Product_List_{timestamp_str}.csv"'}
        )

    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Products"
    ws.append(headers)
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    for c_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=c_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    col_widths = {i + 1: len(h) for i, h in enumerate(headers)}
    for r in rows:
        ws.append(r)
        for i, val in enumerate(r):
            val_len = len(str(val or ""))
            if val_len > col_widths.get(i + 1, 0):
                col_widths[i + 1] = val_len

    for col_idx, width in col_widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(width + 3, 10), 45)
    ws.freeze_panes = "A2"

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return Response(
        content=out.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="Product_List_{timestamp_str}.xlsx"'}
    )

@router.get("/{sku}", response_model=ProductResponse)
def get_product(sku: str, company_id: int = Depends(get_current_company_id), db: Session = Depends(get_db)):
    product = db.query(Product).filter(Product.sku == sku, Product.company_id == company_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product

@router.put("/{sku}", response_model=ProductResponse)
def update_product(sku: str, product: ProductCreate, company_id: int = Depends(get_current_company_id), current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    existing = db.query(Product).filter(Product.sku == sku, Product.company_id == company_id).first()
    if not existing:
        raise HTTPException(status_code=404, detail="Product not found")
        
    if product.sku != sku:
        check_dup = db.query(Product).filter(Product.sku == product.sku, Product.company_id == company_id).first()
        if check_dup:
            raise HTTPException(status_code=400, detail="Cannot change SKU to one that already exists")
    
    for key, value in product.model_dump(exclude_unset=True).items():
        setattr(existing, key, value)
        
    db.commit()
    db.refresh(existing)
    logger.info({
        "action": "UPDATE_PRODUCT",
        "user_id": current_user.id,
        "company_id": company_id,
        "sku": sku,
        "timestamp": datetime.utcnow().isoformat()
    })
    return existing

class DeleteRequest(BaseModel):
    admin_password: Optional[str] = Field(default=None)

@router.delete("/{sku}")
def delete_product(sku: str, payload: Optional[DeleteRequest] = None, company_id: int = Depends(get_current_company_id), current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    existing = db.query(Product).filter(Product.sku == sku, Product.company_id == company_id).first()
    if not existing:
        raise HTTPException(status_code=404, detail="Product not found")
        
    # Check for historical dependencies before allowing hard delete
    has_inventory = db.query(Inventory).filter(Inventory.product_id == existing.id).first()
    has_movements = db.query(InventoryMovement).filter(InventoryMovement.product_id == existing.id).first()
    has_sales = db.query(SaleItem).filter(SaleItem.product_id == existing.id).first()
    has_returns = db.query(SalesReturnItem).filter(SalesReturnItem.product_id == existing.id).first()
    has_challans = db.query(DeliveryChallanItem).filter(DeliveryChallanItem.product_id == existing.id).first()
    has_transfers = db.query(StockTransferItem).filter(StockTransferItem.product_id == existing.id).first()
    has_services = db.query(ServiceRecordItem).filter(ServiceRecordItem.product_id == existing.id).first()
    has_damage = db.query(DamageClaim).filter(DamageClaim.product_id == existing.id).first()
    has_defective = db.query(DefectiveInventory).filter(DefectiveInventory.product_id == existing.id).first()
    has_fcdispatch = db.query(FCDispatchItem).filter(FCDispatchItem.product_id == existing.id).first()
    has_fcreturn = db.query(FCReturnItem).filter(FCReturnItem.product_id == existing.id).first()
    
    if any([has_inventory, has_movements, has_sales, has_returns, has_challans, has_transfers, has_services, has_damage, has_defective, has_fcdispatch, has_fcreturn]):
        raise HTTPException(
            status_code=400, 
            detail="Cannot hard-delete this product because it has historical inventory or order records (Sales, Returns, Challans, etc). Please Deactivate it instead."
        )
        
    AuditLogService.log(
        db,
        company_id=company_id,
        entity_type="Product",
        entity_id=existing.id,
        event_type="PRODUCT_DELETED",
        message=f"Product {existing.sku} ({existing.name}) deleted",
        metadata={"sku": existing.sku, "name": existing.name}
    )
        
    db.delete(existing)
    db.commit()
    logger.info({
        "action": "DELETE_PRODUCT",
        "user_id": current_user.id,
        "company_id": company_id,
        "sku": sku,
        "timestamp": datetime.utcnow().isoformat()
    })
    return {"detail": "Product deactivated successfully"}
