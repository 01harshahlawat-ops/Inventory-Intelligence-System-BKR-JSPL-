import os
import logging
import requests
from datetime import datetime
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy import desc, func, or_, case

from app.models.db import get_db
from app.models.schema import (
    HalteWebsiteOrder,
    Inventory,
    InventoryMovement,
    Product,
    Warehouse,
    WarehouseType,
    Sale,
    CompanySettings,
)
from app.services.inventory_event_engine import InventoryEventEngine
from app.services.einvoice.payload_builder import clean_state_code
from app.api.dependencies import get_current_user

logger = logging.getLogger("halte_orders")

router = APIRouter(prefix="/halte-orders", tags=["Halte Website Orders"])

HALTE_API_URL = os.getenv("HALTE_API_URL", "https://halte.in")
HALTE_API_KEY = os.getenv("HALTE_API_KEY", "sdbl573th5ige8ityi65iubtlnrshvopbw3jv")
JSPL_COMPANY_ID = 3
BKR_COMPANY_ID = 2


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class SyncRequest(BaseModel):
    lookback_days: int = 30
    auto_deduct_paid: bool = False
    sync_all: bool = False
    warehouse_id: Optional[int] = None
    generate_pos_bill: bool = True
    invoice_prefix: str = "JGST"


class OrderItemSchema(BaseModel):
    sku: str
    quantity: int
    price_at_purchase: float
    product_title: Optional[str] = None


class ExtraDeductItem(BaseModel):
    sku: str
    product_id: Optional[int] = None
    product_name: Optional[str] = None
    quantity: int = Field(1, gt=0)
    selling_price: float = Field(0.0, ge=0.0)
    discount_percent: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    discount: Optional[float] = Field(default=None, ge=0.0)
    gst_rate: Optional[float] = None
    hsn_sac: Optional[str] = None
    unit: Optional[str] = None
    is_freebie: bool = True


class DeductOrderRequest(BaseModel):
    warehouse_id: int
    extra_items: List[ExtraDeductItem] = []
    generate_pos_bill: bool = True
    invoice_prefix: str = "JGST"
    custom_invoice_number: Optional[str] = None
    payment_method: Optional[str] = None
    notes: Optional[str] = None


class GenerateBillRequest(BaseModel):
    warehouse_id: Optional[int] = None
    extra_items: List[ExtraDeductItem] = []
    invoice_prefix: str = "JGST"
    custom_invoice_number: Optional[str] = None
    payment_method: Optional[str] = None
    notes: Optional[str] = None


class DeductResponse(BaseModel):
    success: bool
    order_id: int
    inventory_status: str
    message: str
    warehouse_id: Optional[int] = None
    warehouse_code: Optional[str] = None
    sale_id: Optional[int] = None
    invoice_number: Optional[str] = None
    receipt: Optional[Dict[str, Any]] = None
    movements: List[Dict[str, Any]] = []


class BatchDeductRequest(BaseModel):
    warehouse_id: int
    order_ids: Optional[List[int]] = None
    generate_pos_bill: bool = True
    invoice_prefix: str = "JGST"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _resolve_active_jspl_warehouse(db: Session, warehouse_id: int) -> Warehouse:
    if not warehouse_id:
        raise HTTPException(
            status_code=400,
            detail="Please select a warehouse before deducting website inventory.",
        )
    wh = db.query(Warehouse).filter(
        Warehouse.id == warehouse_id,
        Warehouse.company_id == JSPL_COMPANY_ID,
        Warehouse.status == "ACTIVE",
    ).first()
    if not wh:
        raise HTTPException(
            status_code=400,
            detail=f"Selected warehouse (id={warehouse_id}) is not an active JSPL warehouse.",
        )
    return wh


def _find_or_replicate_jspl_product(db: Session, sku: str, product_id: Optional[int] = None) -> Optional[Product]:
    if product_id:
        prod = db.query(Product).filter(
            Product.id == product_id,
            Product.company_id == JSPL_COMPANY_ID,
        ).first()
        if prod:
            return prod

    norm = (sku or "").strip().upper()
    if not norm:
        return None
    prod = db.query(Product).filter(
        Product.company_id == JSPL_COMPANY_ID,
        func.upper(Product.sku) == norm,
    ).first()
    if prod:
        return prod

    # Replicate from peer company catalog cleanly if missing in JSPL
    src = db.query(Product).filter(func.upper(Product.sku) == norm).first()
    if not src:
        return None

    prod = Product(
        company_id=JSPL_COMPANY_ID,
        sku=src.sku,
        name=src.name,
        category=src.category,
        brand=src.brand,
        item_rate=src.item_rate,
        min_stock_level=src.min_stock_level,
        reorder_level=src.reorder_level,
        safety_stock=src.safety_stock,
        preferred_transfer_qty=src.preferred_transfer_qty,
        status=src.status or "Active",
        hsn=src.hsn,
        default_gst_rate=src.default_gst_rate,
        barcode=src.barcode,
        unit=src.unit,
    )
    db.add(prod)
    db.flush()

    whs = db.query(Warehouse).filter_by(company_id=JSPL_COMPANY_ID, status="ACTIVE").all()
    for d_wh in whs:
        inv = Inventory(company_id=JSPL_COMPANY_ID, warehouse_id=d_wh.id, product_id=prod.id)
        inv._allow_mutation = True
        inv.current_qty = 0
        inv.available_qty = 0
        inv.reserved_qty = 0
        inv._allow_mutation = False
        db.add(inv)
    db.flush()
    return prod


def _round_half_up_int(val: float) -> float:
    return float(int(val + 0.5))


def _clean_indian_phone(raw: Optional[str]) -> Optional[str]:
    """Strip leading +91 / 91 / 0 country-code prefix from Indian 10-digit mobile numbers."""
    if not raw or not str(raw).strip():
        return raw
    import re
    parts = re.split(r"[/,]", str(raw))
    cleaned_parts = []
    for part in parts:
        p = part.strip()
        if not p:
            continue
        digits = re.sub(r"\D", "", p)
        if len(digits) == 12 and digits.startswith("91"):
            cleaned_parts.append(digits[2:])
        elif len(digits) == 13 and digits.startswith("091"):
            cleaned_parts.append(digits[3:])
        elif len(digits) == 11 and digits.startswith("0"):
            cleaned_parts.append(digits[1:])
        elif len(digits) == 10:
            cleaned_parts.append(digits)
        else:
            cleaned_parts.append(p)
    return " / ".join(cleaned_parts) if cleaned_parts else raw


