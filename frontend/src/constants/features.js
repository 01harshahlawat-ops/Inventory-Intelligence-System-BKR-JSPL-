import { ROUTES } from './routes';

export const FEATURE_LABELS = {
  pos: 'POS Billing & Create Invoice',
  ai_quick_bill: 'AI Quick Bill Parser',
  pos_history: 'Sales History & Print Invoice',
  sales_edit: 'Edit / Cancel Sales Bills',
  service_bills: 'Service Bills & Repair Requests',
  halte_orders: 'Halte Orders & Sync',
  sales_returns: 'Sales Returns',
  sales_challans: 'Sales & Delivery Challans',
  purchases_create: 'Create & Edit Purchases',
  purchases_list: 'Purchase History',
  vendors: 'Vendor / Supplier Directory',
  products: 'Products Catalog',
  inventory: 'Inventory Management & Stock Adjust',
  inventory_bot: 'Smart Inventory Upload / OCR',
  inventory_history: 'Inventory History & Defective Stock',
  replenishment: 'Inter-Company Replenishment',
  warehouse: 'Warehouse Hub & Transfers',
  fc_dispatches: 'FC Dispatches & Returns',
  amazon: 'Amazon Orders, Returns & Reports',
  reports: 'Reports & Download Centre',
  accounting: 'Accounting & Tally Export',
  settings: 'System Settings',
  admin_approvals: 'Admin Approvals',
  admin_only: 'Admin Panel',
};

export const isUserAdmin = (user) => {
  const role = (user?.role || '').trim().toUpperCase();
  return role === 'ADMIN' || role === 'SUPER_ADMIN';
};

export const hasFeatureAccess = (user, featureKey) => {
  if (!featureKey) return true;
  if (isUserAdmin(user)) return true;
  if (featureKey === 'admin_only') return false;
  const locked = Array.isArray(user?.locked_features) ? user.locked_features : [];
  return !locked.includes(featureKey);
};

export const PATH_FEATURE_MAP = {
  [ROUTES.POS]: 'pos',
  [ROUTES.POS_HISTORY]: 'pos_history',
  [ROUTES.POS_INVOICE]: 'pos_history',
  [ROUTES.SERVICE_BILLS]: 'service_bills',
  [ROUTES.SERVICE_BILL_CREATE]: 'service_bills',
  [ROUTES.SERVICE_DASHBOARD]: 'service_bills',
  [ROUTES.HALTE_ORDERS]: 'halte_orders',
  [ROUTES.SALES_RETURNS]: 'sales_returns',
  [ROUTES.SALES_CHALLANS]: 'sales_challans',
  [ROUTES.DELIVERY_CHALLANS]: 'sales_challans',
  [ROUTES.DELIVERY_CHALLAN_CREATE]: 'sales_challans',
  '/purchases/create': 'purchases_create',
  '/purchases/list': 'purchases_list',
  '/vendors': 'vendors',
  [ROUTES.PRODUCTS]: 'products',
  [ROUTES.INVENTORY]: 'inventory',
  [ROUTES.INVENTORY_BOT]: 'inventory_bot',
  [ROUTES.DEFECTIVE_INVENTORY]: 'inventory_history',
  [ROUTES.INVENTORY_HISTORY]: 'inventory_history',
  [ROUTES.INTER_COMPANY_HISTORY]: 'replenishment',
  [ROUTES.REPLENISHMENT_JSPL]: 'replenishment',
  [ROUTES.REPLENISHMENT_BKR]: 'replenishment',
  [ROUTES.WAREHOUSE_DASHBOARD]: 'warehouse',
  [ROUTES.WAREHOUSE_STATE_HUBS]: 'warehouse',
  [ROUTES.WAREHOUSE_MASTER_LIST]: 'warehouse',
  [ROUTES.WAREHOUSE_INVENTORY]: 'warehouse',
  [ROUTES.LOGISTICS_DISPATCH_DASHBOARD]: 'fc_dispatches',
  [ROUTES.LOGISTICS_BATCH_DISPATCH]: 'fc_dispatches',
  [ROUTES.LOGISTICS_RETURNS]: 'fc_dispatches',
  [ROUTES.LOGISTICS_DAMAGE_CLAIMS]: 'fc_dispatches',
  [ROUTES.LOGISTICS_RETURN_RECOMMENDATIONS]: 'fc_dispatches',
  [ROUTES.AMAZON_ORDERS]: 'amazon',
  [ROUTES.AMAZON_RETURNS]: 'amazon',
  '/amazon/live-inventory': 'amazon',
  [ROUTES.HALTE_RECONCILIATION]: 'amazon',
  [ROUTES.REPORTS]: 'reports',
  [ROUTES.DOWNLOAD_CENTRE]: 'reports',
  [ROUTES.ACCOUNTING_EXPORT_CENTER]: 'accounting',
  [ROUTES.ACCOUNTING_MASTER_SYNC]: 'accounting',
  [ROUTES.ACCOUNTING_HISTORY]: 'accounting',
  [ROUTES.ACCOUNTING_MAPPING]: 'accounting',
  [ROUTES.ACCOUNTING_CONFIG]: 'accounting',
  [ROUTES.SETTINGS]: 'settings',
  [ROUTES.ADMIN_APPROVALS]: 'admin_approvals',
  '/admin/panel': 'admin_only',
};

export const getFeatureKeyForPath = (pathname) => {
  if (!pathname) return null;
  const clean = pathname.split('?')[0];
  if (PATH_FEATURE_MAP[clean]) return PATH_FEATURE_MAP[clean];
  if (/^\/sales\/\d+\/edit$/.test(clean)) return 'sales_edit';
  if (/^\/sales\/\d+\/invoice$/.test(clean)) return 'pos_history';
  if (/^\/purchases\/\d+\/edit$/.test(clean)) return 'purchases_create';
  if (/^\/warehouse\//.test(clean)) return 'warehouse';
  if (/^\/delivery-challans\//.test(clean)) return 'sales_challans';
  if (/^\/sales-returns\//.test(clean)) return 'sales_returns';
  if (/^\/replenishment\//.test(clean)) return 'replenishment';
  if (/^\/accounting\//.test(clean)) return 'accounting';
  if (/^\/amazon\//.test(clean)) return 'amazon';
  if (/^\/logistics\//.test(clean)) return 'fc_dispatches';
  return null;
};
