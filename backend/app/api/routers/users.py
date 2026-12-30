from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field
from typing import Optional, List
import bcrypt
import uuid
import logging
from datetime import datetime

from app.models.db import get_db
from app.models.schema import User, Company, CompanyUser
from app.api.dependencies import get_current_company_id, require_admin
from app.api.routers.auth import verify_admin_action_password
from app.core.features import (
    CASHIER_DEFAULT_LOCKED_FEATURES,
    FEATURE_CATALOG,
    get_effective_locked_features,
    is_admin_role,
    normalize_locked_features,
)
from app.services.audit_log_service import AuditLogService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/users", tags=["Users"])

ALLOWED_ROLES = ["Admin", "Cashier", "Manager", "Operator", "Viewer", "TECHNICIAN"]

class UserCreate(BaseModel):
    name: str
    phone: Optional[str] = None
    role: str = "TECHNICIAN"
    admin_password: Optional[str] = Field(default=None, exclude=True)

class UserResponse(BaseModel):
    id: int
    full_name: str
    username: str
    role: str

@router.post("/", response_model=UserResponse, dependencies=[Depends(require_admin)])
def create_user(user_data: UserCreate, company_id: int = Depends(get_current_company_id), current_user: User = Depends(require_admin), db: Session = Depends(get_db)):
    # Verify admin password
    verify_admin_action_password(user_data.admin_password, current_user)
    
    # Create a unique username for the technician
    # We use a suffix to prevent cross-company collisions
    clean_name = user_data.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Name is required")

    base_username = f"tech_{clean_name.replace(' ', '_').lower()}_{company_id}"
    
    # Check for duplicates within the company
    # Technicians have the same base username if they have the same name in the same company
    existing_user = db.query(User).join(CompanyUser).filter(
        User.username == base_username,
        CompanyUser.company_id == company_id
    ).first()

    if existing_user:
        raise HTTPException(status_code=400, detail="A technician with this name already exists in your company")

    # If phone is provided, we could append it or just ignore it since DB has no phone column
    # For now, we keep it simple as requested.
    
    # Create the user with a dummy password
    new_user = User(
        username=base_username,
        password_hash=f"$2b$12${uuid.uuid4().hex}",  # Dummy secure hash
        role=user_data.role
    )
    
    db.add(new_user)
    db.flush() # To get new_user.id
    
    # Assign to company
    company_user = CompanyUser(
        user_id=new_user.id,
        company_id=company_id,
        role=user_data.role
    )
    db.add(company_user)
    
    try:
        db.commit()
        logger.info({
            "action": "CREATE_USER",
            "user_id": current_user.id,
            "company_id": company_id,
            "target_user_id": new_user.id,
            "timestamp": datetime.utcnow().isoformat()
        })
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail="Failed to create user")
        
    return {
        "id": new_user.id,
        "full_name": clean_name,
        "username": base_username,
        "role": user_data.role
    }

@router.get("/", response_model=List[UserResponse])
def get_users(company_id: int = Depends(get_current_company_id), db: Session = Depends(get_db)):
    # Fetch all users for the current company
    users = db.query(User).join(CompanyUser).filter(
        CompanyUser.company_id == company_id
    ).all()
    
    result = []
    for u in users:
        # Extract full name from the tech format if it is a tech
        if u.username.startswith("tech_") and f"_{company_id}" in u.username:
            name_part = u.username.replace("tech_", "").replace(f"_{company_id}", "").replace("_", " ").title()
        else:
            name_part = u.username.title()
            
        result.append({
            "id": u.id,
            "full_name": name_part,
            "username": u.username,
            "role": u.role
        })
        
    return result


# ==============================================================================
# Admin Panel Endpoints: User Creation, Role/Company Access & Feature Locking
# ==============================================================================

class AdminCreateUserRequest(BaseModel):
    full_name: str
    username: str
    password: str
    role: str = "Cashier"
    company_ids: List[int] = [2, 3]
    locked_features: Optional[List[str]] = None
    admin_password: str = Field(..., exclude=True)


class AdminUpdateLocksRequest(BaseModel):
    locked_features: List[str] = []
    admin_password: str = Field(..., exclude=True)