def _resolve_extra_unit_rate(db: Session, prod: Product, requested_price: float = 0.0) -> float:
    """Resolve base exclusive unit rate for 100% discounted/extra items (explicit > JSPL catalog > BKR catalog > latest sale)."""
    if requested_price and requested_price > 0:
        return round(float(requested_price), 2)
    if prod.item_rate and float(prod.item_rate) > 0:
        return round(float(prod.item_rate), 2)
    bkr_prod = (
        db.query(Product.item_rate)
        .filter(Product.company_id == BKR_COMPANY_ID, Product.sku == prod.sku, Product.item_rate > 0)
        .first()
    )
    if bkr_prod and bkr_prod[0]:
        return round(float(bkr_prod[0]), 2)
    latest_sale_rate = (
        db.query(SaleItem.selling_price)
        .filter(SaleItem.sku == prod.sku, SaleItem.selling_price > 0)
        .order_by(SaleItem.id.desc())
        .first()
    )
    if latest_sale_rate and latest_sale_rate[0]:
        return round(float(latest_sale_rate[0]), 2)
    return 0.0


def _create_pos_bill_for_halte_order(
    db: Session,
    order: HalteWebsiteOrder,
    warehouse: Optional[Warehouse],
    extra_items: Optional[List[ExtraDeductItem]] = None,
    invoice_prefix: str = "JGST",
    custom_invoice_number: Optional[str] = None,
    payment_method: Optional[str] = None,
    user: Optional[Any] = None,
    request: Optional[Request] = None,
) -> Dict[str, Any]:
    """Generate a POS Sale + SaleItems matching exact POS Tax Invoice format without re-deducting inventory."""
    from app.api.routers.pos import complete_sale, PosCheckoutRequest, PosCartItem, _build_invoice_dto

    idem_key = f"HALTE_POS_SALE_{order.order_id}"
    existing_sale = db.query(Sale).filter(
        Sale.company_id == JSPL_COMPANY_ID,
        Sale.status != "Cancelled",
        or_(
            Sale.idempotency_key == idem_key,
            Sale.buyer_order_no == str(order.order_id),
        ),
    ).first()
    if existing_sale:
        receipt = _build_invoice_dto(existing_sale, db)
        return {
            "sale_id": existing_sale.id,
            "invoice_number": receipt.get("invoice_number") or receipt.get("bill_number"),
            "receipt": receipt,
        }

    settings = db.query(CompanySettings).filter(CompanySettings.company_id == JSPL_COMPANY_ID).first()
    seller_gstin = (settings.gstin if settings else None) or ""
    seller_sc = clean_state_code(
        (seller_gstin[:2] if len(seller_gstin) >= 2 and seller_gstin[:2].isdigit() else None)
        or (settings.state_code if settings else None)
        or "04"
    )

    bill_addr = order.billing_address if isinstance(order.billing_address, dict) else {}
    ship_addr = order.shipping_address if isinstance(order.shipping_address, dict) else {}

    def _fmt_addr(addr: dict) -> Optional[str]:
        parts = [
            addr.get("address_line_1") or addr.get("line1"),
            addr.get("address_line_2") or addr.get("line2"),
            addr.get("city"),
            addr.get("state"),
            addr.get("zip_code") or addr.get("postal_code"),
        ]
        cleaned = ", ".join(str(p).strip() for p in parts if p and str(p).strip())
        return cleaned or None

    buyer_state = bill_addr.get("state") or order.ship_state or ship_addr.get("state")
    ship_state = ship_addr.get("state") or order.ship_state or buyer_state
    pos_state = ship_state or buyer_state
    buyer_sc = clean_state_code(pos_state, default=seller_sc)
    is_inter_state = (seller_sc != buyer_sc)

    order_items = list(order.items or [])
    extras = list(extra_items or [])

    # Proportionally scale website order items when coupon/shipping adjustments make
    # order.total_amount differ from sum(qty * price_at_purchase).
    raw_order_gross = sum(
        max(0, int(it.get("quantity", 1))) * max(0.0, float(it.get("price_at_purchase") or 0.0))
        for it in order_items
    )
    target_order_total = float(order.total_amount or 0.0)
    scale = (target_order_total / raw_order_gross) if (raw_order_gross > 0 and target_order_total > 0) else 1.0

    pos_items: List[PosCartItem] = []
    total_taxable = 0.0
    total_tax = 0.0
    grand_total = 0.0

    resolved_order_lines = []
    for idx, it in enumerate(order_items):
        sku = str(it.get("sku", "")).strip().upper()
        qty = int(it.get("quantity", 1))
        if not sku or qty <= 0:
            continue
        prod = _find_or_replicate_jspl_product(db, sku)
        if not prod:
            raise HTTPException(
                status_code=400,
                detail=f"SKU '{sku}' in website order #{order.order_id} was not found in JSPL or BKR catalog.",
            )
        raw_line_gross = round(qty * max(0.0, float(it.get("price_at_purchase") or prod.item_rate or 0.0)) * scale, 2)
        resolved_order_lines.append((prod, it.get("product_title"), qty, raw_line_gross))

    # Align final paid line total so coupon rounding matches order.total_amount to 2 decimals
    if resolved_order_lines and target_order_total > 0 and raw_order_gross > 0:
        running = sum(line[3] for line in resolved_order_lines[:-1])
        last = resolved_order_lines[-1]
        resolved_order_lines[-1] = (last[0], last[1], last[2], round(max(0.0, target_order_total - running), 2))

    def _append_cart_line(
        prod: Product,
        display_name: Optional[str],
        qty: int,
        incl_line_total: float,
        gst_override: Optional[float] = None,
        hsn_override: Optional[str] = None,
        unit_override: Optional[str] = None,
        is_freebie: bool = False,
        discount_pct: float = 0.0,
        excl_unit_rate: Optional[float] = None,
        discount_amt_override: Optional[float] = None,
    ):
        nonlocal total_taxable, total_tax, grand_total
        gst_rate = float(gst_override if gst_override is not None else (prod.default_gst_rate if prod.default_gst_rate is not None else 18.0))
        disc_amt = 0.0
        if excl_unit_rate is not None:
            unit_excl = round(float(excl_unit_rate), 2)
            gross_excl = round(qty * unit_excl, 2)
            if is_freebie or discount_pct >= 100.0:
                disc_amt = gross_excl
                taxable = 0.0
                cgst = 0.0
                sgst = 0.0
                igst = 0.0
                line_tot = 0.0
            else:
                if discount_amt_override is not None:
                    disc_amt = round(min(gross_excl, max(0.0, float(discount_amt_override))), 2)
                else:
                    disc_amt = round(min(gross_excl, max(0.0, gross_excl * (float(discount_pct or 0.0) / 100.0))), 2)
                taxable = round(max(0.0, gross_excl - disc_amt), 2)
                tax_amt = round(taxable * (gst_rate / 100.0), 2)
                if is_inter_state:
                    igst = tax_amt
                    cgst = 0.0
                    sgst = 0.0
                else:
                    half = round(tax_amt / 2.0, 2)
                    cgst = half
                    sgst = round(tax_amt - half, 2)
                    igst = 0.0
                line_tot = round(taxable + cgst + sgst + igst, 2)
        elif incl_line_total <= 0:
            taxable = 0.0
            cgst = 0.0
            sgst = 0.0
            igst = 0.0
            line_tot = 0.0
            unit_excl = 0.0
        else:
            # Deduce exclusive taxable value from tax-inclusive checkout total per AGENTS.md
            taxable = round(incl_line_total / (1.0 + (gst_rate / 100.0)), 2)
            unit_excl = round(taxable / qty, 2)
            tax_amt = round(incl_line_total - taxable, 2)
            if is_inter_state:
                igst = tax_amt
                cgst = 0.0
                sgst = 0.0
            else:
                half = round(tax_amt / 2.0, 2)
                cgst = half
                sgst = round(tax_amt - half, 2)
                igst = 0.0
            line_tot = round(taxable + cgst + sgst + igst, 2)

        final_name = (display_name or prod.name or prod.sku or "").strip()

        total_taxable += taxable
        total_tax += (cgst + sgst + igst)
        grand_total += line_tot

        pos_items.append(
            PosCartItem(
                product_id=prod.id,
                sku=prod.sku,
                product_name=final_name,
                hsn_sac=hsn_override or prod.hsn,
                unit=unit_override or prod.unit or "PIECE",
                warehouse_id=warehouse.id if warehouse else None,
                quantity=qty,
                selling_price=unit_excl,
                discount=disc_amt,
                gst_rate=gst_rate,
                taxable_amount=taxable,
                cgst=cgst,
                sgst=sgst,
                igst=igst,
                line_total=line_tot,
            )
        )

    for prod, ptitle, qty, incl_line_total in resolved_order_lines:
        _append_cart_line(prod, ptitle or prod.name, qty, incl_line_total, is_freebie=False)

    for ext in extras:
        ext_prod = _find_or_replicate_jspl_product(db, ext.sku, product_id=ext.product_id)
        if not ext_prod:
            raise HTTPException(
                status_code=400,
                detail=f"Added item SKU '{ext.sku}' was not found in JSPL or BKR catalog.",
            )
        qty_ext = int(ext.quantity or 1)
        disc_pct = (
            float(ext.discount_percent)
            if ext.discount_percent is not None
            else (100.0 if (ext.is_freebie or float(ext.selling_price or 0.0) <= 0.0) else 0.0)
        )
        is_free_item = bool(ext.is_freebie or disc_pct >= 100.0)
        resolved_rate = _resolve_extra_unit_rate(db, ext_prod, float(ext.selling_price or 0.0))
        _append_cart_line(
            ext_prod,
            ext.product_name or ext_prod.name,
            qty_ext,
            0.0,
            gst_override=ext.gst_rate,
            hsn_override=ext.hsn_sac,
            unit_override=ext.unit,
            is_freebie=is_free_item,
            discount_pct=(100.0 if is_free_item else disc_pct),
            excl_unit_rate=resolved_rate,
            discount_amt_override=ext.discount,
        )

    if not pos_items:
        raise HTTPException(status_code=400, detail=f"Order #{order.order_id} has no valid items to bill.")

    ord_state_l = (order.order_state or "").strip().lower()
    default_pay = "Online" if ord_state_l in ("paid", "shipped", "delivered", "processing") else "COD"
    chosen_pay = (payment_method or "").strip() or default_pay

    clean_phone = _clean_indian_phone(order.customer_phone)
    pos_req = PosCheckoutRequest(
        idempotency_key=idem_key,
        customer_name=order.customer_name or "Website Customer",
        customer_mobile=clean_phone,
        customer_phone=clean_phone,
        customer_email=order.customer_email,
        customer_address=_fmt_addr(bill_addr) or _fmt_addr(ship_addr),
        customer_state=buyer_state,
        customer_state_code=buyer_sc,
        place_of_supply=pos_state,
        shipping_name=order.customer_name,
        shipping_address=_fmt_addr(ship_addr),
        shipping_state=ship_state,
        shipping_state_code=clean_state_code(ship_state, default=buyer_sc),
        invoice_type="B2C",
        invoice_prefix=(invoice_prefix or "JGST").strip().upper(),
        custom_invoice_number=custom_invoice_number.strip() if custom_invoice_number and custom_invoice_number.strip() else None,
        buyer_order_no=str(order.order_id),
        buyer_order_date=order.order_time.strftime("%Y-%m-%d") if order.order_time else None,
        delivery_note=f"Halte.in Website Order #{order.order_id}",
        dispatch_through=warehouse.code if warehouse else None,
        destination=order.ship_city or ship_addr.get("city"),
        origin_warehouse_id=warehouse.id if warehouse else None,
        skip_inventory_update=True,
        transaction_origin="WEBSITE_HALTE",
        payment_method=chosen_pay,
        payment_reference=f"HALTE-{order.order_id}",
        total_taxable_amount=round(total_taxable, 2),
        total_tax=round(total_tax, 2),
        grand_total=_round_half_up_int(grand_total),
        items=pos_items,
    )

    from types import SimpleNamespace
    safe_user = SimpleNamespace(id=getattr(user, "id", None)) if user is not None else SimpleNamespace(id=None)
    sale_res = complete_sale(
        request=request,
        payload=pos_req,
        company_id=JSPL_COMPANY_ID,
        db=db,
        user=safe_user,
        commit=False,
    )
    receipt = sale_res.get("receipt") or {}
    return {
        "sale_id": receipt.get("id"),
        "invoice_number": receipt.get("invoice_number") or receipt.get("bill_number"),
        "receipt": receipt,
    }


