from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from sqlalchemy import func, case
from datetime import datetime, timedelta

from app.models.db import get_db
from app.models.schema import AmazonReturn, DefectiveInventory, User
from app.api.dependencies import get_current_company_id

router = APIRouter(prefix="/reports/returns", tags=["Returns Reports"])

@router.get("/metrics")
def get_return_metrics(
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db)
):
    today = datetime.utcnow().date()
    today_start = datetime.combine(today, datetime.min.time())
    today_end = datetime.combine(today, datetime.max.time())
    two_days_ago = datetime.utcnow() - timedelta(days=2)

    row = db.query(
        func.count(case(((AmazonReturn.created_at >= today_start) & (AmazonReturn.created_at <= today_end), 1))).label("returns_today"),
        func.count(case(((AmazonReturn.return_status == "Received") & (AmazonReturn.inspection_status.is_(None)), 1))).label("awaiting_inspection"),
        func.count(case((AmazonReturn.inspection_status == "RESTOCKED", 1))).label("restocked"),
        func.count(case((AmazonReturn.inspection_status == "DEFECTIVE", 1))).label("defective"),
        func.count(case((
            (AmazonReturn.return_status == "Received")
            & (AmazonReturn.inspection_status.is_(None))
            & (AmazonReturn.received_at < two_days_ago),
            1,
        ))).label("pending_count"),
    ).filter(AmazonReturn.company_id == company_id).first()

    return {
        "returns_today": int(row.returns_today or 0) if row else 0,
        "awaiting_inspection": int(row.awaiting_inspection or 0) if row else 0,
        "restocked": int(row.restocked or 0) if row else 0,
        "defective": int(row.defective or 0) if row else 0,
        "inspection_pending_old": int(row.pending_count or 0) if row else 0,
    }

@router.get("/amazon-returns")
def amazon_returns_report(
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db)
):
    returns = db.query(AmazonReturn, User.username.label('inspector_name')).outerjoin(
        User, AmazonReturn.inspected_by == User.id
    ).filter(AmazonReturn.company_id == company_id).all()
    
    return {
        "data": [
            {
                "return_id": r.AmazonReturn.amazon_return_id,
                "sku": r.AmazonReturn.sku,
                "product": r.AmazonReturn.product_name,
                "reason": r.AmazonReturn.return_reason,
                "inspection_status": r.AmazonReturn.inspection_status or "Pending",
                "inspector": r.inspector_name,
                "date": r.AmazonReturn.requested_at
            } for r in returns
        ]
    }

@router.get("/defective-inventory")
def defective_inventory_report(
    company_id: int = Depends(get_current_company_id),
    db: Session = Depends(get_db)
):
    defectives = db.query(DefectiveInventory).filter(
        DefectiveInventory.company_id == company_id
    ).all()
    
    return {
        "data": [
            {
                "sku": d.sku_snapshot,
                "product": d.product_name_snapshot,
                "defect_status": d.status,
                "quantity": d.quantity,
                "inspection_date": d.inspection_date
            } for d in defectives
        ]
    }
