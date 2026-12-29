import os
import logging
import requests
from datetime import datetime
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import desc, func, or_, case

from app.models.db import get_db
from app.models.schema import HalteWebsiteOrder, Inventory, InventoryMovement, Product, Company, Warehouse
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
    db.commit()

    return movements_created


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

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
        func.count(case((HalteWebsiteOrder.inventory_status == "DEDUCTED", 1))).label("deducted_count"),
        func.count(case((func.lower(HalteWebsiteOrder.order_state) == "unpaid", 1))).label("unpaid_count"),
    ).first()

    return {
        "total_orders": int(row.total_orders or 0) if row else 0,
        "total_revenue": round(float(row.total_revenue or 0.0), 2) if row else 0.0,
        "pending_deduction": int(row.pending_deduction or 0) if row else 0,
        "deducted_count": int(row.deducted_count or 0) if row else 0,
        "unpaid_count": int(row.unpaid_count or 0) if row else 0,
        "warehouse_code": "VSHB",
        "company_name": "JSPL",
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
            }
            for o in orders
        ]
    }


def sync_halte_website_orders(
    db: Session,
    lookback_days: int = 30,
    sync_all: bool = False,
    auto_deduct_paid: bool = False,
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Fetch latest website orders from Halte.in and upsert into halte_website_orders."""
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
            ord_data.get("customer_phone"),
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

    auto_deducted_count = 0
    if auto_deduct_paid:
        pending_orders = db.query(HalteWebsiteOrder).filter(
            HalteWebsiteOrder.inventory_status == "PENDING",
            func.lower(HalteWebsiteOrder.order_state).in_(["paid", "shipped", "delivered"]),
        ).all()
        for ord_obj in pending_orders:
            try:
                execute_order_deduction(db, ord_obj, user_id=user_id)
                auto_deducted_count += 1
            except Exception as e:
                logger.error(f"Auto-deduction error on order #{ord_obj.order_id}: {e}")

    return {
        "success": True,
        "message": f"Halte orders sync completed. Synced {len(rows)} orders into database.",
        "total_fetched": len(raw_orders),
        "rows_upserted": len(rows),
        "auto_deducted": auto_deducted_count,
    }


@router.post("/sync")
def sync_orders_from_halte(
    req: SyncRequest = SyncRequest(),
    db: Session = Depends(get_db),
    current_user: Optional[Any] = Depends(get_current_user)
):
    """Fetch latest website orders from Halte.in and optionally auto-deduct paid ones from JSPL."""
    try:
        return sync_halte_website_orders(
            db=db,
            lookback_days=req.lookback_days,
            sync_all=req.sync_all,
            auto_deduct_paid=req.auto_deduct_paid,
            user_id=getattr(current_user, "id", None),
        )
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
