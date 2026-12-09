import os
import logging
import requests
from datetime import datetime
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import desc, func, or_

from app.models.db import get_db
from app.models.schema import HalteWebsiteOrder, Inventory, InventoryMovement, Product, Company, Warehouse, Sale, SaleItem, SalesReturn
from app.services.inventory_event_engine import InventoryEventEngine
from app.api.dependencies import get_current_user

logger = logging.getLogger("halte_orders")

router = APIRouter(prefix="/halte-orders", tags=["Halte Website Orders"])

HALTE_API_URL = os.getenv("HALTE_API_URL", "https://halte.in")
HALTE_API_KEY = os.getenv("HALTE_API_KEY", "sdbl573th5ige8ityi65iubtlnrshvopbw3jv")
JSPL_COMPANY_ID = 3
JSPL_VSHB_WAREHOUSE_ID = 14


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class SyncRequest(BaseModel):
    lookback_days: int = 30
    auto_deduct_paid: bool = False
    sync_all: bool = False

class OrderItemSchema(BaseModel):
    sku: str
    quantity: int
    price_at_purchase: float
    product_title: Optional[str] = None

class DeductResponse(BaseModel):
    success: bool
    order_id: int
    inventory_status: str
    message: str
    movements: List[Dict[str, Any]] = []

class BatchDeductRequest(BaseModel):
    order_ids: Optional[List[int]] = None  # None means all pending paid orders


