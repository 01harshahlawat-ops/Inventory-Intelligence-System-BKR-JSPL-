from sqlalchemy.orm import Session
from sqlalchemy import func
from datetime import datetime, timedelta
from app.models.schema import Inventory, InventoryMovement, Warehouse
from app.models.db import SessionLocal
import logging

logger = logging.getLogger(__name__)

def generate_45_day_return_recommendations(company_id: int = None):
    """
    Scans FC inventory to find products that have been sitting for > 45 days
    without any movement (sales or transfers), and flags them for return recommendations.
    Does NOT automatically move stock.
    """
    db: Session = SessionLocal()
    try:
        query = db.query(Warehouse).filter(Warehouse.hub_id.isnot(None))
        if company_id:
            query = query.filter(Warehouse.company_id == company_id)
        fc_warehouses = query.all()
        fc_warehouse_ids = [w.id for w in fc_warehouses]

        if not fc_warehouse_ids:
            return []

        now_utc = datetime.utcnow()
        stale_threshold = now_utc - timedelta(days=45)

        inventories = db.query(Inventory).filter(
            Inventory.warehouse_id.in_(fc_warehouse_ids),
            Inventory.available_qty > 0
        ).all()

        if not inventories:
            return []

        # Single aggregated query instead of N+1 per inventory row
        last_mov_rows = (
            db.query(
                InventoryMovement.warehouse_id,
                InventoryMovement.product_id,
                func.max(InventoryMovement.timestamp).label("last_ts"),
            )
            .filter(InventoryMovement.warehouse_id.in_(fc_warehouse_ids))
            .group_by(InventoryMovement.warehouse_id, InventoryMovement.product_id)
            .all()
        )
        last_mov_map = {(r.warehouse_id, r.product_id): r.last_ts for r in last_mov_rows}

        recommendations = []
        for inv in inventories:
            last_ts = last_mov_map.get((inv.warehouse_id, inv.product_id))
            if last_ts and last_ts < stale_threshold:
                recommendations.append({
                    "warehouse_id": inv.warehouse_id,
                    "product_id": inv.product_id,
                    "quantity": inv.available_qty,
                    "last_movement_date": last_ts.isoformat(),
                    "days_stale": (now_utc - last_ts).days
                })

        logger.info(f"Found {len(recommendations)} 45-day return recommendations.")
        return recommendations

    except Exception as e:
        logger.error(f"Error generating 45-day return recommendations: {e}")
        return []
    finally:
        db.close()
