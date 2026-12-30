"""Central feature catalog and permission helpers for Admin Panel role/feature locking."""
from typing import Dict, List, Set

ADMIN_ROLES = {"ADMIN", "SUPER_ADMIN"}

FEATURE_CATALOG: List[Dict[str, str]] = [
    # Sales & POS
    {"key": "pos", "label": "Offline Sales / POS Billing", "category": "Sales & POS", "description": "Create new POS bills and checkouts"},
    {"key": "ai_quick_bill", "label": "AI Quick Bill", "category": "Sales & POS", "description": "Use AI raw-text bill parser & 1-click bill creator"},
    {"key": "pos_history", "label": "Sales History & Invoices", "category": "Sales & POS", "description": "View & print sales invoice list"},
    {"key": "sales_edit", "label": "Edit / Cancel Sales Bills", "category": "Sales & POS", "description": "Modify or cancel existing completed invoices"},
    {"key": "service_bills", "label": "Service Series Bills & Halte Portal", "category": "Sales & POS", "description": "Create/view SERVICE- / SERV- series bills"},
    {"key": "halte_orders", "label": "Halte Website Orders Sync", "category": "Sales & POS", "description": "Sync, deduct, and bill Halte.in website orders"},
    {"key": "sales_returns", "label": "Sales Returns", "category": "Sales & POS", "description": "Create and manage customer sales returns"},
    {"key": "sales_challans", "label": "Sales & Delivery Challans", "category": "Sales & POS", "description": "Create and manage CH / SCH / delivery challans"},
    # Purchases & Vendors
    {"key": "purchases_create", "label": "Create / Edit Purchases", "category": "Purchases & Vendors", "description": "Enter or modify vendor purchase bills"},
    {"key": "purchases_list", "label": "Vendor Payables & Purchase List", "category": "Purchases & Vendors", "description": "View purchase bills and vendor balances"},
    {"key": "vendors", "label": "Vendor CRM", "category": "Purchases & Vendors", "description": "Add and manage vendors"},
    # Inventory & Products
    {"key": "products", "label": "Product Catalog", "category": "Inventory & Products", "description": "View, create, and edit products/SKUs"},
    {"key": "inventory", "label": "Inventory & Stock Adjustments", "category": "Inventory & Products", "description": "View inventory balances and manual adjustments"},
    {"key": "inventory_bot", "label": "Inventory Bot & Stock Upload", "category": "Inventory & Products", "description": "Bulk upload stock sheets & smart OCR uploads"},
    {"key": "inventory_history", "label": "Inventory History & Defective Stock", "category": "Inventory & Products", "description": "Audit stock movement logs and defective inventory"},
    {"key": "replenishment", "label": "Replenishment & Transfers", "category": "Inventory & Products", "description": "Inter-company transfers and replenishment queues"},
    # Warehouse & Logistics
    {"key": "warehouse", "label": "Warehouse Management & Hubs", "category": "Warehouse & Logistics", "description": "Manage warehouses, hubs, and warehouse inventory"},
    {"key": "fc_dispatches", "label": "FC Dispatches, Returns & Claims", "category": "Warehouse & Logistics", "description": "Amazon FBA dispatches, FC returns, and damage claims"},
    # Amazon & Channels
    {"key": "amazon", "label": "Amazon Orders, Returns & MTR Bot", "category": "Amazon & Channels", "description": "Amazon orders, returns, live inventory, and MTR uploads"},
    # Reports & Accounting
    {"key": "reports", "label": "Reports & Download Centre", "category": "Reports & Accounting", "description": "GST/sales/closing stock reports and bulk exports"},
    {"key": "accounting", "label": "Accounting & Tally Exports", "category": "Reports & Accounting", "description": "Tally master sync, mappings, and export center"},
    # Administration
    {"key": "settings", "label": "Company Settings", "category": "Administration", "description": "Edit company legal details, GSTIN, logo, and bank info"},
    {"key": "admin_approvals", "label": "Approvals Dashboard", "category": "Administration", "description": "Review/approve operator requests"},
]

VALID_FEATURE_KEYS: Set[str] = {f["key"] for f in FEATURE_CATALOG}
FEATURE_LABELS: Dict[str, str] = {f["key"]: f["label"] for f in FEATURE_CATALOG}

CASHIER_DEFAULT_LOCKED_FEATURES: List[str] = [
    "sales_edit",
    "purchases_create",
    "purchases_list",
    "vendors",
    "replenishment",
    "warehouse",
    "fc_dispatches",
    "amazon",
    "reports",
    "accounting",
    "settings",
    "admin_approvals",
]


def is_admin_role(role: str) -> bool:
    return (role or "").strip().upper() in ADMIN_ROLES


def normalize_locked_features(keys: List[str]) -> List[str]:
    if not isinstance(keys, list):
        return []
    seen = set()
    cleaned = []
    for k in keys:
        ks = str(k or "").strip()
        if ks in VALID_FEATURE_KEYS and ks not in seen:
            seen.add(ks)
            cleaned.append(ks)
    return cleaned


def get_effective_locked_features(user) -> List[str]:
    if not user or is_admin_role(getattr(user, "role", "")):
        return []
    raw = getattr(user, "locked_features", None)
    return normalize_locked_features(raw if isinstance(raw, list) else [])