class AdminUpdateUserRequest(BaseModel):
    full_name: Optional[str] = None
    role: Optional[str] = None
    is_active: Optional[bool] = None
    company_ids: Optional[List[int]] = None
    new_password: Optional[str] = Field(default=None, exclude=True)
    admin_password: str = Field(..., exclude=True)


def _hash_bcrypt_password(plain_password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(plain_password.encode("utf-8")[:72], salt).decode("utf-8")


def _serialize_admin_user(u: User, db: Session) -> dict:
    cu_rows = (
        db.query(CompanyUser, Company)
        .join(Company, Company.id == CompanyUser.company_id)
        .filter(CompanyUser.user_id == u.id)
        .order_by(Company.id.asc())
        .all()
    )
    companies = [{"id": c.id, "code": c.code, "name": c.name, "role": cu.role} for cu, c in cu_rows]
    display_name = (u.full_name or "").strip()
    if not display_name:
        display_name = u.username.replace("tech_", "").replace("_", " ").title()
    return {
        "id": u.id,
        "username": u.username,
        "full_name": display_name,
        "role": u.role,
        "is_active": getattr(u, "is_active", True),
        "locked_features": get_effective_locked_features(u),
        "companies": companies,
        "company_ids": [c["id"] for c in companies],
        "created_at": u.created_at.isoformat() if u.created_at else None,
    }


@router.get("/admin/panel")
def get_admin_panel_data(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Return all users, companies, roles, and lockable features for the Admin Panel."""
    all_users = db.query(User).order_by(User.id.asc()).all()
    companies = (
        db.query(Company)
        .filter(func.lower(Company.status) == "active")
        .order_by(Company.id.asc())
        .all()
    )
    return {
        "users": [_serialize_admin_user(u, db) for u in all_users],
        "companies": [{"id": c.id, "code": c.code, "name": c.name} for c in companies],
        "roles": ["Cashier", "Manager", "Operator", "Viewer", "Admin"],
        "feature_catalog": FEATURE_CATALOG,
        "cashier_default_locks": CASHIER_DEFAULT_LOCKED_FEATURES,
        "current_admin": {"id": current_user.id, "username": current_user.username},
    }


@router.post("/admin/create")
def admin_create_user(
    req: AdminCreateUserRequest,
    company_id: int = Depends(get_current_company_id),
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Create a login-capable user (e.g. Cashier) with company access & initial feature locks, verified by admin password."""
    verify_admin_action_password(req.admin_password, current_user)

    clean_name = (req.full_name or "").strip()
    clean_username = (req.username or "").strip().lower().replace(" ", "_")
    raw_password = (req.password or "").strip()
    role_val = (req.role or "Cashier").strip()

    if not clean_name:
        raise HTTPException(status_code=400, detail="Full name is required.")
    if not clean_username or len(clean_username) < 3:
        raise HTTPException(status_code=400, detail="Username must be at least 3 characters.")
    if len(raw_password) < 4:
        raise HTTPException(status_code=400, detail="Password must be at least 4 characters.")
    if role_val.upper() not in {r.upper() for r in ALLOWED_ROLES}:
        raise HTTPException(status_code=400, detail=f"Invalid role '{role_val}'.")

    existing = db.query(User).filter(func.lower(User.username) == clean_username).first()
    if existing:
        raise HTTPException(status_code=409, detail=f"Username '{clean_username}' already exists.")

    target_cids = [int(c) for c in (req.company_ids or []) if c]
    if not target_cids:
        target_cids = [company_id]

    valid_companies = db.query(Company).filter(Company.id.in_(target_cids)).all()
    if not valid_companies:
        raise HTTPException(status_code=400, detail="Select at least one valid company.")

    if is_admin_role(role_val):
        locks = []
    elif req.locked_features is not None:
        locks = normalize_locked_features(req.locked_features)
    elif role_val.upper() == "CASHIER":
        locks = list(CASHIER_DEFAULT_LOCKED_FEATURES)
    else:
        locks = []

    new_user = User(
        username=clean_username,
        full_name=clean_name,
        password_hash=_hash_bcrypt_password(raw_password),
        role=role_val,
        is_active=True,
        locked_features=locks,
    )
    db.add(new_user)
    db.flush()

    for comp in valid_companies:
        db.add(CompanyUser(user_id=new_user.id, company_id=comp.id, role=role_val))

    AuditLogService.log(
        db,
        company_id=company_id,
        entity_type="User",
        entity_id=new_user.id,
        event_type="ADMIN_USER_CREATED",
        message=f"Admin {current_user.username} created user '{clean_username}' ({role_val})",
        metadata={
            "created_by": current_user.username,
            "username": clean_username,
            "role": role_val,
            "company_ids": [c.id for c in valid_companies],
            "locked_features": locks,
        },
    )
    db.commit()
    db.refresh(new_user)
    return {"message": f"User '{clean_username}' created successfully.", "user": _serialize_admin_user(new_user, db)}


@router.put("/admin/{target_user_id}/locks")
def admin_update_feature_locks(
    target_user_id: int,
    req: AdminUpdateLocksRequest,
    company_id: int = Depends(get_current_company_id),
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Lock or unlock features for a specific non-admin user, protected by existing admin verification."""
    verify_admin_action_password(req.admin_password, current_user)

    target = db.query(User).filter(User.id == target_user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    if is_admin_role(target.role):
        raise HTTPException(status_code=400, detail="Admin accounts cannot have features locked. Change role first if needed.")

    cleaned_locks = normalize_locked_features(req.locked_features)
    target.locked_features = cleaned_locks

    AuditLogService.log(
        db,
        company_id=company_id,
        entity_type="User",
        entity_id=target.id,
        event_type="ADMIN_FEATURE_LOCKS_UPDATED",
        message=f"Admin {current_user.username} updated feature locks for '{target.username}' ({len(cleaned_locks)} locked)",
        metadata={"updated_by": current_user.username, "locked_features": cleaned_locks},
    )
    db.commit()
    db.refresh(target)
    return {"message": f"Updated feature permissions for '{target.username}'.", "user": _serialize_admin_user(target, db)}


@router.put("/admin/{target_user_id}")
def admin_update_user(
    target_user_id: int,
    req: AdminUpdateUserRequest,
    company_id: int = Depends(get_current_company_id),
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Update a user's name, role, active state, company access, or reset password (with admin verification)."""
    verify_admin_action_password(req.admin_password, current_user)

    target = db.query(User).filter(User.id == target_user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    if req.full_name is not None:
        target.full_name = req.full_name.strip() or target.full_name

    if req.role is not None:
        new_role = req.role.strip()
        if new_role.upper() not in {r.upper() for r in ALLOWED_ROLES}:
            raise HTTPException(status_code=400, detail=f"Invalid role '{new_role}'.")
        if target.id == current_user.id and not is_admin_role(new_role):
            raise HTTPException(status_code=400, detail="You cannot demote your own currently active Admin account.")
        target.role = new_role
        if is_admin_role(new_role):
            target.locked_features = []

    if req.is_active is not None:
        if target.id == current_user.id and not req.is_active:
            raise HTTPException(status_code=400, detail="You cannot disable your own Admin account.")
        target.is_active = bool(req.is_active)

    if req.new_password is not None and req.new_password.strip():
        if len(req.new_password.strip()) < 4:
            raise HTTPException(status_code=400, detail="New password must be at least 4 characters.")
        target.password_hash = _hash_bcrypt_password(req.new_password.strip())

    if req.company_ids is not None:
        target_cids = [int(c) for c in req.company_ids if c]
        if not target_cids:
            raise HTTPException(status_code=400, detail="User must belong to at least one company.")
        db.query(CompanyUser).filter(CompanyUser.user_id == target.id).delete()
        for cid_val in target_cids:
            db.add(CompanyUser(user_id=target.id, company_id=cid_val, role=target.role))
    elif req.role is not None:
        db.query(CompanyUser).filter(CompanyUser.user_id == target.id).update({"role": target.role})

    AuditLogService.log(
        db,
        company_id=company_id,
        entity_type="User",
        entity_id=target.id,
        event_type="ADMIN_USER_UPDATED",
        message=f"Admin {current_user.username} updated user '{target.username}'",
        metadata={"updated_by": current_user.username, "role": target.role, "is_active": target.is_active},
    )
    db.commit()
    db.refresh(target)
    return {"message": f"Updated user '{target.username}'.", "user": _serialize_admin_user(target, db)}