# ---------------------------------------------------------------------------
# Helper: Deduct order items from JSPL VSHB
# ---------------------------------------------------------------------------
def execute_order_deduction(db: Session, order: HalteWebsiteOrder, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    if order.inventory_status == "DEDUCTED":
        logger.info(f"Order {order.order_id} is already deducted. Skipping.")
        return []

    items = order.items or []
    if not items:
        raise HTTPException(
            status_code=400, 
            detail=f"Order {order.order_id} has no line items to deduct."
        )

    movements_created = []
    
    for idx, itm in enumerate(items):
        sku = str(itm.get("sku", "")).strip().upper()
        qty = int(itm.get("quantity", 1))
        if not sku or qty <= 0:
            continue

        op_id = f"DEDUCT_HALTE_{order.order_id}_{sku}_{idx}"

        movement = InventoryEventEngine.process_event(
            db=db,
            company_id=JSPL_COMPANY_ID,
            product_sku=sku,
            warehouse_id=JSPL_VSHB_WAREHOUSE_ID,
            quantity=qty,
            event_type="DEDUCT",
            source="WEBSITE_HALTE",
            reference_id=f"HALTE-ORD-{order.order_id}",
            user_id=user_id,
            metadata_payload={
                "operation_id": op_id,
                "order_id": order.order_id,
                "customer_name": order.customer_name,
                "channel": "halte.in",
                "notes": f"Auto-deducted from Halte.in web order #{order.order_id}"
            },
            allow_negative_stock=True
        )

        movements_created.append({
            "movement_id": movement.id,
            "sku": sku,
            "quantity": qty,
            "balance_after": movement.balance_after
        })

    order.inventory_status = "DEDUCTED"
    order.deducted_at = datetime.utcnow()
    order.deducted_movement_ids = [m["movement_id"] for m in movements_created]
    order.error_message = None
    ensure_halte_website_sale(db, order, user_id=user_id)
    db.commit()

    return movements_created


def ensure_halte_website_sale(db: Session, order: HalteWebsiteOrder, user_id: Optional[int] = None) -> Optional[Sale]:
    """
    Create or retrieve the corresponding B2C Offline/Website Sale record (`HALTE-<order_id>`)
    so paid/shipped/delivered Halte.in website orders appear in Offline Bills (Sales History)
    and can be linked cleanly to SR-series Sales Returns.
    """
    state_lower = (order.order_state or "").strip().lower()
    if state_lower not in ("paid", "shipped", "delivered", "processing") and order.inventory_status != "DEDUCTED":
        return None

    bill_no = f"HALTE-{order.order_id}"
    existing = db.query(Sale).filter(
        Sale.company_id == JSPL_COMPANY_ID,
        or_(Sale.bill_number == bill_no, Sale.invoice_number == bill_no),
    ).first()
    if existing:
        return existing

    items = order.items or []
    if not items:
        return None

    ship_addr = order.shipping_address if isinstance(order.shipping_address, dict) else {}
    addr_parts = [
        ship_addr.get("address1") or ship_addr.get("address") or ship_addr.get("street") or "",
        order.ship_city or ship_addr.get("city") or "",
        order.ship_state or ship_addr.get("state") or "",
        order.ship_postal_code or ship_addr.get("postalCode") or ship_addr.get("pincode") or "",
    ]
    full_addr = ", ".join([str(p).strip() for p in addr_parts if p and str(p).strip()])

    sale_dt = order.order_time.replace(tzinfo=None) if getattr(order.order_time, "tzinfo", None) else (order.order_time or datetime.utcnow())
    sale = Sale(
        company_id=JSPL_COMPANY_ID,
        idempotency_key=f"HALTE_SALE_{order.order_id}",
        bill_number=bill_no,
        invoice_number=bill_no,
        invoice_type="B2C",
        transaction_origin="HALTE_WEBSITE",
        customer_name=order.customer_name or "Website Customer",
        customer_mobile=order.customer_phone,
        customer_email=order.customer_email,
        customer_gstin=None,
        customer_address=full_addr or None,
        customer_state=order.ship_state or "Chandigarh",
        place_of_supply=order.ship_state or "Chandigarh",
        buyer_order_no=str(order.order_id),
        sale_date=sale_dt,
        payment_method="Website",
        payment_reference=f"HALTE-{order.order_id}",
        payment_remarks="Halte.in Website Order",
        status="Completed",
        created_by=user_id,
    )
    db.add(sale)
    db.flush()

    seller_state = "chandigarh"
    cust_state = (order.ship_state or "").strip().lower()
    is_interstate = bool(cust_state and cust_state != seller_state)

    tot_taxable = 0.0
    tot_tax = 0.0
    tot_grand = 0.0

    for it in items:
        raw_sku = str(it.get("sku") or "").strip().upper()
        if not raw_sku:
            continue
        qty = max(1, int(it.get("quantity") or 1))
        prod = db.query(Product).filter(Product.company_id == JSPL_COMPANY_ID, func.upper(Product.sku) == raw_sku).first()
        if not prod:
            prod = db.query(Product).filter(func.upper(Product.sku) == raw_sku).first()
        if not prod:
            prod = Product(
                company_id=JSPL_COMPANY_ID,
                sku=raw_sku,
                name=it.get("product_title") or raw_sku,
                category="HALTE_WEB",
                default_gst_rate=18.0,
                item_rate=float(it.get("price_at_purchase") or 0.0),
                unit="PCS",
                status="Active",
            )
            db.add(prod)
            db.flush()

        gst_rate = float(prod.default_gst_rate if prod.default_gst_rate is not None else 18.0)
        incl_price = float(it.get("price_at_purchase") or prod.item_rate or 0.0)
        unit_excl = round(incl_price / (1.0 + gst_rate / 100.0), 2) if gst_rate > 0 else incl_price
        line_taxable = round(unit_excl * qty, 2)
        line_total = round(incl_price * qty, 2)
        line_tax = round(max(0.0, line_total - line_taxable), 2)
        cgst = 0.0 if is_interstate else round(line_tax / 2.0, 2)
        sgst = 0.0 if is_interstate else round(line_tax - cgst, 2)
        igst = line_tax if is_interstate else 0.0

        db.add(SaleItem(
            sale_id=sale.id,
            product_id=prod.id,
            sku=prod.sku,
            product_name=it.get("product_title") or prod.name or prod.sku,
            hsn_sac=prod.hsn or "84248200",
            unit=prod.unit or "PCS",
            quantity=qty,
            selling_price=unit_excl,
            gst_rate=gst_rate,
            taxable_amount=line_taxable,
            cgst=cgst,
            sgst=sgst,
            igst=igst,
            line_total=line_total,
        ))
        tot_taxable += line_taxable
        tot_tax += line_tax
        tot_grand += line_total

    sale.total_taxable_amount = round(tot_taxable, 2)
    sale.total_tax = round(tot_tax, 2)
    sale.grand_total = round(float(order.total_amount or tot_grand), 2)
    db.flush()
    return sale


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/stats")
def get_halte_order_stats(db: Session = Depends(get_db)):
    """Summary metrics of Halte.in website orders."""
    total_orders = db.query(func.count(HalteWebsiteOrder.order_id)).scalar() or 0
    total_revenue = db.query(func.sum(HalteWebsiteOrder.total_amount)).scalar() or 0.0
    
    pending_deduction = db.query(func.count(HalteWebsiteOrder.order_id)).filter(
        HalteWebsiteOrder.inventory_status == "PENDING",
        func.lower(HalteWebsiteOrder.order_state).in_(["paid", "shipped", "delivered", "processing"])
    ).scalar() or 0

    deducted_count = db.query(func.count(HalteWebsiteOrder.order_id)).filter(
        HalteWebsiteOrder.inventory_status == "DEDUCTED"
    ).scalar() or 0

    unpaid_count = db.query(func.count(HalteWebsiteOrder.order_id)).filter(
        func.lower(HalteWebsiteOrder.order_state) == "unpaid"
    ).scalar() or 0

    return {
        "total_orders": total_orders,
        "total_revenue": round(float(total_revenue), 2),
        "pending_deduction": pending_deduction,
        "deducted_count": deducted_count,
        "unpaid_count": unpaid_count,
        "warehouse_code": "VSHB",
        "company_name": "JSPL"
    }


@router.get("")
def list_halte_orders(
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    inventory_status: Optional[str] = Query(None),
    order_state: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """List website orders fetched from Halte.in."""
    query = db.query(HalteWebsiteOrder)

    if inventory_status and isinstance(inventory_status, str):
        query = query.filter(HalteWebsiteOrder.inventory_status == inventory_status.upper())
    
    if order_state and isinstance(order_state, str):
        query = query.filter(func.lower(HalteWebsiteOrder.order_state) == order_state.lower())

    if search and isinstance(search, str):
        search_pattern = f"%{search.strip()}%"
        # Support search by order ID, customer name, phone, city, state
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

    bill_nos = [f"HALTE-{o.order_id}" for o in orders]
    sale_by_bill = {}
    return_by_sale = {}
    if bill_nos:
        linked_sales = db.query(Sale.id, Sale.bill_number).filter(
            Sale.company_id == JSPL_COMPANY_ID,
            Sale.bill_number.in_(bill_nos)
        ).all()
        sale_by_bill = {b: sid for sid, b in linked_sales}
        sids = list(sale_by_bill.values())
        if sids:
            linked_rets = db.query(SalesReturn.sale_id, SalesReturn.return_number).filter(
                SalesReturn.sale_id.in_(sids),
                SalesReturn.status != "Cancelled"
            ).all()
            for sid, rno in linked_rets:
                return_by_sale[sid] = rno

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
                "customer_phone": o.customer_phone,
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
                "error_message": o.error_message,
                "sale_id": sale_by_bill.get(f"HALTE-{o.order_id}"),
                "invoice_number": f"HALTE-{o.order_id}" if sale_by_bill.get(f"HALTE-{o.order_id}") else None,
                "return_number": return_by_sale.get(sale_by_bill.get(f"HALTE-{o.order_id}")),
            }
            for o in orders
        ]
    }