def execute_order_deduction(
    db: Session,
    order: HalteWebsiteOrder,
    warehouse_id: int,
    extra_items: Optional[List[ExtraDeductItem]] = None,
    generate_pos_bill: bool = True,
    invoice_prefix: str = "JGST",
    custom_invoice_number: Optional[str] = None,
    payment_method: Optional[str] = None,
    notes: Optional[str] = None,
    user: Optional[Any] = None,
    request: Optional[Request] = None,
) -> Dict[str, Any]:
    wh = _resolve_active_jspl_warehouse(db, warehouse_id)
    user_id = getattr(user, "id", None) if user else None

    if order.inventory_status == "DEDUCTED":
        logger.info(f"Order {order.order_id} is already deducted. Skipping deduction.")
        return {
            "movements": [],
            "warehouse_id": wh.id,
            "warehouse_code": wh.code,
            "sale_id": None,
            "invoice_number": None,
            "receipt": None,
        }

    items = list(order.items or [])
    extras = list(extra_items or [])
    if not items and not extras:
        raise HTTPException(
            status_code=400,
            detail=f"Order {order.order_id} has no line items to deduct.",
        )

    movements_created: List[Dict[str, Any]] = []
    movement_ids: List[int] = list(order.deducted_movement_ids or [])

    # Combine website order items and added freebies/extra items
    lines_to_deduct: List[Dict[str, Any]] = []
    for idx, itm in enumerate(items):
        sku = str(itm.get("sku", "")).strip().upper()
        qty = int(itm.get("quantity", 1))
        if sku and qty > 0:
            lines_to_deduct.append({
                "sku": sku,
                "product_id": None,
                "qty": qty,
                "is_freebie": False,
                "op_id": f"DEDUCT_HALTE_{order.order_id}_{sku}_{idx}",
            })

    for idx, ext in enumerate(extras):
        sku = (ext.sku or "").strip().upper()
        qty = int(ext.quantity or 1)
        if sku and qty > 0:
            is_free_ext = bool(ext.is_freebie or (ext.discount_percent is not None and float(ext.discount_percent) >= 100.0))
            lines_to_deduct.append({
                "sku": sku,
                "product_id": ext.product_id,
                "qty": qty,
                "is_freebie": is_free_ext,
                "op_id": f"DEDUCT_HALTE_EXTRA_{order.order_id}_{sku}_{idx}",
            })

    for line in lines_to_deduct:
        prod = _find_or_replicate_jspl_product(db, line["sku"], product_id=line["product_id"])
        if not prod:
            raise HTTPException(
                status_code=400,
                detail=f"SKU '{line['sku']}' was not found in JSPL or BKR catalog.",
            )

        note_prefix = "100% discounted item added during Halte.in dispatch" if line["is_freebie"] else "Deducted for Halte.in web order"
        note_text = f"{note_prefix} #{order.order_id} from {wh.code}"
        if notes and notes.strip():
            note_text = f"{note_text} | {notes.strip()}"

        movement = InventoryEventEngine.process_event(
            db=db,
            company_id=JSPL_COMPANY_ID,
            product_sku=prod.sku,
            warehouse_id=wh.id,
            quantity=line["qty"],
            event_type="DEDUCT",
            source="WEBSITE_HALTE",
            reference_id=f"HALTE-ORD-{order.order_id}",
            user_id=user_id,
            metadata_payload={
                "operation_id": line["op_id"],
                "order_id": order.order_id,
                "warehouse_id": wh.id,
                "warehouse_code": wh.code,
                "warehouse_name": wh.name,
                "customer_name": order.customer_name,
                "channel": "halte.in",
                "is_freebie": line["is_freebie"],
                "notes": note_text,
            },
            allow_negative_stock=True,
        )
        movement_ids.append(movement.id)
        movements_created.append({
            "movement_id": movement.id,
            "sku": prod.sku,
            "quantity": line["qty"],
            "is_freebie": line["is_freebie"],
            "warehouse_code": wh.code,
            "balance_after": movement.qty_after,
        })

    bill_info: Dict[str, Any] = {"sale_id": None, "invoice_number": None, "receipt": None}
    if generate_pos_bill:
        bill_info = _create_pos_bill_for_halte_order(
            db=db,
            order=order,
            warehouse=wh,
            extra_items=extras,
            invoice_prefix=invoice_prefix,
            custom_invoice_number=custom_invoice_number,
            payment_method=payment_method,
            user=user,
            request=request,
        )

    order.inventory_status = "DEDUCTED"
    order.deducted_at = datetime.utcnow()
    order.deducted_movement_ids = movement_ids
    order.error_message = None
    db.commit()

    return {
        "movements": movements_created,
        "warehouse_id": wh.id,
        "warehouse_code": wh.code,
        "sale_id": bill_info.get("sale_id"),
        "invoice_number": bill_info.get("invoice_number"),
        "receipt": bill_info.get("receipt"),
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/deduct-context")
def get_halte_deduct_context(
    warehouse_id: Optional[int] = Query(None),
    skus: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Return active JSPL warehouses, POS invoice prefixes, and optional stock per SKU in chosen warehouse."""
    whs = (
        db.query(Warehouse)
        .filter(Warehouse.company_id == JSPL_COMPANY_ID, Warehouse.status == "ACTIVE")
        .all()
    )
    whs_sorted = sorted(
        whs,
        key=lambda w: (
            0 if w.warehouse_type == WarehouseType.CENTRAL else 1,
            0 if (w.code or "").upper().startswith("CHD") else (1 if (w.code or "").upper() == "VSHB" else 2),
            w.id,
        ),
    )

    stock_map: Dict[str, int] = {}
    if warehouse_id and skus:
        sku_list = [s.strip().upper() for s in skus.split(",") if s and s.strip()]
        if sku_list:
            rows = (
                db.query(func.upper(Product.sku), func.coalesce(Inventory.available_qty, 0))
                .join(Inventory, Inventory.product_id == Product.id)
                .filter(
                    Product.company_id == JSPL_COMPANY_ID,
                    Inventory.company_id == JSPL_COMPANY_ID,
                    Inventory.warehouse_id == warehouse_id,
                    func.upper(Product.sku).in_(sku_list),
                )
                .all()
            )
            stock_map = {s: int(q or 0) for s, q in rows}

    return {
        "company_id": JSPL_COMPANY_ID,
        "default_invoice_prefix": "JGST",
        "available_prefixes": ["JGST", "GST", "MFN"],
        "warehouses": [
            {
                "id": w.id,
                "code": w.code,
                "name": w.name,
                "warehouse_type": w.warehouse_type.value if hasattr(w.warehouse_type, "value") else str(w.warehouse_type),
            }
            for w in whs_sorted
        ],
        "stock_by_sku": stock_map,
    }


@router.get("/products/search")
def search_halte_products(
    q: str = Query(""),
    warehouse_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    """Search active JSPL products for adding 100% discounted or extra items during website order deduction."""
    term = (q or "").strip()
    if len(term) < 1:
        return []

    like = f"%{term}%"
    prods = (
        db.query(Product)
        .filter(
            Product.company_id == JSPL_COMPANY_ID,
            or_(Product.status == "Active", Product.status == None),
            or_(
                Product.sku.ilike(like),
                Product.name.ilike(like),
                Product.brand.ilike(like),
                Product.barcode.ilike(like),
            ),
        )
        .order_by(Product.sku.asc())
        .limit(25)
        .all()
    )
    if not prods:
        return []

    prod_ids = [p.id for p in prods]
    inv_q = db.query(
        Inventory.product_id,
        func.sum(func.coalesce(Inventory.available_qty, 0)),
    ).filter(
        Inventory.company_id == JSPL_COMPANY_ID,
        Inventory.product_id.in_(prod_ids),
    )
    if warehouse_id:
        inv_q = inv_q.filter(Inventory.warehouse_id == warehouse_id)
    inv_map = {pid: int(qty or 0) for pid, qty in inv_q.group_by(Inventory.product_id).all()}

    skus = [p.sku for p in prods if p.sku]
    bkr_rates = {}
    if skus:
        for b_sku, b_rate in (
            db.query(Product.sku, Product.item_rate)
            .filter(Product.company_id == BKR_COMPANY_ID, Product.sku.in_(skus), Product.item_rate > 0)
            .all()
        ):
            bkr_rates[b_sku] = float(b_rate or 0.0)

    return [
        {
            "product_id": p.id,
            "sku": p.sku,
            "name": p.name,
            "hsn": p.hsn or "",
            "unit": p.unit or "PIECE",
            "gst_rate": float(p.default_gst_rate if p.default_gst_rate is not None else 18.0),
            "item_rate": float(p.item_rate if (p.item_rate and float(p.item_rate) > 0) else bkr_rates.get(p.sku, 0.0)),
            "available_stock": inv_map.get(p.id, 0),
        }
        for p in prods
    ]


@router.get("/stats")
def get_halte_order_stats(db: Session = Depends(get_db)):
    """Summary metrics of Halte.in website orders in a single aggregate query."""
    row = db.query(
        func.count(HalteWebsiteOrder.order_id).label("total_orders"),
        func.coalesce(func.sum(HalteWebsiteOrder.total_amount), 0.0).label("total_revenue"),
        func.count(case((
            (HalteWebsiteOrder.inventory_status == "PENDING")
            & (func.lower(HalteWebsiteOrder.order_state).in_(["paid", "shipped", "delivered", "processing"])),
            1,
        ))).label("pending_deduction"),
        func.count(case((HalteWebsiteOrder.inventory_status == "PENDING", 1))).label("unprocessed_count"),
        func.count(case((HalteWebsiteOrder.inventory_status == "DEDUCTED", 1))).label("deducted_count"),
        func.count(case((HalteWebsiteOrder.inventory_status == "SKIPPED", 1))).label("skipped_count"),
        func.count(case((func.lower(HalteWebsiteOrder.order_state) == "unpaid", 1))).label("unpaid_count"),
        func.max(HalteWebsiteOrder.order_time).label("latest_order_time"),
    ).first()

    return {
        "total_orders": int(row.total_orders or 0) if row else 0,
        "total_revenue": round(float(row.total_revenue or 0.0), 2) if row else 0.0,
        "pending_deduction": int(row.pending_deduction or 0) if row else 0,
        "unprocessed_count": int(row.unprocessed_count or 0) if row else 0,
        "deducted_count": int(row.deducted_count or 0) if row else 0,
        "skipped_count": int(row.skipped_count or 0) if row else 0,
        "unpaid_count": int(row.unpaid_count or 0) if row else 0,
        "latest_order_time": row.latest_order_time.isoformat() if row and row.latest_order_time else None,
        "company_name": "JSPL",
    }


@router.get("")
def list_halte_orders(
    page: int = Query(1, ge=1),
    limit: int = Query(500, ge=1, le=1000),
    inventory_status: Optional[str] = Query(None),
    order_state: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """List website orders fetched from Halte.in, with day-interval filtering, linked POS bill, and warehouse."""
    from datetime import timedelta

    query = db.query(HalteWebsiteOrder)

    if inventory_status and isinstance(inventory_status, str):
        query = query.filter(HalteWebsiteOrder.inventory_status == inventory_status.upper())

    if order_state and isinstance(order_state, str):
        query = query.filter(func.lower(HalteWebsiteOrder.order_state) == order_state.lower())

    if date_from:
        try:
            d_from = datetime.strptime(date_from.strip()[:10], "%Y-%m-%d") - timedelta(hours=5, minutes=30)
            query = query.filter(HalteWebsiteOrder.order_time >= d_from)
        except ValueError:
            pass

    if date_to:
        try:
            d_to = datetime.strptime(date_to.strip()[:10], "%Y-%m-%d") + timedelta(days=1) - timedelta(hours=5, minutes=30)
            query = query.filter(HalteWebsiteOrder.order_time < d_to)
        except ValueError:
            pass

    if search and isinstance(search, str):
        search_pattern = f"%{search.strip()}%"
        if search.strip().isdigit():
            query = query.filter(
                or_(
                    HalteWebsiteOrder.order_id == int(search.strip()),
                    HalteWebsiteOrder.customer_phone.ilike(search_pattern)
                )
            )
        else:
            query = query.filter(
                or_(
                    HalteWebsiteOrder.customer_name.ilike(search_pattern),
                    HalteWebsiteOrder.customer_phone.ilike(search_pattern),
                    HalteWebsiteOrder.ship_city.ilike(search_pattern),
                    HalteWebsiteOrder.ship_state.ilike(search_pattern)
                )
            )

    total = query.count()
    offset = (page - 1) * limit
    orders = query.order_by(desc(HalteWebsiteOrder.order_time), desc(HalteWebsiteOrder.order_id)).offset(offset).limit(limit).all()

    # Lookup linked POS bills and deducted warehouse codes for the current page
    order_id_strs = [str(o.order_id) for o in orders]
    sale_by_order: Dict[str, tuple] = {}
    wh_by_order: Dict[str, str] = {}

    if order_id_strs:
        linked_sales = (
            db.query(Sale.buyer_order_no, Sale.id, Sale.invoice_number, Sale.bill_number)
            .filter(
                Sale.company_id == JSPL_COMPANY_ID,
                Sale.status != "Cancelled",
                Sale.buyer_order_no.in_(order_id_strs),
            )
            .order_by(Sale.id.desc())
            .all()
        )
        for bno, sid, inv_no, bill_no in linked_sales:
            if bno and bno not in sale_by_order:
                sale_by_order[bno] = (sid, inv_no or bill_no)

        refs = [f"HALTE-ORD-{oid}" for oid in order_id_strs]
        wh_rows = (
            db.query(InventoryMovement.reference_id, Warehouse.code)
            .join(Warehouse, Warehouse.id == InventoryMovement.warehouse_id)
            .filter(
                InventoryMovement.company_id == JSPL_COMPANY_ID,
                InventoryMovement.source == "WEBSITE_HALTE",
                InventoryMovement.reference_id.in_(refs),
            )
            .order_by(InventoryMovement.id.desc())
            .all()
        )
        for ref_id, wcode in wh_rows:
            oid_str = (ref_id or "").replace("HALTE-ORD-", "")
            if oid_str and oid_str not in wh_by_order:
                wh_by_order[oid_str] = wcode

    return {
        "success": True,
        "total": total,
        "page": page,
        "limit": limit,
        "orders": [
            {
                "order_id": o.order_id,
                "order_time": o.order_time.isoformat() if o.order_time else None,
                "order_state": o.order_state,
                "total_amount": float(o.total_amount or 0),
                "customer_name": o.customer_name,
                "customer_phone": _clean_indian_phone(o.customer_phone),
                "customer_email": o.customer_email,
                "ship_city": o.ship_city,
                "ship_state": o.ship_state,
                "ship_postal_code": o.ship_postal_code,
                "shipping_address": o.shipping_address,
                "billing_address": o.billing_address,
                "items": o.items or [],
                "item_count": sum(int(it.get("quantity", 1)) for it in (o.items or [])),
                "inventory_status": o.inventory_status,
                "deducted_at": o.deducted_at.isoformat() if o.deducted_at else None,
                "deducted_warehouse_code": wh_by_order.get(str(o.order_id)),
                "linked_sale_id": sale_by_order[str(o.order_id)][0] if str(o.order_id) in sale_by_order else None,
                "linked_invoice_number": sale_by_order[str(o.order_id)][1] if str(o.order_id) in sale_by_order else None,
                "error_message": o.error_message,
            }
            for o in orders
        ]
    }


def sync_halte_website_orders(
    db: Session,
    lookback_days: int = 30,
    sync_all: bool = False,
    auto_deduct_paid: bool = False,
    warehouse_id: Optional[int] = None,
    generate_pos_bill: bool = True,
    invoice_prefix: str = "JGST",
    user: Optional[Any] = None,
) -> Dict[str, Any]:
    """Fetch latest website orders from Halte.in and upsert into halte_website_orders."""
    if auto_deduct_paid and not warehouse_id:
        raise HTTPException(
            status_code=400,
            detail="Please select a warehouse before auto-deducting website orders.",
        )

    url = f"{HALTE_API_URL}/api/haltedb/orders"
    headers = {"x-api-key": HALTE_API_KEY}
    params = {"format": "grouped"}
    if sync_all:
        params["sync_all"] = "true"
    else:
        params["lookback_days"] = lookback_days

    res = requests.get(url, headers=headers, params=params, timeout=25)
    res.raise_for_status()
    data = res.json()

    raw_orders = data.get("orders", data) if isinstance(data, dict) else data
    if not isinstance(raw_orders, list):
        raise ValueError("Unexpected response format from Halte.in API")

    from psycopg2.extras import execute_values, Json

    rows = []
    for ord_data in raw_orders:
        order_id = ord_data.get("order_id")
        if not order_id:
            continue

        order_time_raw = ord_data.get("order_time")
        parsed_order_time = None
        if order_time_raw:
            try:
                parsed_order_time = datetime.fromisoformat(order_time_raw.replace("Z", "+00:00"))
            except Exception:
                pass

        rows.append((
            order_id,
            parsed_order_time,
            ord_data.get("order_state", "UNPAID"),
            float(ord_data.get("total_amount") or 0.0),
            ord_data.get("customer_name"),
            _clean_indian_phone(ord_data.get("customer_phone")),
            ord_data.get("customer_email"),
            ord_data.get("ship_city"),
            ord_data.get("ship_state"),
            ord_data.get("ship_postal_code"),
            Json(ord_data.get("shipping_address") or {}),
            Json(ord_data.get("billing_address") or {}),
            Json(ord_data.get("items") or []),
            "PENDING",
            datetime.utcnow(),
        ))

    if rows:
        raw_conn = db.connection().connection
        with raw_conn.cursor() as cur:
            query = """
                INSERT INTO halte_website_orders (
                    order_id,
                    order_time,
                    order_state,
                    total_amount,
                    customer_name,
                    customer_phone,
                    customer_email,
                    ship_city,
                    ship_state,
                    ship_postal_code,
                    shipping_address,
                    billing_address,
                    items,
                    inventory_status,
                    updated_at
                ) VALUES %s
                ON CONFLICT (order_id) DO UPDATE SET
                    order_time = EXCLUDED.order_time,
                    order_state = EXCLUDED.order_state,
                    total_amount = EXCLUDED.total_amount,
                    customer_name = COALESCE(EXCLUDED.customer_name, halte_website_orders.customer_name),
                    customer_phone = COALESCE(EXCLUDED.customer_phone, halte_website_orders.customer_phone),
                    customer_email = COALESCE(EXCLUDED.customer_email, halte_website_orders.customer_email),
                    ship_city = COALESCE(EXCLUDED.ship_city, halte_website_orders.ship_city),
                    ship_state = COALESCE(EXCLUDED.ship_state, halte_website_orders.ship_state),
                    ship_postal_code = COALESCE(EXCLUDED.ship_postal_code, halte_website_orders.ship_postal_code),
                    shipping_address = EXCLUDED.shipping_address,
                    billing_address = EXCLUDED.billing_address,
                    items = EXCLUDED.items,
                    updated_at = EXCLUDED.updated_at
            """
            execute_values(cur, query, rows)
        db.commit()

    recon_summary = _reconcile_halte_orders_with_pos(db)

    auto_deducted_count = 0
    if auto_deduct_paid and warehouse_id:
        pending_orders = db.query(HalteWebsiteOrder).filter(
            HalteWebsiteOrder.inventory_status == "PENDING",
            func.lower(HalteWebsiteOrder.order_state).in_(["paid", "shipped", "delivered"]),
        ).all()
        for ord_obj in pending_orders:
            try:
                execute_order_deduction(
                    db=db,
                    order=ord_obj,
                    warehouse_id=warehouse_id,
                    generate_pos_bill=generate_pos_bill,
                    invoice_prefix=invoice_prefix,
                    user=user,
                )
                auto_deducted_count += 1
            except Exception as e:
                logger.error(f"Auto-deduction error on order #{ord_obj.order_id}: {e}")

    return {
        "success": True,
        "message": f"Halte orders sync completed. Synced {len(rows)} orders (matched {recon_summary['matched_pos']} already billed in POS).",
        "total_fetched": len(raw_orders),
        "rows_upserted": len(rows),
        "matched_pos": recon_summary["matched_pos"],
        "skipped_cancelled": recon_summary["skipped_cancelled"],
        "auto_deducted": auto_deducted_count,
    }


def _reconcile_halte_orders_with_pos(db: Session) -> Dict[str, int]:
    """Mark PENDING Halte orders that are Cancelled (SKIPPED) or already billed in POS (DEDUCTED)."""
    import re
    from sqlalchemy.orm import joinedload

    def _norm_phone(val: Optional[str]) -> str:
        d = re.sub(r"\D", "", val or "")
        return d[-10:] if len(d) >= 10 else d

    pending_orders = (
        db.query(HalteWebsiteOrder)
        .filter(HalteWebsiteOrder.inventory_status == "PENDING")
        .order_by(desc(HalteWebsiteOrder.order_time))
        .all()
    )
    if not pending_orders:
        return {"matched_pos": 0, "skipped_cancelled": 0}

    skipped_cancelled = 0
    active_pending = []
    for o in pending_orders:
        if (o.order_state or "").strip().lower() == "cancelled":
            o.inventory_status = "SKIPPED"
            o.error_message = "Cancelled order on Halte.in"
            skipped_cancelled += 1
        else:
            active_pending.append(o)

    matched_pos = 0
    if active_pending:
        sales = (
            db.query(Sale)
            .options(joinedload(Sale.items))
            .filter(Sale.company_id == JSPL_COMPANY_ID, Sale.status != "Cancelled")
            .order_by(Sale.id.desc())
            .all()
        )
        by_bno: Dict[str, Sale] = {}
        for s in sales:
            bno = (s.buyer_order_no or "").strip()
            if bno and bno not in by_bno:
                by_bno[bno] = s

        used_sale_ids = set()
        remaining = []
        for o in active_pending:
            s = by_bno.get(str(o.order_id))
            if s:
                o.inventory_status = "DEDUCTED"
                o.deducted_at = s.sale_date or s.created_at or datetime.utcnow()
                o.error_message = None
                used_sale_ids.add(s.id)
                matched_pos += 1
            else:
                remaining.append(o)

        for o in remaining:
            if not o.order_time:
                continue
            op = _norm_phone(o.customer_phone)
            if len(op) != 10:
                continue
            o_skus: Dict[str, int] = {}
            for it in (o.items or []):
                sk = str(it.get("sku") or "").strip().upper()
                if sk:
                    o_skus[sk] = o_skus.get(sk, 0) + int(it.get("quantity") or 1)
            if not o_skus:
                continue
            o_tot = float(o.total_amount or 0.0)
            o_date = o.order_time.date()

            best_sale = None
            best_diff = 999
            for s in sales:
                if s.id in used_sale_ids:
                    continue
                bno = (s.buyer_order_no or "").strip()
                if bno and bno.isdigit() and int(bno) > 10000:
                    continue
                s_dt = s.sale_date or s.created_at
                if not s_dt:
                    continue
                day_diff = (s_dt.date() - o_date).days
                if day_diff < -2 or day_diff > 30:
                    continue
                sp_m = _norm_phone(s.customer_mobile)
                sp_p = _norm_phone(s.customer_phone)
                if op != sp_m and op != sp_p:
                    continue
                if abs(o_tot - float(s.grand_total or 0.0)) > 5.0:
                    continue
                s_skus: Dict[str, int] = {}
                for si in (s.items or []):
                    sk = str(si.sku or "").strip().upper()
                    if sk:
                        s_skus[sk] = s_skus.get(sk, 0) + int(si.quantity or 0)
                if all(s_skus.get(k, 0) == v for k, v in o_skus.items()):
                    if abs(day_diff) < best_diff:
                        best_diff = abs(day_diff)
                        best_sale = s

            if best_sale:
                o.inventory_status = "DEDUCTED"
                o.deducted_at = best_sale.sale_date or best_sale.created_at or datetime.utcnow()
                o.error_message = None
                if not (best_sale.buyer_order_no or "").strip() or (
                    best_sale.buyer_order_no.strip().isdigit() and len(best_sale.buyer_order_no.strip()) <= 5
                ):
                    best_sale.buyer_order_no = str(o.order_id)
                used_sale_ids.add(best_sale.id)
                matched_pos += 1

    if skipped_cancelled or matched_pos:
        db.commit()

    return {"matched_pos": matched_pos, "skipped_cancelled": skipped_cancelled}


@router.post("/reconcile-pos")
def reconcile_halte_with_pos(db: Session = Depends(get_db)):
    """Scan PENDING Halte website orders against existing POS bills and mark matched/cancelled ones cleanly."""
    return {"success": True, **_reconcile_halte_orders_with_pos(db)}


@router.post("/sync")
def sync_orders_from_halte(
    req: SyncRequest = SyncRequest(),
    db: Session = Depends(get_db),
    current_user: Optional[Any] = Depends(get_current_user)
):
    """Fetch latest website orders from Halte.in (warehouse must be supplied if auto-deducting)."""
    try:
        return sync_halte_website_orders(
            db=db,
            lookback_days=req.lookback_days,
            sync_all=req.sync_all,
            auto_deduct_paid=req.auto_deduct_paid,
            warehouse_id=req.warehouse_id,
            generate_pos_bill=req.generate_pos_bill,
            invoice_prefix=req.invoice_prefix,
            user=current_user,
        )
    except HTTPException:
        raise
    except requests.RequestException as e:
        logger.error(f"Failed to fetch orders from Halte.in: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Unable to connect to Halte.in API ({str(e)})"
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))


@router.post("/{order_id}/deduct", response_model=DeductResponse)
def deduct_order_inventory(
    order_id: int,
    req: DeductOrderRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: Optional[Any] = Depends(get_current_user)
):
    """Deduct a website order (plus any 100% discounted/extra items) from the chosen JSPL warehouse and generate a POS format bill."""
    order = db.query(HalteWebsiteOrder).filter(HalteWebsiteOrder.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail=f"Halte website order #{order_id} not found in system.")

    if order.inventory_status == "DEDUCTED":
        existing_sale = db.query(Sale).filter(
            Sale.company_id == JSPL_COMPANY_ID,
            Sale.status != "Cancelled",
            Sale.buyer_order_no == str(order_id),
        ).order_by(Sale.id.desc()).first()
        return DeductResponse(
            success=True,
            order_id=order_id,
            inventory_status="DEDUCTED",
            sale_id=existing_sale.id if existing_sale else None,
            invoice_number=(existing_sale.invoice_number or existing_sale.bill_number) if existing_sale else None,
            message=f"Order #{order_id} was already deducted from JSPL inventory."
        )

    try:
        res = execute_order_deduction(
            db=db,
            order=order,
            warehouse_id=req.warehouse_id,
            extra_items=req.extra_items,
            generate_pos_bill=req.generate_pos_bill,
            invoice_prefix=req.invoice_prefix,
            custom_invoice_number=req.custom_invoice_number,
            payment_method=req.payment_method,
            notes=req.notes,
            user=current_user,
            request=request,
        )
        inv_msg = f" and POS Bill {res['invoice_number']} created" if res.get("invoice_number") else ""
        return DeductResponse(
            success=True,
            order_id=order_id,
            inventory_status="DEDUCTED",
            warehouse_id=res["warehouse_id"],
            warehouse_code=res["warehouse_code"],
            sale_id=res.get("sale_id"),
            invoice_number=res.get("invoice_number"),
            receipt=res.get("receipt"),
            message=f"Order #{order_id} deducted from {res['warehouse_code']}{inv_msg}.",
            movements=res["movements"],
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        order = db.query(HalteWebsiteOrder).filter(HalteWebsiteOrder.order_id == order_id).first()
        if order:
            order.error_message = str(e)
            db.commit()
        raise HTTPException(
            status_code=500,
            detail=f"Failed to deduct order #{order_id}: {str(e)}"
        )


@router.post("/{order_id}/generate-bill", response_model=DeductResponse)
def generate_pos_bill_for_order(
    order_id: int,
    req: GenerateBillRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: Optional[Any] = Depends(get_current_user),
):
    """Create a POS format bill for an already-deducted website order (deducting any newly added 100% discounted items from the chosen warehouse)."""
    order = db.query(HalteWebsiteOrder).filter(HalteWebsiteOrder.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail=f"Halte website order #{order_id} not found.")

    wh = _resolve_active_jspl_warehouse(db, req.warehouse_id) if req.warehouse_id else None
    if req.extra_items and not wh:
        raise HTTPException(status_code=400, detail="Please select a warehouse to deduct added extra items.")

    try:
        user_id = getattr(current_user, "id", None) if current_user else None
        movements_created: List[Dict[str, Any]] = []
        movement_ids: List[int] = list(order.deducted_movement_ids or [])

        if req.extra_items and wh:
            for idx, ext in enumerate(req.extra_items):
                sku = (ext.sku or "").strip().upper()
                qty = int(ext.quantity or 1)
                if not sku or qty <= 0:
                    continue
                prod = _find_or_replicate_jspl_product(db, sku, product_id=ext.product_id)
                if not prod:
                    raise HTTPException(status_code=400, detail=f"Added item SKU '{sku}' not found.")
                mov = InventoryEventEngine.process_event(
                    db=db,
                    company_id=JSPL_COMPANY_ID,
                    product_sku=prod.sku,
                    warehouse_id=wh.id,
                    quantity=qty,
                    event_type="DEDUCT",
                    source="WEBSITE_HALTE",
                    reference_id=f"HALTE-ORD-{order.order_id}",
                    user_id=user_id,
                    metadata_payload={
                        "operation_id": f"DEDUCT_HALTE_EXTRA_BILL_{order.order_id}_{prod.sku}_{idx}",
                        "order_id": order.order_id,
                        "warehouse_id": wh.id,
                        "warehouse_code": wh.code,
                        "warehouse_name": wh.name,
                        "customer_name": order.customer_name,
                        "channel": "halte.in",
                        "is_freebie": bool(ext.is_freebie or (ext.discount_percent is not None and float(ext.discount_percent) >= 100.0)),
                        "notes": f"100% discounted item added with POS bill for Halte order #{order.order_id} from {wh.code}",
                    },
                    allow_negative_stock=True,
                )
                movement_ids.append(mov.id)
                movements_created.append({
                    "movement_id": mov.id,
                    "sku": prod.sku,
                    "quantity": qty,
                    "warehouse_code": wh.code,
                    "balance_after": mov.qty_after,
                })
            order.deducted_movement_ids = movement_ids

        bill_info = _create_pos_bill_for_halte_order(
            db=db,
            order=order,
            warehouse=wh,
            extra_items=req.extra_items,
            invoice_prefix=req.invoice_prefix,
            custom_invoice_number=req.custom_invoice_number,
            payment_method=req.payment_method,
            user=current_user,
            request=request,
        )
        db.commit()
        return DeductResponse(
            success=True,
            order_id=order_id,
            inventory_status=order.inventory_status,
            warehouse_id=wh.id if wh else None,
            warehouse_code=wh.code if wh else None,
            sale_id=bill_info.get("sale_id"),
            invoice_number=bill_info.get("invoice_number"),
            receipt=bill_info.get("receipt"),
            message=f"POS Bill {bill_info.get('invoice_number')} ready for order #{order_id}.",
            movements=movements_created,
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to create POS bill for order #{order_id}: {str(e)}")


@router.post("/batch-deduct")
def batch_deduct_orders(
    req: BatchDeductRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: Optional[Any] = Depends(get_current_user)
):
    """Deduct multiple pending orders from the selected JSPL warehouse and optionally generate POS bills."""
    wh = _resolve_active_jspl_warehouse(db, req.warehouse_id)
    query = db.query(HalteWebsiteOrder).filter(HalteWebsiteOrder.inventory_status == "PENDING")

    if req.order_ids:
        query = query.filter(HalteWebsiteOrder.order_id.in_(req.order_ids))
    else:
        query = query.filter(func.lower(HalteWebsiteOrder.order_state).in_(["paid", "shipped", "delivered"]))

    orders_to_process = query.all()
    successful = []
    created_bills = []
    failed = []

    for order in orders_to_process:
        try:
            res = execute_order_deduction(
                db=db,
                order=order,
                warehouse_id=wh.id,
                generate_pos_bill=req.generate_pos_bill,
                invoice_prefix=req.invoice_prefix,
                user=current_user,
                request=request,
            )
            successful.append(order.order_id)
            if res.get("sale_id"):
                created_bills.append({"order_id": order.order_id, "sale_id": res["sale_id"], "invoice_number": res["invoice_number"]})
        except Exception as e:
            db.rollback()
            ord_fresh = db.query(HalteWebsiteOrder).filter(HalteWebsiteOrder.order_id == order.order_id).first()
            if ord_fresh:
                ord_fresh.error_message = str(e)
                db.commit()
            failed.append({"order_id": order.order_id, "error": str(e)})

    return {
        "success": True,
        "warehouse_id": wh.id,
        "warehouse_code": wh.code,
        "processed_count": len(orders_to_process),
        "successful_ids": successful,
        "created_bills": created_bills,
        "failed": failed,
    }


@router.post("/{order_id}/skip")
def skip_order_deduction(
    order_id: int,
    db: Session = Depends(get_db)
):
    """Mark an order as SKIPPED so it does not deduct inventory (e.g. cancelled/unpaid/manual)."""
    order = db.query(HalteWebsiteOrder).filter(HalteWebsiteOrder.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail=f"Halte website order #{order_id} not found.")

    order.inventory_status = "SKIPPED"
    order.error_message = "Skipped by user"
    db.commit()

    return {
        "success": True,
        "order_id": order_id,
        "inventory_status": "SKIPPED",
        "message": f"Order #{order_id} marked as SKIPPED."
    }