@router.post("/sync")
def sync_orders_from_halte(
    req: SyncRequest = SyncRequest(),
    db: Session = Depends(get_db),
    current_user: Optional[Any] = Depends(get_current_user)
):
    """Fetch latest website orders from Halte.in and optionally auto-deduct paid ones from JSPL."""
    url = f"{HALTE_API_URL}/api/haltedb/orders"
    headers = {"x-api-key": HALTE_API_KEY}
    params = {
        "format": "grouped"
    }
    if req.sync_all:
        params["sync_all"] = "true"
    else:
        params["lookback_days"] = req.lookback_days

    try:
        res = requests.get(url, headers=headers, params=params, timeout=25)
        res.raise_for_status()
        data = res.json()
    except Exception as e:
        logger.error(f"Failed to fetch orders from Halte.in: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Unable to connect to Halte.in API ({str(e)})"
        )

    # Handle both wrapped {orders: [...]} and raw array response
    raw_orders = data.get("orders", data) if isinstance(data, dict) else data
    if not isinstance(raw_orders, list):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unexpected response format from Halte.in API"
        )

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
            ord_data.get("customer_phone"),
            ord_data.get("customer_email"),
            ord_data.get("ship_city"),
            ord_data.get("ship_state"),
            ord_data.get("ship_postal_code"),
            Json(ord_data.get("shipping_address") or {}),
            Json(ord_data.get("billing_address") or {}),
            Json(ord_data.get("items") or []),
            "PENDING",
            datetime.utcnow()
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

    # Ensure fulfilled Halte.in website orders are visible in Offline Bills / Sales History
    synced_sales_count = 0
    fulfilled_orders = db.query(HalteWebsiteOrder).filter(
        func.lower(HalteWebsiteOrder.order_state).in_(["paid", "shipped", "delivered", "processing"])
    ).all()
    uid = getattr(current_user, "id", None)
    for ord_obj in fulfilled_orders:
        try:
            if ensure_halte_website_sale(db, ord_obj, user_id=uid):
                synced_sales_count += 1
        except Exception as e:
            logger.error(f"Halte sale link error on order #{ord_obj.order_id}: {e}")
    db.commit()

    # Optional auto-deduction for paid orders
    auto_deducted_count = 0
    if req.auto_deduct_paid:
        pending_orders = db.query(HalteWebsiteOrder).filter(
            HalteWebsiteOrder.inventory_status == "PENDING",
            func.lower(HalteWebsiteOrder.order_state).in_(["paid", "shipped", "delivered"])
        ).all()
        for ord_obj in pending_orders:
            try:
                execute_order_deduction(db, ord_obj, user_id=uid)
                auto_deducted_count += 1
            except Exception as e:
                logger.error(f"Auto-deduction error on order #{ord_obj.order_id}: {e}")

    return {
        "success": True,
        "message": f"Halte orders sync completed. Synced {len(rows)} orders into database.",
        "total_fetched": len(raw_orders),
        "auto_deducted": auto_deducted_count,
        "synced_sales": synced_sales_count,
    }


@router.post("/sync-to-sales")
def sync_halte_orders_to_sales(
    db: Session = Depends(get_db),
    current_user: Optional[Any] = Depends(get_current_user)
):
    """Ensure all paid/shipped/delivered Halte.in website orders are registered in Offline Bills / Sales History."""
    uid = getattr(current_user, "id", None)
    orders = db.query(HalteWebsiteOrder).filter(
        func.lower(HalteWebsiteOrder.order_state).in_(["paid", "shipped", "delivered", "processing"])
    ).order_by(HalteWebsiteOrder.order_time.asc()).all()
    created_or_linked = 0
    for ord_obj in orders:
        if ensure_halte_website_sale(db, ord_obj, user_id=uid):
            created_or_linked += 1
    db.commit()
    return {"success": True, "synced_sales": created_or_linked}


@router.post("/{order_id}/deduct", response_model=DeductResponse)
def deduct_order_inventory(
    order_id: int,
    db: Session = Depends(get_db),
    current_user: Optional[Any] = Depends(get_current_user)
):
    """Manually deduct an order's items from JSPL VSHB warehouse."""
    order = db.query(HalteWebsiteOrder).filter(HalteWebsiteOrder.order_id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail=f"Halte website order #{order_id} not found in system.")

    if order.inventory_status == "DEDUCTED":
        return DeductResponse(
            success=True,
            order_id=order_id,
            inventory_status="DEDUCTED",
            message=f"Order #{order_id} was already deducted from JSPL inventory."
        )

    try:
        user_id = getattr(current_user, "id", None)
        movements = execute_order_deduction(db, order, user_id=user_id)
        return DeductResponse(
            success=True,
            order_id=order_id,
            inventory_status="DEDUCTED",
            message=f"Order #{order_id} successfully deducted from JSPL VSHB warehouse.",
            movements=movements
        )
    except Exception as e:
        order.error_message = str(e)
        db.commit()
        raise HTTPException(
            status_code=500,
            detail=f"Failed to deduct order #{order_id}: {str(e)}"
        )


@router.post("/batch-deduct")
def batch_deduct_orders(
    req: BatchDeductRequest,
    db: Session = Depends(get_db),
    current_user: Optional[Any] = Depends(get_current_user)
):
    """Deduct multiple pending orders from JSPL VSHB inventory."""
    query = db.query(HalteWebsiteOrder).filter(HalteWebsiteOrder.inventory_status == "PENDING")

    if req.order_ids:
        query = query.filter(HalteWebsiteOrder.order_id.in_(req.order_ids))
    else:
        # Default: all pending PAID or Shipped orders
        query = query.filter(func.lower(HalteWebsiteOrder.order_state).in_(["paid", "shipped", "delivered"]))

    orders_to_process = query.all()
    successful = []
    failed = []

    user_id = getattr(current_user, "id", None)

    for order in orders_to_process:
        try:
            execute_order_deduction(db, order, user_id=user_id)
            successful.append(order.order_id)
        except Exception as e:
            order.error_message = str(e)
            failed.append({"order_id": order.order_id, "error": str(e)})

    db.commit()

    return {
        "success": True,
        "processed_count": len(orders_to_process),
        "successful_ids": successful,
        "failed": failed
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
