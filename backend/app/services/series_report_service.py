import os
import io
import csv
import re
import logging
from datetime import datetime, date, timedelta

logger = logging.getLogger(__name__)
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, List, Dict, Any, Tuple, Union
from sqlalchemy.orm import Session, selectinload, joinedload
from sqlalchemy import or_, and_, func, case

from app.models.schema import (
    Sale, SaleItem, Product, Warehouse, Company, Inventory,
    AmazonLiveAllocation, AmazonNetworkType, AllocationStatus, ReportHistory,
    Purchase, PurchaseItem, Vendor,
    SalesReturn, SalesReturnItem, AmazonReturn,
    FCReturn, FCReturnItem, InventoryMovement, StateHub,
    DeliveryChallan, DeliveryChallanItem
)
from app.utils.date_utils import parse_date_param

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUTPUT_DIR = os.path.join(BASE_DIR, "outputs")
REPORTS_DIR = os.path.join(OUTPUT_DIR, "reports")
os.makedirs(REPORTS_DIR, exist_ok=True)


def _round_whole(val: Any) -> int:
    """Round any numeric value to the nearest whole integer (half-up), removing decimal points."""
    return int(Decimal(str(float(val))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _write_csv_rows(writer, data_rows, amount_cols, net_amount_cols: Optional[set] = None) -> None:
    """Format CSV cells: round only net amount columns to whole integers and keep other amounts/rates to 2 decimal places."""
    net_cols = net_amount_cols or set()
    for r in data_rows:
        formatted_r = list(r)
        for idx, val in enumerate(formatted_r):
            c_idx = idx + 1
            if val is not None and val != "":
                if c_idx in net_cols:
                    try:
                        formatted_r[idx] = str(_round_whole(val))
                    except (ValueError, TypeError):
                        pass
                elif c_idx in amount_cols:
                    try:
                        formatted_r[idx] = f"{round(float(val), 2):.2f}"
                    except (ValueError, TypeError):
                        pass
                elif isinstance(val, float):
                    formatted_r[idx] = str(int(val)) if val.is_integer() else f"{round(val, 2):.2f}"
        writer.writerow(formatted_r)


def _format_excel_cell(cell, is_net_amount: bool = False, is_amount: bool = False, is_qty: bool = False) -> None:
    """Format Excel numeric cell: whole integer ('0') for net amounts/whole quantities, '0.00' for other decimals."""
    if cell.value is None or cell.value == "":
        return
    try:
        if is_net_amount:
            cell.value = _round_whole(cell.value)
            cell.number_format = "0"
        elif is_amount:
            cell.value = round(float(cell.value), 2)
            cell.number_format = "0.00"
        elif is_qty:
            fval = float(cell.value)
            if fval.is_integer():
                cell.value = int(fval)
                cell.number_format = "0"
            else:
                cell.value = round(fval, 2)
                cell.number_format = "0.00"
    except (ValueError, TypeError):
        pass


def _append_extra_sheets(wb, extra_sheets, header_fill, header_font, thin_border, grand_fill) -> None:
    """Append additional formatted summary/breakdown sheets to an openpyxl Workbook."""
    if not extra_sheets:
        return
    from openpyxl.styles import Font, Alignment
    from openpyxl.utils import get_column_letter

    for ex_title, ex_headers, ex_rows, ex_num_cols in extra_sheets:
        ews = wb.create_sheet(title=str(ex_title)[:31])
        ews.append(ex_headers)
        for c in range(1, len(ex_headers) + 1):
            cell = ews.cell(row=1, column=c)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ex_widths = {c: len(str(ex_headers[c - 1])) for c in range(1, len(ex_headers) + 1)}
        for r_idx, er in enumerate(ex_rows, start=2):
            ews.append(er)
            is_tot = bool(er and str(er[0]).upper() in ("TOTAL", "GRAND TOTAL", "GRAND TOTALS"))
            for c_idx in range(1, len(ex_headers) + 1):
                cell = ews.cell(row=r_idx, column=c_idx)
                cell.border = thin_border
                cell.font = Font(name="Calibri", size=10, bold=is_tot, color="92400E" if is_tot else "334155")
                if is_tot:
                    cell.fill = grand_fill
                if c_idx in ex_num_cols:
                    cell.alignment = Alignment(horizontal="right")
                    is_q = "qty" in str(ex_headers[c_idx - 1]).lower()
                    _format_excel_cell(cell, is_amount=not is_q, is_qty=is_q)
                vlen = len(str(cell.value or ""))
                if vlen > ex_widths.get(c_idx, 0):
                    ex_widths[c_idx] = vlen
        for c_idx, max_len in ex_widths.items():
            ews.column_dimensions[get_column_letter(c_idx)].width = min(max(max_len + 3, 10), 48)

REPORT_COLUMNS = [
    "SNO.",
    "BILL NO.",
    "BILL DATE",
    "ITEM CODE",
    "ITEM NAME",
    "hsn code",
    "GROUP11.GRP1",
    "GST NO.",
    "GST STATE NAME",
    "PARTY NAME",
    "PACK / SIZE",
    "SALE QUANTITY",
    "RATE/UNIT",
    "GROSS AMOUNT",
    "TOTAL SGST AMOUNT",
    "TOTAL CGST AMOUNT",
    "TOTAL IGST AMOUNT",
    "TD(%)",
    "CD(%)",
    "FREIGHT",
    "TAX-3(%)",
    "NET AMOUNT",
    "CD VALUE",
    "CASH",
    "TAX REGION",
    "SCHEME(RS.)",
    "REMARKS-3",
    "REMARKS-1",
    "REMARKS-2",
    "RCU MOBILE NO.",
    "RCU EMAIL ID",
    "ADJUST/UNIT",
    "RCU DISCOUNT CARD NO.",
    "ORDER NO.",
    "GODOWN NAME",
    "PUR RATE",
    "RATE-1",
    "LOT PURCHASE RATE",
    "TRANSPORT MODE",
    "CITY NAME",
    "ADDRESS-1",
    "ADDRESS-2",
    "ADDRESS-3",
    "HSN CODE",
    "HSN DESCRIPTION"
]

PURCHASE_REPORT_COLUMNS = [
    "SNO.",
    "BILL NO.",
    "BILL DATE",
    "PARTY NAME",
    "COMPANY NAME",
    "ITEM CODE",
    "ITEM NAME",
    "PACK / SIZE",
    "LOT NUMBER",
    "TOTAL QUANTITY",
    "GROSS AMOUNT",
    "NET AMOUNT",
    "TAX REGION",
    "TAX-1(%)",
    "HSN CODE",
    "HSN DESCRIPTION"
]

ACCOUNTANT_SALES_RETURN_COLUMNS = [
    "SNO.",
    "BILL NO.",
    "BILL DATE",
    "ITEM NAME",
    "ITEM CODE",
    "ADJUST/ITEM",
    "PARTY NAME",
    "GST NO.",
    "GST STATE NAME",
    "GST STATE CODE",
    "PACK / SIZE",
    "TAX (RS)",
    "LOT NUMBER",
    "TOTAL QUANTITY",
    "RATE/UNIT",
    "GROSS AMOUNT",
    "CD(%)",
    "FREIGHT",
    "ADJUSTMENT",
    "ADJUST/UNIT",
    "TAX (%)",
    "NET AMOUNT",
    "CD VALUE",
    "AMOUNT W/O TAX",
    "CREDIT",
    "CASH",
    "SCHEME(RS.)",
    "REMARKS-1",
    "RCU MOBILE NO.",
    "REMARKS-2",
    "RCU DISCOUNT CARD NO.",
    "RCU EMAIL ID",
    "ORDER NO.",
    "HSN CODE",
    "HSN DESCRIPTION"
]

INVENTORY_REGISTER_COLUMNS = [
    "SNO.",
    "COMPANY NAME",
    "ITEM CODE",
    "ITEM NAME",
    "PACK/SIZE",
    "CLOSING STOCK",
    "OPENING STOCK-1",
    "PURCHASE-1",
    "PUR FREE QTY",
    "PUR.RETURN-1",
    "RECEIPTS-1",
    "SALE-1",
    "SALE FREE QTY",
    "SALE RETURN-1",
    "SR FREE QTY",
    "NET SALE-1",
    "NET SALE VALUE-1",
    "ISSUES-1",
    "GROUP9",
    "GST TAX",
    "CLOSING VALUE(PUR RATE)"
]

STATE_CODE_MAP = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "29": "Karnataka",
    "30": "Goa",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh"
}

def deduce_state_from_gstin(gstin: Optional[str], fallback: str = "Chandigarh") -> str:
    if gstin and len(gstin.strip()) >= 2:
        code = gstin.strip()[:2]
        if code in STATE_CODE_MAP:
            return STATE_CODE_MAP[code]
    return fallback

AMAZON_MTR_COLUMNS = [
    "Seller Gstin", "Invoice Number", "Invoice Date", "Transaction Type", "Order Id",
    "Shipment Id", "Shipment Date", "Order Date", "Shipment Item Id", "Quantity",
    "Item Description", "Asin", "Hsn/sac", "Sku", "Item Serial No.",
    "Product Tax Code", "Bill From City", "Bill From State", "Bill From Country", "Bill From Postal Code",
    "Ship From City", "Ship From State", "Ship From Country", "Ship From Postal Code",
    "Ship To City", "Ship To State", "Ship To Country", "Ship To Postal Code",
    "Invoice Amount", "Tax Exclusive Gross", "Total Tax Amount",
    "Cgst Rate", "Sgst Rate", "Utgst Rate", "Igst Rate", "Compensatory Cess Rate",
    "Principal Amount", "Principal Amount Basis",
    "Cgst Tax", "Sgst Tax", "Igst Tax", "Utgst Tax", "Compensatory Cess Tax",
    "Shipping Amount", "Shipping Amount Basis", "Shipping Cgst Tax", "Shipping Sgst Tax",
    "Shipping Utgst Tax", "Shipping Igst Tax", "Shipping Cess Tax Amount",
    "Gift Wrap Amount", "Gift Wrap Amount Basis", "Gift Wrap Cgst Tax", "Gift Wrap Sgst Tax",
    "Gift Wrap Utgst Tax", "Gift Wrap Igst Tax", "Gift Wrap Compensatory Cess Tax",
    "Item Promo Discount", "Item Promo Discount Basis", "Item Promo Discount Tax",
    "Shipping Promo Discount", "Shipping Promo Discount Basis", "Shipping Promo Discount Tax",
    "Gift Wrap Promo Discount", "Gift Wrap Promo Discount Basis", "Gift Wrap Promo Discount Tax",
    "Tcs Cgst Rate", "Tcs Cgst Amount", "Tcs Sgst Rate", "Tcs Sgst Amount",
    "Tcs Utgst Rate", "Tcs Utgst Amount", "Tcs Igst Rate", "Tcs Igst Amount",
    "Warehouse Id", "Fulfillment Channel", "Payment Method Code",
    "Credit Note No", "Credit Note Date", "Irn Number", "Irn Filing Status", "Irn Date", "Irn Error Code",
    "MEM SHIP", "TAX REGION", "ACCOUT CODE"
]

_ACCOUNT_CODE_CACHE: Optional[Dict[str, str]] = None

def get_account_code_map() -> Dict[str, str]:
    global _ACCOUNT_CODE_CACHE
    if _ACCOUNT_CODE_CACHE is not None:
        return _ACCOUNT_CODE_CACHE
    mapping: Dict[str, str] = {}
    lookup_file = os.path.join(BASE_DIR, "lookup_tables", "STATE CODE AND ACCOUNT CODE.xlsx")
    if os.path.exists(lookup_file):
        try:
            import openpyxl
            wb = openpyxl.load_workbook(lookup_file, read_only=True)
            ws = wb.active
            for row in ws.iter_rows(values_only=True):
                if not row or len(row) < 5:
                    continue
                acc_name = str(row[1] or "").strip().upper()
                if "AMAZON SELLER PORTAL CUSTOMER" in acc_name:
                    acc_code = str(row[2] or "").strip()
                    st_code = str(row[3] or "").strip().replace(".0", "")
                    st_name = str(row[4] or "").replace("\xa0", " ").strip().upper()
                    if st_code:
                        mapping[st_code] = acc_code
                        mapping[st_code.zfill(2)] = acc_code
                    if st_name:
                        mapping[st_name] = acc_code
                        clean_name = st_name.split("(")[0].strip()
                        mapping[clean_name] = acc_code
        except Exception:
            pass
    _ACCOUNT_CODE_CACHE = mapping
    return mapping

_CANONICAL_STATE_LEDGER: Dict[str, Tuple[str, str, str]] = {
    "01": ("Jammu and Kashmir", "01", "AMAZON SELLER PORTAL CUSTOMER (JK)"),
    "02": ("Himachal Pradesh", "02", "AMAZON SELLER PORTAL CUSTOMER (HP)"),
    "03": ("Punjab", "03", "AMAZON SELLER PORTAL CUSTOMER (PB)"),
    "04": ("Chandigarh", "04", "AMAZON SELLER PORTAL CUSTOMER (CHD)"),
    "05": ("Uttarakhand", "05", "AMAZON SELLER PORTAL CUSTOMER (UT)"),
    "06": ("Haryana", "06", "AMAZON SELLER PORTAL CUSTOMER (HRY)"),
    "07": ("Delhi", "07", "AMAZON SELLER PORTAL CUSTOMER (DL)"),
    "08": ("Rajasthan", "08", "AMAZON SELLER PORTAL CUSTOMER (RJ)"),
    "09": ("Uttar Pradesh", "09", "AMAZON SELLER PORTAL CUSTOMER (UP)"),
    "10": ("Bihar", "10", "AMAZON SELLER PORTAL CUSTOMER (BH)"),
    "11": ("Sikkim", "11", "AMAZON SELLER PORTAL CUSTOMER (SK)"),
    "12": ("Arunachal Pradesh", "12", "AMAZON SELLER PORTAL CUSTOMER (AR)"),
    "13": ("Nagaland", "13", "AMAZON SELLER PORTAL CUSTOMER (NL)"),
    "14": ("Manipur", "14", "AMAZON SELLER PORTAL CUSTOMER (MN)"),
    "15": ("Mizoram", "15", "AMAZON SELLER PORTAL CUSTOMER (MI)"),
    "16": ("Tripura", "16", "AMAZON SELLER PORTAL CUSTOMER (TR)"),
    "17": ("Meghalaya", "17", "AMAZON SELLER PORTAL CUSTOMER (ME)"),
    "18": ("Assam", "18", "AMAZON SELLER PORTAL CUSTOMER (AS)"),
    "19": ("West Bengal", "19", "AMAZON SELLER PORTAL CUSTOMER (WB)"),
    "20": ("Jharkhand", "20", "AMAZON SELLER PORTAL CUSTOMER (JH)"),
    "21": ("Odisha", "21", "AMAZON SELLER PORTAL CUSTOMER (OR)"),
    "22": ("Chhattisgarh", "22", "AMAZON SELLER PORTAL CUSTOMER (CG)"),
    "23": ("Madhya Pradesh", "23", "AMAZON SELLER PORTAL CUSTOMER (MP)"),
    "24": ("Gujarat", "24", "AMAZON SELLER PORTAL CUSTOMER (GJ)"),
    "25": ("Daman and Diu", "25", "AMAZON SELLER PORTAL CUSTOMER (DD)"),
    "26": ("Dadra and Nagar Haveli", "26", "AMAZON SELLER PORTAL CUSTOMER (DN)"),
    "27": ("Maharashtra", "27", "AMAZON SELLER PORTAL CUSTOMER (MH)"),
    "29": ("Karnataka", "29", "AMAZON SELLER PORTAL CUSTOMER (KA)"),
    "30": ("Goa", "30", "AMAZON SELLER PORTAL CUSTOMER (GA)"),
    "31": ("Lakshadweep", "31", "AMAZON SELLER PORTAL CUSTOMER (LD)"),
    "32": ("Kerala", "32", "AMAZON SELLER PORTAL CUSTOMER (KL)"),
    "33": ("Tamil Nadu", "33", "AMAZON SELLER PORTAL CUSTOMER (TN)"),
    "34": ("Puducherry", "34", "AMAZON SELLER PORTAL CUSTOMER (PY)"),
    "35": ("Andaman and Nicobar Islands", "35", "AMAZON SELLER PORTAL CUSTOMER (AN)"),
    "36": ("Telangana", "36", "AMAZON SELLER PORTAL CUSTOMER (TS)"),
    "37": ("Andhra Pradesh", "37", "AMAZON SELLER PORTAL CUSTOMER (AD)"),
    "38": ("Ladakh", "38", "AMAZON SELLER PORTAL CUSTOMER (LA)"),
}

_STATE_ALIAS_TO_CODE: Dict[str, str] = {
    "JK": "01", "JAMMU AND KASHMIR": "01", "JAMMU & KASHMIR": "01", "JAMMU KASHMIR": "01",
    "HP": "02", "HIMACHAL PRADESH": "02",
    "PB": "03", "PUNJAB": "03",
    "CH": "04", "CHD": "04", "CHANDIGARH": "04",
    "UT": "05", "UK": "05", "UTTARAKHAND": "05", "UTTARANCHAL": "05",
    "HR": "06", "HRY": "06", "HARYANA": "06",
    "DL": "07", "DELHI": "07", "NEW DELHI": "07", "NCT OF DELHI": "07",
    "RJ": "08", "RAJASTHAN": "08",
    "UP": "09", "UTTAR PRADESH": "09",
    "BR": "10", "BH": "10", "BIHAR": "10",
    "SK": "11", "SIKKIM": "11",
    "AR": "12", "ARUNACHAL PRADESH": "12",
    "NL": "13", "NAGALAND": "13",
    "MN": "14", "MANIPUR": "14",
    "MZ": "15", "MI": "15", "MIZORAM": "15",
    "TR": "16", "TRIPURA": "16",
    "ML": "17", "ME": "17", "MEGHALAYA": "17",
    "AS": "18", "ASSAM": "18",
    "WB": "19", "WEST BENGAL": "19", "WEST BENGAL ": "19",
    "JH": "20", "JHARKHAND": "20",
    "OR": "21", "OD": "21", "ODISHA": "21", "ORISSA": "21",
    "CG": "22", "CT": "22", "CHHATTISGARH": "22", "CHHATISGARH": "22",
    "MP": "23", "MADHYA PRADESH": "23",
    "GJ": "24", "GUJARAT": "24", "GUJARATH": "24",
    "DD": "25", "DAMAN AND DIU": "25", "DAMAN & DIU": "25",
    "DN": "26", "DADRA AND NAGAR HAVELI": "26", "DADRA & NAGAR HAVELI": "26",
    "DADRA AND NAGAR HAVELI AND DAMAN AND DIU": "26", "DNHDD": "26",
    "MH": "27", "MAHARASHTRA": "27", "MAHARASTRA": "27",
    "KA": "29", "KARNATAKA": "29",
    "GA": "30", "GOA": "30",
    "LD": "31", "LAKSHADWEEP": "31",
    "KL": "32", "KERALA": "32",
    "TN": "33", "TAMIL NADU": "33", "TAMILNADU": "33",
    "PY": "34", "PUDUCHERRY": "34", "PONDICHERRY": "34",
    "AN": "35", "ANDAMAN AND NICOBAR ISLANDS": "35", "ANDAMAN AND NICOBAR ISLAND": "35",
    "ANDAMAN & NICOBAR ISLANDS": "35", "ANDAMAN AND NICOBAR": "35",
    "TS": "36", "TG": "36", "TELANGANA": "36",
    "AD": "37", "AP": "37", "ANDHRA PRADESH": "37", "ANDHRA PRADESH (NEW)": "37",
    "LA": "38", "LADAKH": "38",
}


def resolve_state_info(
    raw_state: Optional[str],
    gstin: Optional[str] = None,
    fallback_state: str = "Chandigarh",
) -> Tuple[str, str, str]:
    """Return (official_state_name, gst_state_code, b2c_ledger_name) for any Indian state or GSTIN."""
    if gstin and len(gstin.strip()) >= 2:
        gst_code = gstin.strip()[:2]
        if gst_code in _CANONICAL_STATE_LEDGER:
            return _CANONICAL_STATE_LEDGER[gst_code]

    for candidate in (raw_state, fallback_state):
        if not candidate:
            continue
        norm = " ".join(str(candidate).replace("\xa0", " ").replace("&", " AND ").strip().upper().split())
        if norm in _CANONICAL_STATE_LEDGER:
            return _CANONICAL_STATE_LEDGER[norm]
        code = _STATE_ALIAS_TO_CODE.get(norm)
        if not code and "(" in norm:
            code = _STATE_ALIAS_TO_CODE.get(norm.split("(")[0].strip())
        if code and code in _CANONICAL_STATE_LEDGER:
            return _CANONICAL_STATE_LEDGER[code]

    fb_clean = (raw_state or fallback_state or "Chandigarh").strip().title()
    return fb_clean, "04", f"AMAZON SELLER PORTAL CUSTOMER ({fb_clean[:3].upper()})"


def resolve_product_and_base(
    alloc_sku: Optional[str],
    company_id: Optional[int],
    prod_map_by_company: Dict[Tuple[Optional[int], str], Any],
    prod_map_sku: Dict[str, Any],
) -> Tuple[Optional[Any], Optional[Any]]:
    """Resolve exact SKU product and optional base-SKU metadata without merging distinct variants."""
    norm_sku = (alloc_sku or "").strip().upper()
    if not norm_sku:
        return None, None
    exact_prod = prod_map_by_company.get((company_id, norm_sku)) or prod_map_sku.get(norm_sku)
    base_sku = re.split(r"[-\s]+", norm_sku)[0] if norm_sku else norm_sku
    base_prod = None
    if base_sku and base_sku != norm_sku:
        base_prod = prod_map_by_company.get((company_id, base_sku)) or prod_map_sku.get(base_sku)
    return exact_prod, base_prod


def derive_gst_rate(
    gross_amt: Optional[float],
    raw_tax: Optional[float],
    fallback_rate: float = 18.0,
) -> float:
    """Derive actual GST slab from transaction gross & tax amounts, preserving 0% tax-free items."""
    if raw_tax is not None:
        if abs(raw_tax) <= 0.005:
            return 0.0
        if gross_amt and abs(gross_amt) > 0:
            pct = (abs(raw_tax) / abs(gross_amt)) * 100.0
            for slab in (5.0, 12.0, 18.0, 28.0):
                if abs(pct - slab) <= 0.35:
                    return slab
            return round(pct, 2)
    return float(fallback_rate if fallback_rate is not None else 18.0)


def get_allocation_date_expr(db: Session, is_in_series: bool = False):
    """
    Return the effective date column expression for Amazon allocations.
    Amazon GST MTR reports assign orders by Shipment Date across all warehouses (including IN and VSHB),
    falling back to invoice_date and order_date only when shipment_date is unavailable.
    """
    return func.coalesce(
        AmazonLiveAllocation.shipment_date,
        AmazonLiveAllocation.invoice_date,
        AmazonLiveAllocation.order_date,
    )

class SeriesReportService:
    @staticmethod
    def get_detected_series(db: Session, company_id: Optional[int] = None) -> List[Dict[str, str]]:
        """Returns detected series / prefixes from existing sales and Amazon orders."""
        company = db.query(Company).filter(Company.id == company_id).first() if company_id else None
        company_code = (company.code or "").strip().upper() if company else ""

        query = db.query(Sale.bill_number, Sale.invoice_number)
        if company_id:
            query = query.filter(Sale.company_id == company_id)
        
        sales = query.all()
        series_set = set()
        for b, inv in sales:
            ref = (inv or b or "").strip()
            if "-" in ref:
                prefix = ref.split("-")[0].strip().upper()
                if prefix:
                    series_set.add(prefix)
            elif ref and not ref.isdigit():
                series_set.add(ref[:3].upper())

        if company_code == "JSPL" or company_id == 3:
            # JSPL: GST, JGST, IN, SERVICE, ALL. BKR series is strictly excluded.
            options = [
                {"id": "GST", "label": "GST Series (GST-)"},
                {"id": "JGST", "label": "JSPL GST Series (JGST-)"},
                {"id": "IN", "label": "IN Series (JSPL IN / MFN)"},
                {"id": "SERVICE", "label": "Service Series (SERVICE-)"},
                {"id": "ALL", "label": "All Series Combined (GST, JGST, SERVICE)"},
                {"id": "AMAZON", "label": "Amazon All Series (AFN & MFN Combined)"},
                {"id": "AFN", "label": "Amazon AFN Series (FBA Orders)"},
                {"id": "MFN", "label": "Amazon MFN Series (Merchant Orders)"}
            ]
            for p in sorted(series_set):
                if p not in ("GST", "BKR", "JGST", "JSPL", "AFN", "MFN", "AMAZON", "SERVICE", "SERV", "DELETED", "EDITED", "CANCELLED", "IN") and not p.startswith("BKR"):
                    options.append({"id": p, "label": f"{p} Series ({p}-*)"})
        elif company_code == "BKR" or company_id == 2:
            # BKR: GST, JGST (BKR Series), BKR Retail, ALL, Amazon.
            options = [
                {"id": "GST", "label": "GST Series (GST- / BKR-GST-)"},
                {"id": "JGST", "label": "BKR Series (JGST-)"},
                {"id": "BKR", "label": "BKR Retail Series (BKR-)"},
                {"id": "ALL", "label": "All Series Combined (GST & JGST Combined)"},
                {"id": "AMAZON", "label": "Amazon All Series (AFN & MFN Combined)"},
                {"id": "AFN", "label": "Amazon AFN Series (FBA Orders)"},
                {"id": "MFN", "label": "Amazon MFN Series (Merchant Orders)"}
            ]
            for p in sorted(series_set):
                if p not in ("GST", "BKR", "JGST", "JSPL", "AFN", "MFN", "AMAZON", "DELETED", "EDITED", "CANCELLED") and not p.startswith("JSPL"):
                    options.append({"id": p, "label": f"{p} Series ({p}-*)"})
        else:
            options = [
                {"id": "GST", "label": "GST Series (GST-)"},
                {"id": "AFN", "label": "Amazon AFN Series (FBA Orders)"},
                {"id": "MFN", "label": "Amazon MFN Series (Merchant Orders)"},
                {"id": "AMAZON", "label": "Amazon All Series (AFN & MFN Combined)"},
                {"id": "BKR", "label": "BKR Retail Series (BKR-)"},
                {"id": "JGST", "label": "JSPL GST Series (JGST-)"},
                {"id": "ALL", "label": "All Series Combined (Excl. Amazon)"}
            ]
            for p in sorted(series_set):
                if p not in ("GST", "BKR", "JGST", "AFN", "MFN", "AMAZON", "DELETED", "EDITED", "CANCELLED"):
                    options.append({"id": p, "label": f"{p} Series ({p}-*)"})

        # Add warehouse / FC series options for the company (VSHB, KWZ2, BLR4, etc.)
        wh_query = db.query(Warehouse).filter(Warehouse.status == "ACTIVE")
        if company_id:
            wh_query = wh_query.filter(Warehouse.company_id == company_id)
        warehouses = wh_query.order_by(Warehouse.id.asc()).all()

        existing_ids = {opt["id"] for opt in options}
        for w in warehouses:
            code = (w.code or "").strip().upper()
            if not code or code in ("DEFAULT", "TEST-WH-MFN", "AUTO_GODOWN"):
                continue
            if code not in existing_ids:
                if code == "VSHB":
                    lbl = "VSHB Series (JSPL Central / VSHB)" if (company_id == 3 or company_code == "JSPL") else f"VSHB Series ({w.name})"
                else:
                    lbl = f"{code} Series ({w.name})"
                options.append({"id": code, "label": lbl})
                existing_ids.add(code)

        # Also detect any active invoice series prefixes present in AmazonLiveAllocation
        alloc_prefixes = (
            db.query(func.distinct(func.substring(AmazonLiveAllocation.invoice_number, r'^([A-Z0-9]+)-')))
            .filter(AmazonLiveAllocation.company_id == company_id if company_id else True)
            .filter(AmazonLiveAllocation.invoice_number.isnot(None))
            .all()
        )
        for row in alloc_prefixes:
            p = (row[0] or "").strip().upper()
            if p and p not in existing_ids and p not in ("DEFAULT", "TEST", "AMZ"):
                options.append({"id": p, "label": f"{p} Series (Amazon FC {p})"})
                existing_ids.add(p)

        return options

    @staticmethod
    def _export_dataset(
        db: Session,
        company_id: Optional[int],
        data_rows: List[List[Any]],
        title_str: str,
        filename_base: str,
        sheet_title: str,
        report_type_label: str,
        file_format: str = "csv",
        extra_sheets: Optional[List[Tuple[str, List[str], List[List[Any]], set]]] = None
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Shared exporter converting data rows into CSV or styled Excel (.xlsx).
        """
        num_cols = len(REPORT_COLUMNS)
        net_amount_col_indices = {22}
        amount_col_indices = {13, 14, 15, 16, 17, 20, 21, 22, 23, 24, 26, 36, 37, 38}

        if file_format.lower() == "csv":
            output = io.StringIO()
            writer = csv.writer(output)
            
            # Row 1: empty row
            writer.writerow([""] * num_cols)
            # Row 2: Title repeated across columns
            writer.writerow([title_str] * num_cols)
            # Row 3: Column Headers
            writer.writerow(REPORT_COLUMNS)
            # Data & Subtotals & Grand Total Rows
            _write_csv_rows(writer, data_rows, amount_col_indices, net_amount_col_indices)

            content = output.getvalue()
            filename = f"{filename_base}.csv"
            media_type = "text/csv"

            # Save to Reports Dir and Log in ReportHistory
            filepath = os.path.join(REPORTS_DIR, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)

            if company_id:
                rep_hist = ReportHistory(
                    company_id=company_id,
                    report_type=report_type_label,
                    file_path=filepath,
                    download_link=f"/api/reports/download/{filename}"
                )
                db.add(rep_hist)
                db.commit()

            return content, filename, media_type, len(data_rows)

        else:
            # Excel (.xlsx) formatting via openpyxl
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
            from openpyxl.utils import get_column_letter

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = sheet_title[:31]

            # Row 1: empty row
            ws.append([""] * num_cols)

            # Row 2: Title banner merged across columns
            ws.append([title_str] * num_cols)
            title_cell = ws.cell(row=2, column=1)
            title_cell.font = Font(name="Calibri", size=11, bold=True, color="1E293B")
            title_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
            for c in range(1, num_cols + 1):
                ws.cell(row=2, column=c).fill = title_fill

            # Row 3: Header Row
            ws.append(REPORT_COLUMNS)
            header_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
            header_font = Font(name="Calibri", size=10, bold=True, color="0F172A")
            for c in range(1, num_cols + 1):
                cell = ws.cell(row=3, column=c)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

            thin_border = Border(
                left=Side(style='thin', color='E2E8F0'),
                right=Side(style='thin', color='E2E8F0'),
                top=Side(style='thin', color='E2E8F0'),
                bottom=Side(style='thin', color='E2E8F0')
            )
            subtotal_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
            grand_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")

            # Append Data Rows & track column widths simultaneously
            col_widths = {c: len(str(REPORT_COLUMNS[c-1])) for c in range(1, num_cols + 1)}
            current_row_idx = 4
            for r in data_rows:
                ws.append(r)
                is_subtotal = (len(r) > 1 and r[1] == "BILL NO. WISE TOTALS")
                is_grand = (len(r) > 1 and r[1] == "GRAND TOTALS")

                for c_idx in range(1, min(len(r) + 1, num_cols + 1)):
                    cell = ws.cell(row=current_row_idx, column=c_idx)
                    cell.border = thin_border
                    if is_grand:
                        cell.font = Font(name="Calibri", size=10, bold=True, color="92400E")
                        cell.fill = grand_fill
                    elif is_subtotal:
                        cell.font = Font(name="Calibri", size=10, bold=True, color="1E293B")
                        cell.fill = subtotal_fill
                    else:
                        cell.font = Font(name="Calibri", size=10, color="334155")

                    # Right-align numeric columns
                    if c_idx in (12, 13, 14, 15, 16, 17, 20, 21, 22, 23, 24, 26, 36, 37, 38):
                        cell.alignment = Alignment(horizontal="right")

                    # Round off ONLY NET AMOUNT (col 22); keep other amounts/rates to 2 decimal places
                    if c_idx in net_amount_col_indices:
                        _format_excel_cell(cell, is_net_amount=True)
                    elif c_idx in amount_col_indices:
                        _format_excel_cell(cell, is_amount=True)
                    elif c_idx == 12:
                        _format_excel_cell(cell, is_qty=True)

                    val_len = len(str(r[c_idx-1] or ''))
                    if val_len > col_widths.get(c_idx, 0):
                        col_widths[c_idx] = val_len

                current_row_idx += 1

            # Auto-fit column widths using tracked maximums
            for c_idx, max_len in col_widths.items():
                col_letter = get_column_letter(c_idx)
                ws.column_dimensions[col_letter].width = min(max(max_len + 3, 10), 45)

            _append_extra_sheets(wb, extra_sheets, header_fill, header_font, thin_border, grand_fill)

            stream = io.BytesIO()
            wb.save(stream)
            excel_bytes = stream.getvalue()

            filename = f"{filename_base}.xlsx"
            media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

            filepath = os.path.join(REPORTS_DIR, filename)
            with open(filepath, "wb") as f:
                f.write(excel_bytes)

            if company_id:
                rep_hist = ReportHistory(
                    company_id=company_id,
                    report_type=report_type_label,
                    file_path=filepath,
                    download_link=f"/api/reports/download/{filename}"
                )
                db.add(rep_hist)
                db.commit()

            return excel_bytes, filename, media_type, len(data_rows)

    @staticmethod
    def _get_mtr_reconciled_months(db: Session, company_id: Optional[int] = None) -> set:
        """
        Return {(year, month)} tuples where official Amazon B2C/combined MTR data has been ingested
        (requires >= 5 closed MTR-invoiced B2C SHIPPED rows so a standalone B2B upload
        never hides pending-MTR B2C live orders).
        """
        alloc_date_col = get_allocation_date_expr(db, False)
        q = db.query(alloc_date_col).filter(
            AmazonLiveAllocation.status == AllocationStatus.SHIPPED,
            AmazonLiveAllocation.closed.is_(True),
            AmazonLiveAllocation.invoice_number.isnot(None),
            ~AmazonLiveAllocation.invoice_number.ilike("AMZ-%"),
            AmazonLiveAllocation.net_amount > 0,
            or_(
                AmazonLiveAllocation.customer_gstin.is_(None),
                func.trim(AmazonLiveAllocation.customer_gstin) == "",
            ),
        )
        if company_id:
            q = q.filter(AmazonLiveAllocation.company_id == company_id)
        month_counts: Dict[Tuple[int, int], int] = {}
        for (dt_val,) in q.all():
            if dt_val:
                ym = (dt_val.year, dt_val.month)
                month_counts[ym] = month_counts.get(ym, 0) + 1
        return {ym for ym, cnt in month_counts.items() if cnt >= 5}

    @staticmethod
    def _get_mtr_covered_order_skus(
        db: Session, company_id: Optional[int], order_ids: List[str]
    ) -> set:
        """
        Return {(order_id, SKU)} pairs that already have an MTR-invoiced, replacement (_REPL),
        or cancellation (_CANCEL) allocation in DB so un-invoiced SP-API stubs are never double-billed.
        """
        clean_oids = list({o.strip() for o in order_ids if o and o.strip()})
        if not clean_oids:
            return set()
        q = db.query(AmazonLiveAllocation.order_id, AmazonLiveAllocation.sku).filter(
            AmazonLiveAllocation.order_id.in_(clean_oids),
            or_(
                and_(
                    AmazonLiveAllocation.invoice_number.isnot(None),
                    AmazonLiveAllocation.invoice_number != "",
                    ~AmazonLiveAllocation.invoice_number.ilike("AMZ-%"),
                ),
                AmazonLiveAllocation.amazon_line_item_id.ilike("%_REPL%"),
                AmazonLiveAllocation.amazon_line_item_id.ilike("%_CANCEL%"),
            ),
        )
        if company_id:
            q = q.filter(AmazonLiveAllocation.company_id == company_id)
        return {((oid or "").strip(), (sku or "").strip().upper()) for oid, sku in q.all()}

    @staticmethod
    def _parse_warehouse_filter(
        db: Session,
        company_id: Optional[int],
        warehouse_ids: Optional[Union[str, List[int]]] = None,
    ) -> Tuple[bool, List[int], set]:
        """Parse warehouse_ids into (is_subset_filter, selected_ids, selected_codes)."""
        parsed_ids: List[int] = []
        if isinstance(warehouse_ids, str):
            parsed_ids = [int(x.strip()) for x in warehouse_ids.split(",") if x.strip().isdigit()]
        elif isinstance(warehouse_ids, (list, tuple, set)):
            parsed_ids = [int(x) for x in warehouse_ids if str(x).strip().isdigit()]
        if not parsed_ids:
            return False, [], set()

        wh_q = db.query(Warehouse.id, Warehouse.code).filter(Warehouse.status == "ACTIVE")
        if company_id:
            wh_q = wh_q.filter(Warehouse.company_id == company_id)
        company_whs = wh_q.all()
        active_map = {wid: (code or "").strip().upper() for wid, code in company_whs}
        parsed_set = {wid for wid in parsed_ids if wid in active_map}
        if not parsed_set or len(parsed_set) >= len(active_map):
            return False, list(active_map.keys()), set(active_map.values())
        return True, sorted(parsed_set), {active_map[wid] for wid in parsed_set if active_map[wid]}

    @staticmethod
    def _alloc_wh_clause(wh_id_list: List[int], wh_codes_set: set):
        """Build SQLAlchemy OR filter matching AmazonLiveAllocation warehouse_id or invoice prefix."""
        clauses = []
        if wh_id_list:
            clauses.append(AmazonLiveAllocation.warehouse_id.in_(wh_id_list))
        for code in sorted(wh_codes_set):
            if code:
                clauses.append(AmazonLiveAllocation.invoice_number.ilike(f"{code}-%"))
        return or_(*clauses) if clauses else (AmazonLiveAllocation.warehouse_id == -1)

    @staticmethod
    def _matches_wh_alloc(wh_id: Optional[int], inv_no: Optional[str], wh_id_set: set, wh_codes_set: set) -> bool:
        """Check whether an allocation or invoice prefix belongs to the selected warehouses."""
        if wh_id in wh_id_set:
            return True
        if inv_no and "-" in inv_no:
            pref = inv_no.split("-", 1)[0].strip().upper()
            if pref in wh_codes_set:
                return True
        return False

    @staticmethod
    def generate_series_sales_report(
        db: Session,
        company_id: Optional[int] = None,
        series: str = "GST",
        date_from: Optional[Union[date, str]] = None,
        date_to: Optional[Union[date, str]] = None,
        file_format: str = "csv",
        warehouse_ids: Optional[Union[str, List[int]]] = None,
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Generates the Accountant Series-Wise Sales Report in the exact 47-column format.
        """
        date_from = parse_date_param(date_from)
        date_to = parse_date_param(date_to)
        if date_from is None:
            now_dt = datetime.utcnow()
            date_from = date(now_dt.year, now_dt.month, 1)
        series_clean = (series or "GST").strip().upper()
        
        # 1. Fetch Sales Matching Filter
        sales_query = db.query(Sale).filter(Sale.status != 'Cancelled')
        if company_id:
            sales_query = sales_query.filter(Sale.company_id == company_id)

        if date_from:
            sales_query = sales_query.filter(Sale.sale_date >= datetime.combine(date_from, datetime.min.time()))
        if date_to:
            sales_query = sales_query.filter(Sale.sale_date <= datetime.combine(date_to, datetime.max.time()))

        if series_clean == "GST":
            # Strictly GST- or BKR-GST- bills. Explicitly exclude JGST- (JSPL GST series).
            sales_query = sales_query.filter(
                and_(
                    or_(
                        Sale.bill_number.ilike("GST%"),
                        Sale.invoice_number.ilike("GST%"),
                        Sale.bill_number.ilike("BKR-GST%"),
                        Sale.invoice_number.ilike("BKR-GST%"),
                    ),
                    ~Sale.bill_number.ilike("JGST%"),
                    ~Sale.invoice_number.ilike("JGST%"),
                )
            )
        elif series_clean == "AMAZON":
            sales_query = sales_query.filter(
                or_(
                    Sale.transaction_origin == "AMAZON",
                    Sale.bill_number.ilike("AMZ%"),
                    Sale.invoice_number.ilike("AMZ%"),
                    Sale.bill_number.ilike("%AMZN%"),
                    Sale.invoice_number.ilike("%AMZN%"),
                    Sale.bill_number.ilike("AFN%"),
                    Sale.invoice_number.ilike("AFN%"),
                    Sale.bill_number.ilike("MFN%"),
                    Sale.invoice_number.ilike("MFN%")
                )
            )
        elif series_clean == "AFN":
            # Amazon AFN (FBA) Fulfillment Network
            sales_query = sales_query.filter(
                or_(
                    Sale.bill_number.ilike("AFN%"),
                    Sale.invoice_number.ilike("AFN%")
                )
            )
        elif series_clean == "MFN":
            # Amazon MFN (Merchant) Fulfillment Network
            sales_query = sales_query.filter(
                or_(
                    Sale.bill_number.ilike("MFN%"),
                    Sale.invoice_number.ilike("MFN%")
                )
            )
        elif series_clean == "BKR":
            # BKR is strictly company exclusive to BKR (company_id = 2)
            if company_id and company_id != 2:
                sales_query = sales_query.filter(Sale.id == -1)
            else:
                sales_query = sales_query.filter(
                    and_(
                        or_(Sale.bill_number.ilike("BKR%"), Sale.invoice_number.ilike("BKR%")),
                        ~Sale.bill_number.ilike("%GST%"),
                        ~Sale.invoice_number.ilike("%GST%")
                    )
                )
        elif series_clean == "JGST":
            # Strictly matches JGST% and explicitly excludes GST% (e.g. GST-129 to GST-137)
            sales_query = sales_query.filter(
                and_(
                    or_(
                        Sale.bill_number.ilike("JGST%"),
                        Sale.invoice_number.ilike("JGST%")
                    ),
                    ~Sale.bill_number.ilike("GST%"),
                    ~Sale.invoice_number.ilike("GST%")
                )
            )
        elif series_clean in ("SERVICE", "SERV"):
            sales_query = sales_query.filter(
                or_(
                    Sale.bill_number.ilike("SERVICE%"),
                    Sale.invoice_number.ilike("SERVICE%"),
                    Sale.bill_number.ilike("SERV%"),
                    Sale.invoice_number.ilike("SERV%")
                )
            )
        elif series_clean == "ALL":
            # All Series Combined must strictly exclude Amazon orders and respect company exclusivity
            sales_query = sales_query.filter(
                and_(
                    or_(Sale.transaction_origin == None, Sale.transaction_origin != "AMAZON"),
                    ~Sale.bill_number.ilike("AMZ%"),
                    ~Sale.invoice_number.ilike("AMZ%"),
                    ~Sale.bill_number.ilike("%AMZN%"),
                    ~Sale.invoice_number.ilike("%AMZN%"),
                    ~Sale.bill_number.ilike("AFN%"),
                    ~Sale.invoice_number.ilike("AFN%"),
                    ~Sale.bill_number.ilike("MFN%"),
                    ~Sale.invoice_number.ilike("MFN%")
                )
            )
            if company_id == 3:
                # JSPL: strictly exclude BKR retail series
                sales_query = sales_query.filter(
                    and_(
                        ~Sale.bill_number.ilike("BKR%"),
                        ~Sale.invoice_number.ilike("BKR%")
                    )
                )
            elif company_id == 2:
                # BKR: includes GST, JGST, and BKR series (Row 44: REPORT SHOWS SERIES OF GST & JGST IN ALL SERIES COMBINED IN BKR)
                sales_query = sales_query.filter(
                    and_(
                        ~Sale.bill_number.ilike("JSPL%"),
                        ~Sale.invoice_number.ilike("JSPL%")
                    )
                )
        else:
            pattern = f"{series_clean}%"
            sales_query = sales_query.filter(
                or_(
                    Sale.bill_number.ilike(pattern),
                    Sale.invoice_number.ilike(pattern)
                )
            )

        sales_query = sales_query.options(
            selectinload(Sale.items).selectinload(SaleItem.product)
        )
        sales = sales_query.order_by(Sale.sale_date.asc(), Sale.id.asc()).all()

        is_wh_subset, sel_wh_ids, sel_wh_codes = SeriesReportService._parse_warehouse_filter(
            db, company_id, warehouse_ids
        )
        if is_wh_subset:
            ref_rows = db.query(InventoryMovement.reference_id).filter(
                InventoryMovement.warehouse_id.in_(sel_wh_ids),
                InventoryMovement.reference_id.isnot(None),
            )
            if company_id:
                ref_rows = ref_rows.filter(InventoryMovement.company_id == company_id)
            allowed_refs = {str(r[0]).strip().upper() for r in ref_rows.distinct().all() if r[0]}
            sales = [
                s for s in sales
                if ((s.invoice_number or "").strip().upper() in allowed_refs)
                or ((s.bill_number or "").strip().upper() in allowed_refs)
                or ((s.invoice_number or "").split("-", 1)[0].strip().upper() in sel_wh_codes)
            ]

        # Check if series matches an active warehouse code (e.g. VSHB, IN, KWZ2, BLR4, BOM5, etc.)
        matched_warehouse_query = db.query(Warehouse).filter(
            func.upper(Warehouse.code) == series_clean,
            Warehouse.status == "ACTIVE"
        )
        if company_id:
            matched_wh = matched_warehouse_query.filter(Warehouse.company_id == company_id).first()
            if not matched_wh:
                matched_wh = db.query(Warehouse).filter(
                    func.upper(Warehouse.code) == series_clean,
                    Warehouse.status == "ACTIVE"
                ).first()
        else:
            matched_wh = matched_warehouse_query.first()

        is_in_series = series_clean in ("IN", "VSHB") or (bool(matched_wh) and (matched_wh.code or "").strip().upper() in ("IN", "VSHB"))
        has_selected_fc = is_wh_subset and any(c not in ("VSHB", "CHD-24/9", "CHD - 150", "CHD - 185", "BKR_CENTRAL") for c in sel_wh_codes)
        is_amazon_target = series_clean in ("AMAZON", "AFN", "MFN", "IN") or bool(matched_wh) or has_selected_fc
        amazon_allocations = []
        if is_amazon_target:
            alloc_date_col = get_allocation_date_expr(db, is_in_series)
            alloc_query = db.query(AmazonLiveAllocation).filter(
                AmazonLiveAllocation.status == AllocationStatus.SHIPPED,
                or_(
                    AmazonLiveAllocation.allocated_qty > 0,
                    AmazonLiveAllocation.reconciled_qty > 0
                ),
                or_(
                    AmazonLiveAllocation.invoice_number.is_(None),
                    and_(
                        ~AmazonLiveAllocation.invoice_number.ilike('%-C-%'),
                        ~AmazonLiveAllocation.invoice_number.ilike('CN-%'),
                    )
                ),
                or_(
                    AmazonLiveAllocation.amazon_line_item_id.is_(None),
                    and_(
                        ~AmazonLiveAllocation.amazon_line_item_id.ilike('%_REF%'),
                        ~AmazonLiveAllocation.amazon_line_item_id.ilike('%_CANCEL%'),
                        ~AmazonLiveAllocation.amazon_line_item_id.ilike('%_shipment_%'),
                    )
                ),
                or_(
                    AmazonLiveAllocation.net_amount.is_(None),
                    AmazonLiveAllocation.net_amount > 0
                ),
                or_(
                    ~AmazonLiveAllocation.order_id.ilike("S02-%"),
                    and_(
                        AmazonLiveAllocation.invoice_number.isnot(None),
                        AmazonLiveAllocation.invoice_number != "",
                    ),
                ),
            )
            if company_id:
                alloc_query = alloc_query.filter(AmazonLiveAllocation.company_id == company_id)
            if is_wh_subset:
                alloc_query = alloc_query.filter(SeriesReportService._alloc_wh_clause(sel_wh_ids, sel_wh_codes))
            if series_clean in ("AMAZON", "ALL"):
                pass  # All Amazon allocations (both AFN and MFN)
            elif series_clean == "AFN":
                alloc_query = alloc_query.filter(AmazonLiveAllocation.amazon_network_at_allocation == AmazonNetworkType.AFN)
            elif series_clean == "MFN":
                alloc_query = alloc_query.filter(AmazonLiveAllocation.amazon_network_at_allocation == AmazonNetworkType.MFN)
            elif series_clean == "IN" or (matched_wh and matched_wh.code.upper() == "IN"):
                alloc_query = alloc_query.filter(
                    or_(
                        AmazonLiveAllocation.warehouse_id == 38,
                        AmazonLiveAllocation.invoice_number.ilike("IN-%")
                    )
                )
            elif matched_wh:
                if matched_wh.code.upper() in ("BKR_CENTRAL",) or (matched_wh.warehouse_type and matched_wh.warehouse_type.value == "CENTRAL" and company_id == 2):
                    alloc_query = alloc_query.filter(
                        or_(
                            AmazonLiveAllocation.warehouse_id == matched_wh.id,
                            AmazonLiveAllocation.amazon_network_at_allocation == AmazonNetworkType.MFN
                        )
                    )
                else:
                    alloc_query = alloc_query.filter(AmazonLiveAllocation.warehouse_id == matched_wh.id)
            elif not is_wh_subset:
                # Strict isolation: if series code is given but warehouse not found by ID, filter by invoice_number prefix
                alloc_query = alloc_query.filter(
                    or_(
                        AmazonLiveAllocation.invoice_number.ilike(f"{series_clean}-%"),
                        AmazonLiveAllocation.warehouse_id == -1
                    )
                )
            if date_from:
                alloc_query = alloc_query.filter(alloc_date_col >= datetime.combine(date_from, datetime.min.time()))
            if date_to:
                alloc_query = alloc_query.filter(alloc_date_col <= datetime.combine(date_to, datetime.max.time()))
            sort_date_col = alloc_date_col
            amazon_allocations = alloc_query.order_by(
                sort_date_col.asc(),
                AmazonLiveAllocation.invoice_number.asc(),
                AmazonLiveAllocation.id.asc()
            ).all()

            # Deduplicate allocations by (order_id, sku, invoice_number) to ensure strictly 1 outward sales row per SKU per invoice,
            # preferring official MTR-invoiced rows and excluding un-invoiced stubs covered by MTR or belonging to MTR-reconciled months.
            mtr_reconciled_months = SeriesReportService._get_mtr_reconciled_months(db, company_id)
            mtr_covered_order_skus = SeriesReportService._get_mtr_covered_order_skus(
                db, company_id, [a.order_id for a in amazon_allocations if not (a.invoice_number or "").strip()]
            )
            invoiced_order_skus = {
                ((a.order_id or "").strip(), (a.sku or "").strip().upper())
                for a in amazon_allocations
                if (a.invoice_number or "").strip()
            } | mtr_covered_order_skus
            unique_allocs = []
            seen_alloc_keys = {}
            for a in amazon_allocations:
                oid_k = (a.order_id or "").strip()
                sku_k = (a.sku or "").strip().upper()
                inv_k = (a.invoice_number or "").strip().upper()
                if not inv_k:
                    if (oid_k, sku_k) in invoiced_order_skus:
                        continue
                    eff_dt = a.shipment_date or a.invoice_date or a.order_date
                    is_manual = (a.amazon_line_item_id or "").startswith("MANUAL_")
                    if not is_manual and eff_dt and (eff_dt.year, eff_dt.month) in mtr_reconciled_months:
                        continue
                key = (oid_k, sku_k, inv_k)
                if key not in seen_alloc_keys:
                    seen_alloc_keys[key] = a
                    unique_allocs.append(a)
                else:
                    prev = seen_alloc_keys[key]
                    if (a.net_amount or 0) > (prev.net_amount or 0):
                        idx = unique_allocs.index(prev)
                        unique_allocs[idx] = a
                        seen_alloc_keys[key] = a
            amazon_allocations = unique_allocs

        d_from_str = date_from.strftime("%d/%m/%Y") if date_from else "01/10/2026"
        d_to_str = date_to.strftime("%d/%m/%Y") if date_to else datetime.utcnow().strftime("%d/%m/%Y")
        if series_clean == "ALL":
            title_str = f"SALE REPORT FOR ACCOUNTANT-ALL (EXCL. AMAZON) From {d_from_str} to {d_to_str}"
        else:
            title_str = f"SALE REPORT FOR ACCOUNTANT-{series_clean} From {d_from_str} to {d_to_str}"

        data_rows: List[List[Any]] = []
        sno = 0
        grand_qty = 0
        grand_gross = 0.0
        grand_sgst = 0.0
        grand_cgst = 0.0
        grand_igst = 0.0
        grand_disc = 0.0
        grand_net = 0.0
        grand_cost = 0.0
        grand_credit = 0.0
        grand_cash = 0.0

        for sale in sales:
            items = sale.items or []
            if not items:
                continue

            bill_no = sale.invoice_number or sale.bill_number
            bill_date = sale.sale_date.strftime("%d/%m/%Y") if sale.sale_date else ""
            party_name = sale.customer_name or "CUSTOMER A/C"
            gst_no = "" if (sale.invoice_type or "B2C").strip().upper() == "B2C" else (sale.customer_gstin or "")
            gst_state = sale.customer_state or deduce_state_from_gstin(gst_no, "Chandigarh")

            addr_parts = [p.strip() for p in (sale.customer_address or "").replace("\r", "\n").split("\n") if p.strip()]
            if not addr_parts:
                addr_parts = [p.strip() for p in (sale.customer_address or "").split(",") if p.strip()]
            
            addr1 = addr_parts[0] if len(addr_parts) > 0 else ""
            addr2 = addr_parts[1] if len(addr_parts) > 1 else ""
            addr3 = addr_parts[2] if len(addr_parts) > 2 else (sale.customer_state or "")

            bill_qty = 0
            bill_gross = 0.0
            bill_disc = 0.0
            bill_sgst = 0.0
            bill_cgst = 0.0
            bill_igst = 0.0
            bill_net = 0.0
            bill_cost = 0.0
            bill_credit = 0.0
            bill_cash = 0.0

            for it in items:
                sno += 1
                prod = it.product
                item_code = it.sku
                item_name = it.product_name or (prod.name if prod else it.sku)
                hsn_code = it.hsn_sac or (prod.hsn if prod else "") or ""
                pack_size = it.unit or (prod.unit if prod else "") or ""
                qty = it.quantity or 1

                gst_rate = float(it.gst_rate if it.gst_rate is not None else ((prod.default_gst_rate or 0) if prod else 0))
                if gst_rate == 0:
                    group_tax = "GST TAXFREE"
                else:
                    group_tax = f"GST {gst_rate:.2f}%"

                rate_unit = round(float(it.selling_price or 0.0), 2)
                if rate_unit == 0.0 and it.taxable_amount and qty > 0:
                    rate_unit = round(float(it.taxable_amount) / qty, 2)
                gross_amt = round(float(it.selling_price or 0.0) * qty, 2) if float(it.selling_price or 0.0) > 0 else round(float(it.taxable_amount or 0.0), 2)

                disc_amt = round(float(it.discount or 0.0), 2)
                cd_pct_str = ""
                cd_val_str = ""
                if disc_amt > 0:
                    cd_val_str = round(disc_amt, 2)
                    if gross_amt > 0:
                        cd_pct = round((disc_amt / gross_amt) * 100.0, 2)
                        cd_pct_str = f"{cd_pct:.2f}"

                taxable_amt = round(max(0.0, gross_amt - disc_amt), 2) if it.taxable_amount is None else round(float(it.taxable_amount), 2)

                sgst = round(float(it.sgst or 0.0), 2)
                cgst = round(float(it.cgst or 0.0), 2)
                igst = round(float(it.igst or 0.0), 2)

                if igst > 0:
                    tax_region = "IGST"
                    tax_3 = f"{gst_rate:.2f}"
                elif sgst > 0 or cgst > 0:
                    tax_region = "CGST/SGST"
                    half_rate = gst_rate / 2.0
                    tax_3 = f"{half_rate:.2f}"
                else:
                    is_interstate = bool(sale.customer_state and sale.customer_state.lower() != "chandigarh" and sale.customer_state_code and str(sale.customer_state_code).strip() != "04")
                    if is_interstate and gst_rate > 0:
                        tax_region = "IGST"
                        igst = round(taxable_amt * (gst_rate / 100.0), 2)
                        tax_3 = f"{gst_rate:.2f}"
                    elif gst_rate > 0:
                        tax_region = "CGST/SGST"
                        half_rate = gst_rate / 2.0
                        cgst = round(taxable_amt * (half_rate / 100.0), 2)
                        sgst = round(taxable_amt * (half_rate / 100.0), 2)
                        tax_3 = f"{half_rate:.2f}"
                    else:
                        tax_region = "CGST/SGST"
                        tax_3 = "0.00"

                if it.line_total is not None and float(it.line_total) >= 0:
                    net_amt = round(float(it.line_total), 2)
                else:
                    net_amt = round(taxable_amt + sgst + cgst + igst, 2)

                pur_rate = float(prod.item_rate if prod and prod.item_rate else 0.0)
                pur_rate_str = f"{round(pur_rate, 2):g}" if pur_rate > 0 else ""
                rate_1_str = f"{pur_rate:.4f}" if pur_rate > 0 else ""
                cost_amt = round(pur_rate * qty, 2) if pur_rate > 0 else ""

                is_credit = (sale.invoice_type or "B2C").strip().upper() == "B2B" or \
                            (sale.payment_method or "").strip().lower() in ["credit", "unpaid", "bank transfer", "transfer", "inter-company transfer", "cheque", "neft", "rtgs"]
                
                credit_col = net_amt if is_credit else ""
                cash_col = net_amt if not is_credit else ""
                hsn_desc = (prod.category if prod and prod.category else "Other") or "Other"

                row = [
                    sno,                                       # 0: SNO.
                    bill_no,                                   # 1: BILL NO.
                    bill_date,                                 # 2: BILL DATE
                    item_code,                                 # 3: ITEM CODE
                    item_name,                                 # 4: ITEM NAME
                    hsn_code,                                  # 5: hsn code
                    group_tax,                                 # 6: GROUP11.GRP1
                    gst_no,                                    # 7: GST NO.
                    gst_state,                                 # 8: GST STATE NAME
                    party_name,                                # 9: PARTY NAME
                    pack_size,                                 # 10: PACK / SIZE
                    qty,                                       # 11: SALE QUANTITY
                    rate_unit,                                 # 12: RATE/UNIT
                    gross_amt,                                 # 13: GROSS AMOUNT
                    sgst if sgst > 0 else "",                  # 14: TOTAL SGST AMOUNT
                    cgst if cgst > 0 else "",                  # 15: TOTAL CGST AMOUNT
                    igst if igst > 0 else "",                  # 16: TOTAL IGST AMOUNT
                    "",                                        # 17: TD(%)
                    cd_pct_str,                                # 18: CD(%)
                    "",                                        # 19: FREIGHT
                    tax_3,                                     # 20: TAX-3(%)
                    net_amt,                                   # 21: NET AMOUNT
                    cd_val_str,                                # 22: CD VALUE
                    cash_col,                                  # 23: CASH
                    tax_region,                                # 24: TAX REGION
                    cd_val_str,                                # 25: SCHEME(RS.)
                    sale.payment_remarks or " ",               # 26: REMARKS-3
                    sale.payment_reference or " ",             # 27: REMARKS-1
                    " ",                                       # 28: REMARKS-2
                    sale.customer_mobile or "",                # 29: RCU MOBILE NO.
                    sale.customer_email or "",                 # 30: RCU EMAIL ID
                    "",                                        # 31: ADJUST/UNIT
                    "",                                        # 32: RCU DISCOUNT CARD NO.
                    sale.buyer_order_no or " ",                # 33: ORDER NO.
                    "",                                        # 34: GODOWN NAME
                    pur_rate_str,                              # 35: PUR RATE
                    rate_1_str,                                # 36: RATE-1
                    "",                                        # 37: LOT PURCHASE RATE
                    sale.dispatch_through or "",               # 38: TRANSPORT MODE
                    addr2 or " ",                              # 39: CITY NAME
                    addr1,                                     # 40: ADDRESS-1
                    addr2,                                     # 41: ADDRESS-2
                    addr3,                                     # 42: ADDRESS-3
                    hsn_code,                                  # 43: HSN CODE
                    hsn_desc                                   # 44: HSN DESCRIPTION
                ]
                data_rows.append(row)

                bill_qty += qty
                bill_gross += gross_amt
                bill_disc += disc_amt
                bill_sgst += sgst
                bill_cgst += cgst
                bill_igst += igst
                bill_net += net_amt
                if pur_rate > 0:
                    bill_cost += (pur_rate * qty)
                if is_credit:
                    bill_credit += net_amt
                else:
                    bill_cash += net_amt

            final_bill_net = round(bill_net, 2)
            if sale.grand_total is not None and abs(round(float(sale.grand_total), 2) - final_bill_net) <= 2.0:
                final_bill_net = round(float(sale.grand_total), 2)

            subtotal_row = [
                "",                                            # 0: SNO.
                "BILL NO. WISE TOTALS",                        # 1: BILL NO.
                "", "", "", "", "", "", "", "", "",            # 2-10: (empty)
                bill_qty,                                      # 11: SALE QUANTITY
                "",                                            # 12: RATE/UNIT
                round(bill_gross, 2),                          # 13: GROSS AMOUNT
                round(bill_sgst, 2) if bill_sgst > 0 else "",  # 14: TOTAL SGST AMOUNT
                round(bill_cgst, 2) if bill_cgst > 0 else "",  # 15: TOTAL CGST AMOUNT
                round(bill_igst, 2) if bill_igst > 0 else "",  # 16: TOTAL IGST AMOUNT
                "", "", "", "",                                # 17-20: (empty)
                final_bill_net,                                # 21: NET AMOUNT
                round(bill_disc, 2) if bill_disc > 0 else "",  # 22: CD VALUE
                round(final_bill_net, 2) if not is_credit else "",  # 23: CASH
                "",                                            # 24: TAX REGION
                round(bill_disc, 2) if bill_disc > 0 else "",  # 25: SCHEME(RS.)
                "", "", "", "", "", "", "", "", "",            # 26-34: (empty)
                "", "", "", "", "", "", "", "", "", ""         # 35-44: (empty)
            ]
            data_rows.append(subtotal_row)

            grand_qty += bill_qty
            grand_gross += bill_gross
            grand_disc += bill_disc
            grand_sgst += bill_sgst
            grand_cgst += bill_cgst
            grand_igst += bill_igst
            grand_net += final_bill_net
            grand_cost += bill_cost
            grand_credit += (final_bill_net if is_credit else 0.0)
            grand_cash += (final_bill_net if not is_credit else 0.0)

        # Process Amazon allocations
        if (series_clean in ("AMAZON", "AFN", "MFN", "IN") or matched_wh) and amazon_allocations:
            prod_query = db.query(Product)
            if company_id:
                prod_query = prod_query.filter(Product.company_id == company_id)
            all_prods = prod_query.all()
            prod_map_by_company = {(p.company_id, p.sku.upper()): p for p in all_prods}
            prod_map_sku = {p.sku.upper(): p for p in all_prods}
            wh_map = {w.id: w for w in db.query(Warehouse).all()}
            hub_map = {h.id: h for h in db.query(StateHub).all()}

            # Group allocations by bill number so multiple line items under the same invoice
            # are presented together followed by a single BILL NO. WISE TOTALS row.
            bill_groups_map: Dict[str, List[Tuple[str, Any]]] = {}
            for alloc in amazon_allocations:
                wh = wh_map.get(alloc.warehouse_id) if alloc.warehouse_id else None
                b_no = (alloc.invoice_number or "").strip() or f"AMZ-{alloc.order_id}"
                bill_groups_map.setdefault(b_no, []).append((b_no, alloc))
            alloc_groups = list(bill_groups_map.values())

            for group in alloc_groups:
                b_qty = 0
                b_gross = 0.0
                b_sgst = 0.0
                b_cgst = 0.0
                b_igst = 0.0
                b_net = 0.0
                b_cost = 0.0

                for bill_no, alloc in group:
                    sno += 1
                    alloc_sku = (alloc.sku or "").strip().upper()
                    prod, base_prod = resolve_product_and_base(
                        alloc.sku, alloc.company_id, prod_map_by_company, prod_map_sku
                    )
                    wh = wh_map.get(alloc.warehouse_id) if alloc.warehouse_id else None
                    hub = hub_map.get(wh.hub_id) if (wh and wh.hub_id) else None

                    # Resolve seller origin state accurately from StateHub or warehouse metadata
                    if hub and hub.state:
                        origin_state = hub.state.strip().title()
                    elif wh and ((wh.code or "").upper() in ("VSHB", "IN", "BKR_CENTRAL", "AUTO_GODOWN") or (wh.warehouse_type and "CENTRAL" in str(wh.warehouse_type).upper())):
                        origin_state = "Chandigarh"
                    elif alloc.amazon_network_at_allocation and getattr(alloc.amazon_network_at_allocation, "value", str(alloc.amazon_network_at_allocation)).upper() == "MFN":
                        origin_state = "Chandigarh"
                    elif wh and ("KARNATAKA" in (wh.name or "").upper() or any((wh.code or "").upper().startswith(p) for p in ("BLR", "KWZ"))):
                        origin_state = "Karnataka"
                    elif wh and ("MAHARASTRA" in (wh.name or "").upper() or "MAHARASHTRA" in (wh.name or "").upper() or any((wh.code or "").upper().startswith(p) for p in ("BOM", "PNQ", "ISK"))):
                        origin_state = "Maharashtra"
                    elif wh and ("WEST_BANGA" in (wh.name or "").upper() or "WEST BENGAL" in (wh.name or "").upper() or any((wh.code or "").upper().startswith(p) for p in ("CCX", "CCU"))):
                        origin_state = "West Bengal"
                    elif wh and ("TAMIL_NADU" in (wh.name or "").upper() or "TAMIL NADU" in (wh.name or "").upper() or any((wh.code or "").upper().startswith(p) for p in ("CJB", "MAA"))):
                        origin_state = "Tamil Nadu"
                    elif wh and ("TELANGANA" in (wh.name or "").upper() or (wh.code or "").upper().startswith("HYD")):
                        origin_state = "Telangana"
                    elif wh and ("MADHYA_PRA" in (wh.name or "").upper() or "MADHYA PRADESH" in (wh.name or "").upper() or any((wh.code or "").upper().startswith(p) for p in ("SIDA", "IDX"))):
                        origin_state = "Madhya Pradesh"
                    elif wh and ("UTTARPRADE" in (wh.name or "").upper() or "UTTAR PRADESH" in (wh.name or "").upper() or (wh.code or "").upper().startswith("LKO")):
                        origin_state = "Uttar Pradesh"
                    elif wh and ("GUJARATH" in (wh.name or "").upper() or "GUJARAT" in (wh.name or "").upper() or (wh.code or "").upper().startswith("AMD")):
                        origin_state = "Gujarat"
                    else:
                        origin_state = "Chandigarh" if (company_id in (2, 3) or series_clean in ("VSHB", "IN", "MFN")) else "Karnataka"

                    is_central = (
                        (wh and (wh.code or "").upper() in ("VSHB", "IN", "BKR_CENTRAL", "AUTO_GODOWN")) or
                        (wh and wh.warehouse_type and "CENTRAL" in str(wh.warehouse_type).upper()) or
                        (alloc.amazon_network_at_allocation and getattr(alloc.amazon_network_at_allocation, "value", str(alloc.amazon_network_at_allocation)).upper() == "MFN") or
                        series_clean in ("VSHB", "IN", "MFN")
                    )

                    godown_name = wh.name if wh else (alloc.amazon_network_at_allocation.value if alloc.amazon_network_at_allocation else "Amazon AFN")

                    # Structure origin addresses accurately
                    if is_central:
                        addr_1 = hub.address if (hub and hub.address) else "Plot no: 150, Industrial & Business Park-2"
                        addr_2 = hub.city if (hub and hub.city) else "Chandigarh"
                        addr_3 = f"{origin_state} - 160002"
                    elif hub and hub.address:
                        addr_parts = [p.strip() for p in hub.address.split(",") if p.strip()]
                        addr_1 = addr_parts[0] if len(addr_parts) > 0 else f"Amazon FC {godown_name}"
                        addr_2 = addr_parts[1] if len(addr_parts) > 1 else (hub.city or "")
                        addr_3 = addr_parts[2] if len(addr_parts) > 2 else origin_state
                    else:
                        addr_1 = f"Amazon FC {godown_name}"
                        addr_2 = hub.city if (hub and hub.city) else ""
                        addr_3 = origin_state

                    order_id = alloc.order_id
                    item_code = alloc.sku
                    prod_name_clean = (prod.name or "").strip() if prod else ""
                    if prod_name_clean and prod_name_clean.upper() != alloc_sku:
                        item_name = prod_name_clean
                    elif base_prod and base_prod.name:
                        item_name = base_prod.name
                    else:
                        item_name = prod_name_clean or alloc.sku

                    hsn_code = (
                        alloc.hsn_code
                        or (prod.hsn if prod and prod.hsn else "")
                        or (base_prod.hsn if base_prod and base_prod.hsn else "")
                        or ""
                    )
                    hsn_desc = (
                        (prod.category if prod and prod.category else None)
                        or (base_prod.category if base_prod and base_prod.category else None)
                        or "Other"
                    )
                    pack_size = (
                        (prod.unit if prod and prod.unit else None)
                        or (base_prod.unit if base_prod and base_prod.unit else None)
                        or ""
                    )
                    qty = alloc.allocated_qty or alloc.reconciled_qty or 1

                    fallback_rate = (
                        float(prod.default_gst_rate)
                        if (prod and prod.default_gst_rate is not None)
                        else (float(base_prod.default_gst_rate) if (base_prod and base_prod.default_gst_rate is not None) else 18.0)
                    )

                    pur_rate = (
                        float(prod.item_rate)
                        if (prod and prod.item_rate and float(prod.item_rate) > 0)
                        else (float(base_prod.item_rate) if (base_prod and base_prod.item_rate and float(base_prod.item_rate) > 0) else 0.0)
                    )
                    pur_rate_str = f"{round(pur_rate, 2):g}" if pur_rate > 0 else ""
                    rate_1_str = f"{pur_rate:.4f}" if pur_rate > 0 else ""

                    cust_gstin = (alloc.customer_gstin or "").strip()
                    dest_state, _, default_b2c_party = resolve_state_info(
                        alloc.state_name, cust_gstin, fallback_state=origin_state
                    )
                    is_intra = bool(alloc.state_name and dest_state.upper() == origin_state.upper())

                    if alloc.gross_amount is not None and alloc.net_amount is not None:
                        gross_amt = round(float(alloc.gross_amount), 2)
                        net_amt = round(float(alloc.net_amount), 2)
                        total_tax = round(float(alloc.tax_amount), 2) if alloc.tax_amount is not None else round(net_amt - gross_amt, 2)
                        gst_rate = derive_gst_rate(gross_amt, total_tax, fallback_rate)
                        rate_unit = round(gross_amt / qty, 2)
                    else:
                        gst_rate = fallback_rate
                        selling_price = pur_rate * 1.35 if pur_rate > 0 else 500.0
                        rate_unit = round(selling_price / (1 + (gst_rate / 100.0)), 2)
                        gross_amt = round(rate_unit * qty, 2)
                        total_tax = round(gross_amt * (gst_rate / 100.0), 2)
                        net_amt = round(gross_amt + total_tax, 2)

                    if abs(gst_rate) <= 0.005:
                        group_tax = "GST TAXFREE"
                    else:
                        group_tax = f"GST {gst_rate:.2f}%"

                    if abs(total_tax) <= 0.005:
                        sgst = 0.0
                        cgst = 0.0
                        igst = 0.0
                        tax_3 = "0.00"
                        tax_region = "CGST/SGST" if is_intra else "IGST"
                    elif is_intra:
                        sgst = round(total_tax / 2.0, 2)
                        cgst = round(total_tax - sgst, 2)
                        igst = 0.0
                        half_rate = gst_rate / 2.0
                        tax_3 = f"{half_rate:.2f}"
                        tax_region = "CGST/SGST"
                    else:
                        sgst = 0.0
                        cgst = 0.0
                        igst = round(total_tax, 2)
                        tax_3 = f"{gst_rate:.2f}"
                        tax_region = "IGST"

                    cost_amt = round(pur_rate * qty, 2) if pur_rate > 0 else ""

                    if is_in_series:
                        actual_dt = alloc.invoice_date or alloc.shipment_date or alloc.order_date or alloc.updated_at or alloc.created_at
                    else:
                        actual_dt = alloc.shipment_date or alloc.invoice_date or alloc.order_date or alloc.updated_at or alloc.created_at
                    alloc_dt = actual_dt.strftime("%d/%m/%Y") if actual_dt else datetime.utcnow().strftime("%d/%m/%Y")

                    state_name = dest_state
                    raw_party = (alloc.party_name or "").strip()
                    party_name = raw_party if raw_party else default_b2c_party

                    row = [
                        sno, bill_no, alloc_dt, item_code, item_name, hsn_code, group_tax,
                        cust_gstin,
                        state_name,
                        party_name, pack_size, qty, rate_unit, gross_amt,
                        sgst if sgst > 0 else "", cgst if cgst > 0 else "", igst if igst > 0 else "",
                        "", "", "", tax_3, net_amt, "",
                        net_amt, tax_region, "", " ", f"AMZ-SYNC-{alloc.amazon_line_item_id or ''}", " ",
                        "", "", "", "", order_id, godown_name,
                        pur_rate_str,
                        rate_1_str,
                        "", "Amazon Logistics", " ", addr_1, addr_2, addr_3,
                        hsn_code, hsn_desc
                    ]
                    data_rows.append(row)

                    b_qty += qty
                    b_gross += gross_amt
                    b_sgst += sgst
                    b_cgst += cgst
                    b_igst += igst
                    b_net += net_amt
                    if pur_rate > 0:
                        b_cost += (pur_rate * qty)

                subtotal_row = [
                    "", "BILL NO. WISE TOTALS",
                    "", "", "", "", "", "", "", "", "",
                    b_qty, "", round(b_gross, 2),
                    round(b_sgst, 2) if b_sgst > 0 else "",
                    round(b_cgst, 2) if b_cgst > 0 else "",
                    round(b_igst, 2) if b_igst > 0 else "",
                    "", "", "", "", round(b_net, 2), "",
                    round(b_net, 2), "", "", "", "", "", "", "", "", "", "",
                    "", "", "", "", "", "", "", "", "", "", ""
                ]
                data_rows.append(subtotal_row)

                grand_qty += b_qty
                grand_gross += b_gross
                grand_sgst += b_sgst
                grand_cgst += b_cgst
                grand_igst += b_igst
                grand_net += b_net
                grand_cost += b_cost
                grand_cash += b_net

        # Final Grand Totals Row
        if sno > 0:
            grand_total_row = [
                "",                                                # 0: SNO.
                "GRAND TOTALS",                                    # 1: BILL NO.
                "", "", "", "", "", "", "", "", "",                # 2-10: (empty)
                grand_qty,                                         # 11: SALE QUANTITY
                "",                                                # 12: RATE/UNIT
                round(grand_gross, 2),                             # 13: GROSS AMOUNT
                round(grand_sgst, 2) if grand_sgst > 0 else "",    # 14: TOTAL SGST AMOUNT
                round(grand_cgst, 2) if grand_cgst > 0 else "",    # 15: TOTAL CGST AMOUNT
                round(grand_igst, 2) if grand_igst > 0 else "",    # 16: TOTAL IGST AMOUNT
                "", "", "", "",                                    # 17-20: (empty)
                round(grand_net, 2),                               # 21: NET AMOUNT
                round(grand_disc, 2) if grand_disc > 0 else "",    # 22: CD VALUE
                round(grand_cash, 2) if grand_cash > 0 else "",    # 23: CASH
                "",                                                # 24: TAX REGION
                round(grand_disc, 2) if grand_disc > 0 else "",    # 25: SCHEME(RS.)
                "", "", "", "", "", "", "", "", "",                # 26-34: (empty)
                "", "", "", "", "", "", "", "", "", ""             # 35-44: (empty)
            ]
            data_rows.append(grand_total_row)

        timestamp_str = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        filename_base = f"Accountant_Sales_{series_clean}_{timestamp_str}"

        report_label = f"Accountant Sales ({series_clean})"
        if series_clean == "AFN":
            report_label = "Accountant Sales (Amazon AFN - FBA)"
        elif series_clean == "MFN":
            report_label = "Accountant Sales (Amazon MFN - Merchant)"
        elif series_clean == "ALL":
            report_label = "Accountant Sales (All Series - Excl. Amazon)"

        return SeriesReportService._export_dataset(
            db=db,
            company_id=company_id,
            data_rows=data_rows,
            title_str=title_str,
            filename_base=filename_base,
            sheet_title=f"{series_clean[:10]}_Sales",
            report_type_label=report_label,
            file_format=file_format
        )

    @staticmethod
    def _export_hsn_purchase_dataset(
        db: Session,
        company_id: Optional[int],
        data_rows: List[List[Any]],
        title_str: str,
        filename_base: str,
        sheet_title: str,
        report_type_label: str,
        file_format: str = "csv",
        extra_sheets: Optional[List[Tuple[str, List[str], List[List[Any]], set]]] = None
    ) -> Tuple[Union[str, bytes], str, str, int]:
        num_cols = len(PURCHASE_REPORT_COLUMNS)
        purchase_net_amount_cols = {12}
        purchase_amount_cols = {11, 12, 14}
        if file_format.lower() == "csv":
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow([""] * num_cols)
            writer.writerow([title_str] * num_cols)
            writer.writerow(PURCHASE_REPORT_COLUMNS)
            _write_csv_rows(writer, data_rows, purchase_amount_cols, purchase_net_amount_cols)
            content = output.getvalue()
            filename = f"{filename_base}.csv"
            media_type = "text/csv"
            filepath = os.path.join(REPORTS_DIR, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)
            if company_id:
                rep_hist = ReportHistory(
                    company_id=company_id,
                    report_type=report_type_label,
                    file_path=filepath,
                    download_link=f"/api/reports/download/{filename}"
                )
                db.add(rep_hist)
                db.commit()
            return content, filename, media_type, len(data_rows)
        else:
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
            from openpyxl.utils import get_column_letter

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = sheet_title[:31]

            ws.append([""] * num_cols)
            ws.append([title_str] * num_cols)
            title_cell = ws.cell(row=2, column=1)
            title_cell.font = Font(name="Tahoma", size=12, bold=True, color="1E293B")
            title_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
            for c in range(1, num_cols + 1):
                ws.cell(row=2, column=c).fill = title_fill

            ws.append(PURCHASE_REPORT_COLUMNS)
            header_fill = PatternFill(start_color="F0F0F0", end_color="F0F0F0", fill_type="solid")
            header_font = Font(name="Courier New", size=8, bold=True, color="0F172A")
            for c in range(1, num_cols + 1):
                cell = ws.cell(row=3, column=c)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

            thin_border = Border(
                left=Side(style='thin', color='E2E8F0'),
                right=Side(style='thin', color='E2E8F0'),
                top=Side(style='thin', color='E2E8F0'),
                bottom=Side(style='thin', color='E2E8F0')
            )
            grand_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")

            col_widths = {c: len(str(PURCHASE_REPORT_COLUMNS[c-1])) for c in range(1, num_cols + 1)}
            current_row_idx = 4
            for r in data_rows:
                ws.append(r)
                is_grand = (len(r) > 9 and r[0] == "" and str(r[9]).strip() != "")

                for c_idx in range(1, min(len(r) + 1, num_cols + 1)):
                    cell = ws.cell(row=current_row_idx, column=c_idx)
                    cell.border = thin_border
                    if is_grand:
                        cell.font = Font(name="Tahoma", size=10, bold=True, color="92400E")
                        cell.fill = grand_fill
                    else:
                        cell.font = Font(name="Tahoma", size=10, color="334155")

                    if c_idx in (10, 11, 12, 14):
                        cell.alignment = Alignment(horizontal="right")

                    if c_idx in purchase_net_amount_cols:
                        _format_excel_cell(cell, is_net_amount=True)
                    elif c_idx in purchase_amount_cols:
                        _format_excel_cell(cell, is_amount=True)
                    elif c_idx == 10:
                        _format_excel_cell(cell, is_qty=True)

                    val_len = len(str(r[c_idx-1] or ''))
                    if val_len > col_widths.get(c_idx, 0):
                        col_widths[c_idx] = val_len

                current_row_idx += 1

            for c_idx, max_len in col_widths.items():
                col_letter = get_column_letter(c_idx)
                ws.column_dimensions[col_letter].width = min(max(max_len + 3, 10), 45)

            _append_extra_sheets(wb, extra_sheets, header_fill, header_font, thin_border, grand_fill)

            stream = io.BytesIO()
            wb.save(stream)
            excel_bytes = stream.getvalue()

            filename = f"{filename_base}.xlsx"
            media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            filepath = os.path.join(REPORTS_DIR, filename)
            with open(filepath, "wb") as f:
                f.write(excel_bytes)

            if company_id:
                rep_hist = ReportHistory(
                    company_id=company_id,
                    report_type=report_type_label,
                    file_path=filepath,
                    download_link=f"/api/reports/download/{filename}"
                )
                db.add(rep_hist)
                db.commit()

            return excel_bytes, filename, media_type, len(data_rows)

    @staticmethod
    def _export_inventory_register_dataset(
        db: Session,
        company_id: Optional[int],
        data_rows: List[List[Any]],
        filename_base: str,
        sheet_title: str,
        report_type_label: str,
        file_format: str = "excel",
        extra_sheets: Optional[List[Tuple[str, List[str], List[List[Any]], set]]] = None
    ) -> Tuple[Union[str, bytes], str, str, int]:
        inv_amount_cols = {17, 20, 21}
        inv_qty_cols = {6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 18}
        if file_format.lower() == "csv":
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(INVENTORY_REGISTER_COLUMNS)
            _write_csv_rows(writer, data_rows, inv_amount_cols)
            content = output.getvalue()
            filename = f"{filename_base}.csv"
            media_type = "text/csv"
            filepath = os.path.join(REPORTS_DIR, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)
            if company_id:
                rep_hist = ReportHistory(
                    company_id=company_id,
                    report_type=report_type_label,
                    file_path=filepath,
                    download_link=f"/api/reports/download/{filename}"
                )
                db.add(rep_hist)
                db.commit()
            return content, filename, media_type, len(data_rows)
        else:
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
            from openpyxl.utils import get_column_letter

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = sheet_title[:31]

            ws.append(INVENTORY_REGISTER_COLUMNS)
            header_fill = PatternFill(start_color="F0F0F0", end_color="F0F0F0", fill_type="solid")
            header_font = Font(name="Calibri", size=10, bold=True, color="0F172A")
            for c in range(1, 22):
                cell = ws.cell(row=1, column=c)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

            thin_border = Border(
                left=Side(style='thin', color='E2E8F0'),
                right=Side(style='thin', color='E2E8F0'),
                top=Side(style='thin', color='E2E8F0'),
                bottom=Side(style='thin', color='E2E8F0')
            )
            grand_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")

            col_widths = {c: len(str(INVENTORY_REGISTER_COLUMNS[c-1])) for c in range(1, 22)}
            current_row_idx = 2
            for r in data_rows:
                ws.append(r)
                is_grand = (r[1] == "GRAND TOTALS")

                for c_idx in range(1, 22):
                    cell = ws.cell(row=current_row_idx, column=c_idx)
                    cell.border = thin_border
                    if is_grand:
                        cell.font = Font(name="Calibri", size=10, bold=True, color="92400E")
                        cell.fill = grand_fill
                    else:
                        cell.font = Font(name="Calibri", size=10, color="334155")

                    if c_idx in (6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 21):
                        cell.alignment = Alignment(horizontal="right")

                    if c_idx in inv_amount_cols:
                        _format_excel_cell(cell, is_amount=True)
                    elif c_idx in inv_qty_cols:
                        _format_excel_cell(cell, is_qty=True)

                    val_len = len(str(r[c_idx-1] or ''))
                    if val_len > col_widths[c_idx]:
                        col_widths[c_idx] = val_len

                current_row_idx += 1

            for c_idx, max_len in col_widths.items():
                col_letter = get_column_letter(c_idx)
                ws.column_dimensions[col_letter].width = min(max(max_len + 3, 10), 45)

            _append_extra_sheets(wb, extra_sheets, header_fill, header_font, thin_border, grand_fill)

            stream = io.BytesIO()
            wb.save(stream)
            excel_bytes = stream.getvalue()

            filename = f"{filename_base}.xlsx"
            media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            filepath = os.path.join(REPORTS_DIR, filename)
            with open(filepath, "wb") as f:
                f.write(excel_bytes)

            if company_id:
                rep_hist = ReportHistory(
                    company_id=company_id,
                    report_type=report_type_label,
                    file_path=filepath,
                    download_link=f"/api/reports/download/{filename}"
                )
                db.add(rep_hist)
                db.commit()

            return excel_bytes, filename, media_type, len(data_rows)

    @staticmethod
    def generate_purchase_report(
        db: Session,
        company_id: Optional[int] = None,
        vendor_id: Optional[int] = None,
        date_from: Optional[Union[date, str]] = None,
        date_to: Optional[Union[date, str]] = None,
        file_format: str = "csv",
        warehouse_ids: Optional[Union[str, List[int]]] = None,
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Generates the Official 15-Column HSN WISE PURCHASE REPORT matching media_1793182489464_8bbd9f4d.xlsx.
        """
        date_from = parse_date_param(date_from)
        date_to = parse_date_param(date_to)
        is_wh_subset, sel_wh_ids, _ = SeriesReportService._parse_warehouse_filter(
            db, company_id, warehouse_ids
        )
        query = db.query(Purchase)
        if company_id:
            query = query.filter(Purchase.company_id == company_id)
        if vendor_id:
            query = query.filter(Purchase.vendor_id == vendor_id)
        if is_wh_subset:
            query = query.filter(Purchase.warehouse_id.in_(sel_wh_ids))
        if date_from:
            query = query.filter(func.coalesce(Purchase.date, Purchase.created_at) >= datetime.combine(date_from, datetime.min.time()))
        if date_to:
            query = query.filter(func.coalesce(Purchase.date, Purchase.created_at) <= datetime.combine(date_to, datetime.max.time()))

        query = query.options(
            selectinload(Purchase.items),
            selectinload(Purchase.vendor)
        )
        purchases = query.order_by(func.coalesce(Purchase.date, Purchase.created_at).asc(), Purchase.id.asc()).all()

        prod_map = {prod.sku.upper(): prod for prod in db.query(Product).all()}

        d_from_str = date_from.strftime("%d/%m/%Y") if date_from else "01/10/2026"
        d_to_str = date_to.strftime("%d/%m/%Y") if date_to else datetime.utcnow().strftime("%d/%m/%Y")
        title_str = f"HSN WISE PURCHASE REPORT From {d_from_str} to {d_to_str}"

        data_rows: List[List[Any]] = []
        sno = 0
        grand_qty = 0
        grand_gross = 0.0
        grand_net = 0.0

        for p in purchases:
            items = p.items or []
            if not items:
                continue

            bill_no = p.invoice_number or f"PUR-{p.id}"
            p_date = p.date or p.created_at
            bill_date = p_date.strftime("%d/%m/%Y") if p_date else ""
            vendor = p.vendor
            party_name = vendor.name if vendor else (p.vendor_name or "Vendor A/C")
            gst_no = vendor.gst_number if vendor and vendor.gst_number else ""
            gst_state = deduce_state_from_gstin(gst_no, "Chandigarh")

            for it in items:
                sno += 1
                prod = prod_map.get(it.product_sku.upper()) if it.product_sku else None
                item_code = it.product_sku
                item_name = it.description or (prod.name if prod else it.product_sku)
                hsn_code = it.hsn or (prod.hsn if prod else "") or ""
                pack_size = prod.unit if prod else (getattr(it, "unit", "") or "PCS")
                qty = float(it.qty or 0)
                rate_unit = float(it.unit_cost or 0)
                gross_amt = round(qty * rate_unit, 2)
                gst_rate = float(it.gst_pct or (prod.default_gst_rate if prod else 18.0) or 0)

                is_interstate = (gst_no and not gst_no.startswith("04")) or (gst_state.lower() != "chandigarh")
                tax_region = "IGST" if is_interstate else "CGST/SGST"

                tax_amount = round(gross_amt * (gst_rate / 100.0), 2)
                net_amt = round(float(it.line_total or (gross_amt + tax_amount)), 2)
                company_name = (prod.brand if (prod and getattr(prod, 'brand', None)) else "GENERAL") or "GENERAL"
                hsn_desc = prod.category if prod and prod.category else "Other"

                row = [
                    sno,                                       # 0: SNO.
                    bill_no,                                   # 1: BILL NO.
                    bill_date,                                 # 2: BILL DATE
                    party_name,                                # 3: PARTY NAME
                    company_name,                              # 4: COMPANY NAME
                    item_code,                                 # 5: ITEM CODE
                    item_name,                                 # 6: ITEM NAME
                    pack_size,                                 # 7: PACK / SIZE
                    "1",                                       # 8: LOT NUMBER
                    qty,                                       # 9: TOTAL QUANTITY
                    gross_amt,                                 # 10: GROSS AMOUNT
                    net_amt,                                   # 11: NET AMOUNT
                    tax_region,                                # 12: TAX REGION
                    gst_rate,                                  # 13: TAX-1(%)
                    hsn_code,                                  # 14: HSN CODE
                    hsn_desc                                   # 15: HSN DESCRIPTION
                ]
                data_rows.append(row)

                grand_qty += qty
                grand_gross += gross_amt
                grand_net += net_amt

        if sno > 0:
            grand_total_row = [
                "", "", "", "", "", "", "", "", "",
                grand_qty,
                round(grand_gross, 2),
                round(grand_net, 2),
                "", "", "", ""
            ]
            data_rows.append(grand_total_row)

        timestamp_str = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        filename_base = f"HSN_Wise_Purchases_{timestamp_str}"

        return SeriesReportService._export_hsn_purchase_dataset(
            db=db,
            company_id=company_id,
            data_rows=data_rows,
            title_str=title_str,
            filename_base=filename_base,
            sheet_title="Report",
            report_type_label="HSN Wise Purchase Report",
            file_format=file_format
        )

    @staticmethod
    def _parse_spapi_ledger_inventory(
        raw_ledger: str,
        ledger_date_used: date,
        chd_wh_codes: set,
        known_skus: Dict[str, str],
        name_to_sku: Dict[str, str],
        prod_by_sku: Dict[str, Product],
        warehouses: List[Warehouse],
        hub_map: Dict[int, Any],
        amazon_service_cls: Any,
        search: Optional[str] = None,
        include_fc_codes: Optional[set] = None,
    ) -> Tuple[Dict[str, Dict[str, Any]], List[List[Any]], List[List[Any]]]:
        """Parse SP-API Ledger Summary TSV/CSV into per-SKU totals and summaries."""
        if not raw_ledger or len([ln for ln in raw_ledger.splitlines() if ln.strip()]) <= 1:
            return {}, [], []

        sample_line = raw_ledger.splitlines()[0]
        delim = "\t" if "\t" in sample_line else ","
        reader = csv.DictReader(io.StringIO(raw_ledger), delimiter=delim)
        target_dt_strs = {
            ledger_date_used.strftime("%m/%d/%Y"),
            ledger_date_used.strftime("%Y-%m-%d"),
            ledger_date_used.strftime("%d/%m/%Y"),
        }
        search_val = search.strip().lower() if isinstance(search, str) and search.strip() else None

        sku_totals: Dict[str, Dict[str, Any]] = {}
        fc_totals: Dict[str, Dict[str, Any]] = {}
        fc_breakdown_rows: List[List[Any]] = []
        godown_rows: List[List[Any]] = []

        for row in reader:
            row_dt = (row.get("Date") or "").strip()
            if row_dt and row_dt not in target_dt_strs:
                continue
            loc = (row.get("Location") or "").strip().upper()
            if not loc:
                continue
            if include_fc_codes is not None:
                if loc not in include_fc_codes:
                    continue
            elif loc in chd_wh_codes:
                continue
            qty = int(float(row.get("Ending Warehouse Balance") or 0))
            if qty == 0:
                continue

            disp = (row.get("Disposition") or "").strip().upper()
            raw_msku = (row.get("MSKU") or "").strip()
            title = (row.get("Title") or "").strip()
            norm_sku = amazon_service_cls.normalize_amazon_sku(
                raw_msku, known_skus, name_to_sku=name_to_sku, title=title
            )
            if norm_sku and norm_sku.strip().upper() in prod_by_sku:
                p = prod_by_sku[norm_sku.strip().upper()]
                sku_key = p.sku
                brand = getattr(p, "brand", None) or "(NIL)"
                name = p.name
                pack_size = p.unit or ""
                hsn = p.hsn or ""
                gst_rate = float(p.default_gst_rate or 18.0)
                pur_rate = float(p.item_rate or 0.0)
            else:
                sku_key = raw_msku
                brand = "(RATE MISSING)"
                name = title or raw_msku
                pack_size = "PCS"
                hsn = ""
                gst_rate = 18.0
                pur_rate = 0.0

            if search_val and search_val not in sku_key.lower() and search_val not in (name or "").lower():
                continue

            sku_entry = sku_totals.setdefault(sku_key, {
                "brand": brand, "sku": sku_key, "name": name, "pack_size": pack_size,
                "qty": 0.0, "hsn": hsn, "gst_rate": gst_rate, "pur_rate": pur_rate,
            })
            sku_entry["qty"] += float(qty)

            line_val = qty * pur_rate
            fc_entry = fc_totals.setdefault(loc, {"qty": 0, "val": 0.0})
            fc_entry["qty"] += qty
            fc_entry["val"] += line_val
            fc_breakdown_rows.append([
                loc, raw_msku, sku_key, name, disp or "SELLABLE",
                qty, round(pur_rate, 2), round(line_val, 2),
            ])

        for loc_code in sorted(fc_totals):
            wh_obj = next((w for w in warehouses if (w.code or "").strip().upper() == loc_code), None)
            hub_obj = hub_map.get(wh_obj.hub_id) if wh_obj and wh_obj.hub_id else None
            godown_rows.append([
                "Amazon FC (Excl. Chandigarh)",
                loc_code,
                wh_obj.name if wh_obj else (hub_obj.state if hub_obj else loc_code),
                f"Amazon SP-API Ledger ({ledger_date_used.strftime('%d/%m/%Y')})",
                fc_totals[loc_code]["qty"],
                round(fc_totals[loc_code]["val"], 2),
            ])

        return sku_totals, godown_rows, fc_breakdown_rows

    @staticmethod
    def _fetch_non_empty_spapi_ledger(
        client: Any,
        desired_date: date,
        today_ist: date,
        chd_wh_codes: set,
        known_skus: Dict[str, str],
        name_to_sku: Dict[str, str],
        prod_by_sku: Dict[str, Product],
        warehouses: List[Warehouse],
        hub_map: Dict[int, Any],
        amazon_service_cls: Any,
        search: Optional[str] = None,
        allow_create: bool = True,
        include_fc_codes: Optional[set] = None,
    ) -> Tuple[bool, date, Dict[str, Dict[str, Any]], List[List[Any]], List[List[Any]]]:
        """
        Fetch SP-API Ledger for desired_date; when desired_date is within the recent 5-day lag
        window and returns empty or header-only rows, reuse recent ready DONE reports (up to 5 days back).
        """
        candidate_dates: List[Tuple[date, bool]] = []
        if desired_date >= today_ist - timedelta(days=5):
            # Prefer ready DONE reports first (desired_date back 5 days) before requesting creation
            for delta in range(0, 6):
                d = desired_date - timedelta(days=delta)
                candidate_dates.append((d, False))
            if allow_create:
                candidate_dates.append((desired_date, True))
        else:
            candidate_dates.append((desired_date, allow_create))

        tried = set()
        for cand_d, should_create in candidate_dates:
            if (cand_d, should_create) in tried:
                continue
            tried.add((cand_d, should_create))
            raw = client.fetch_ledger_summary_report(cand_d, max_wait_seconds=25, allow_create=should_create)
            has_data_lines = bool(raw and len([ln for ln in raw.splitlines() if ln.strip()]) > 1)
            if not has_data_lines:
                continue
            sku_totals, godown_rows, fc_breakdown = SeriesReportService._parse_spapi_ledger_inventory(
                raw_ledger=raw,
                ledger_date_used=cand_d,
                chd_wh_codes=chd_wh_codes,
                known_skus=known_skus,
                name_to_sku=name_to_sku,
                prod_by_sku=prod_by_sku,
                warehouses=warehouses,
                hub_map=hub_map,
                amazon_service_cls=amazon_service_cls,
                search=search,
                include_fc_codes=include_fc_codes,
            )
            if include_fc_codes is not None or sku_totals or fc_breakdown:
                return True, cand_d, sku_totals, godown_rows, fc_breakdown

        return False, desired_date, {}, [], []

    @staticmethod
    def _compute_period_register_flows(
        db: Session,
        company_id: Optional[int],
        prod_by_id: Dict[int, Product],
        prod_by_sku: Dict[str, Product],
        included_wh_ids: List[int],
        period_start: date,
        period_end: date,
        include_purchases_and_sales: bool = True,
    ) -> Dict[str, Dict[str, float]]:
        """Aggregate Purchase, Sales, Sales Return, Receipts, and Issues per SKU for [period_start, period_end]."""
        start_dt = datetime.combine(period_start, datetime.min.time())
        end_dt = datetime.combine(period_end, datetime.max.time())
        flows: Dict[str, Dict[str, float]] = {}

        def _row(sku_key: str) -> Dict[str, float]:
            if sku_key not in flows:
                flows[sku_key] = {
                    "purchase": 0.0,
                    "pur_return": 0.0,
                    "receipts": 0.0,
                    "sale": 0.0,
                    "sale_val": 0.0,
                    "sale_return": 0.0,
                    "sale_return_val": 0.0,
                    "issues": 0.0,
                }
            return flows[sku_key]

        def _resolve_sku(pid: Optional[int], raw_sku: Optional[str]) -> Optional[str]:
            if pid and pid in prod_by_id and prod_by_id[pid].sku:
                return prod_by_id[pid].sku
            if raw_sku:
                up = raw_sku.strip().upper()
                if up in prod_by_sku and prod_by_sku[up].sku:
                    return prod_by_sku[up].sku
            return None

        if include_purchases_and_sales:
            # 1. Purchases
            pur_dt_expr = func.coalesce(Purchase.date, Purchase.created_at)
            pur_q = db.query(PurchaseItem.product_id, PurchaseItem.product_sku, func.sum(PurchaseItem.qty)).join(
                Purchase, Purchase.id == PurchaseItem.purchase_id
            ).filter(
                func.coalesce(Purchase.status, "") != "Cancelled",
                pur_dt_expr >= start_dt,
                pur_dt_expr <= end_dt,
            )
            if company_id:
                pur_q = pur_q.filter(Purchase.company_id == company_id)
            for pid, psku, q in pur_q.group_by(PurchaseItem.product_id, PurchaseItem.product_sku).all():
                sk = _resolve_sku(pid, psku)
                if sk and float(q or 0) != 0:
                    _row(sk)["purchase"] += float(q or 0)

            # 2. Sales
            sale_q = db.query(
                SaleItem.product_id,
                SaleItem.sku,
                func.sum(SaleItem.quantity),
                func.sum(SaleItem.taxable_amount),
            ).join(Sale, Sale.id == SaleItem.sale_id).filter(
                func.coalesce(Sale.status, "") != "Cancelled",
                Sale.sale_date >= start_dt,
                Sale.sale_date <= end_dt,
            )
            if company_id:
                sale_q = sale_q.filter(Sale.company_id == company_id)
            for pid, ssku, q, val in sale_q.group_by(SaleItem.product_id, SaleItem.sku).all():
                sk = _resolve_sku(pid, ssku)
                if sk and (float(q or 0) != 0 or float(val or 0) != 0):
                    r = _row(sk)
                    r["sale"] += float(q or 0)
                    r["sale_val"] += float(val or 0)

            # 3. Sales Returns
            sr_q = db.query(
                SalesReturnItem.product_id,
                SalesReturnItem.sku_snapshot,
                func.sum(SalesReturnItem.returned_quantity),
                func.sum(func.coalesce(SalesReturnItem.total_price, 0) - func.coalesce(SalesReturnItem.tax_amount, 0)),
            ).join(SalesReturn, SalesReturn.id == SalesReturnItem.return_id).filter(
                func.coalesce(SalesReturn.status, "") != "Cancelled",
                SalesReturn.return_date >= start_dt,
                SalesReturn.return_date <= end_dt,
            )
            if company_id:
                sr_q = sr_q.filter(SalesReturn.company_id == company_id)
            for pid, rsku, q, val in sr_q.group_by(SalesReturnItem.product_id, SalesReturnItem.sku_snapshot).all():
                sk = _resolve_sku(pid, rsku)
                if sk and (float(q or 0) != 0 or float(val or 0) != 0):
                    r = _row(sk)
                    r["sale_return"] += float(q or 0)
                    r["sale_return_val"] += float(val or 0)

        # 4. Warehouse stock movements (Receipts, Issues, Purchase Reversals)
        if included_wh_ids:
            ignored_noise = {"HalteDB Rollback", "HalteDB Sync"}
            pur_in_sources = {"PURCHASE"}
            pur_rev_sources = {"PURCHASE_RETURN", "PURCHASE_DELETE_REVERSE", "PURCHASE_EDIT_REVERSE"}
            sale_sources = {"OFFLINE_POS", "SALE", "WEBSITE_HALTE", "SALE_CANCELLED", "SALE_DELETE_RESTORE", "Customer Return"}

            mov_q = db.query(
                InventoryMovement.product_id,
                InventoryMovement.source,
                func.sum(InventoryMovement.qty_changed),
            ).filter(
                InventoryMovement.warehouse_id.in_(included_wh_ids),
                InventoryMovement.timestamp >= start_dt,
                InventoryMovement.timestamp <= end_dt,
            )
            if company_id:
                mov_q = mov_q.filter(InventoryMovement.company_id == company_id)
            for pid, src, delta in mov_q.group_by(InventoryMovement.product_id, InventoryMovement.source).all():
                sk = _resolve_sku(pid, None)
                d_val = float(delta or 0)
                if not sk or d_val == 0 or src in ignored_noise:
                    continue
                if src in pur_in_sources or src in sale_sources:
                    continue
                if src in pur_rev_sources and d_val < 0:
                    _row(sk)["pur_return"] += abs(d_val)
                elif d_val > 0:
                    _row(sk)["receipts"] += d_val
                elif d_val < 0:
                    _row(sk)["issues"] += abs(d_val)

        return flows

    @staticmethod
    def _compute_db_inventory_as_of(
        db: Session,
        company_id: Optional[int],
        warehouse_ids: List[int],
        target_date: Optional[date] = None,
    ) -> Dict[Tuple[int, int], int]:
        """Compute exact (warehouse_id, product_id) closing stock as of target_date 23:59:59."""
        if not warehouse_ids:
            return {}
        inv_q = db.query(Inventory.warehouse_id, Inventory.product_id, Inventory.current_qty).filter(
            Inventory.warehouse_id.in_(warehouse_ids)
        )
        if company_id:
            inv_q = inv_q.filter(Inventory.company_id == company_id)
        stock_map: Dict[Tuple[int, int], int] = {
            (wid, pid): int(qty or 0) for wid, pid, qty in inv_q.all()
        }
        if target_date:
            cutoff_dt = datetime.combine(target_date, datetime.max.time())
            mov_q = db.query(
                InventoryMovement.warehouse_id,
                InventoryMovement.product_id,
                func.sum(InventoryMovement.qty_changed),
            ).filter(
                InventoryMovement.warehouse_id.in_(warehouse_ids),
                InventoryMovement.timestamp > cutoff_dt,
            )
            if company_id:
                mov_q = mov_q.filter(InventoryMovement.company_id == company_id)
            for wid, pid, delta in mov_q.group_by(InventoryMovement.warehouse_id, InventoryMovement.product_id).all():
                stock_map[(wid, pid)] = stock_map.get((wid, pid), 0) - int(delta or 0)
        return stock_map

    @staticmethod
    def generate_inventory_register(
        db: Session,
        company_id: Optional[int] = None,
        series: Optional[str] = None,
        search: Optional[str] = None,
        date_from: Optional[Union[date, str]] = None,
        date_to: Optional[Union[date, str]] = None,
        file_format: str = "excel",
        warehouse_ids: Optional[Union[str, List[int]]] = None,
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Generates the 21-Column Closing Stock / Inventory Register.
        Supports explicit custom multi-warehouse selection (warehouse_ids) or legacy scopes.
        """
        date_from = parse_date_param(date_from)
        date_to = parse_date_param(date_to)
        scope = (series or "ALL").strip().upper()
        if scope in ("", "GST", "JGST"):
            scope = "ALL"

        selected_wh_id_list: List[int] = []
        if isinstance(warehouse_ids, str):
            selected_wh_id_list = [int(x.strip()) for x in warehouse_ids.split(",") if x.strip().isdigit()]
        elif isinstance(warehouse_ids, (list, tuple, set)):
            selected_wh_id_list = [int(x) for x in warehouse_ids if str(x).strip().isdigit()]

        if not selected_wh_id_list and scope == "STATE_HUB_FC_CS":
            return SeriesReportService.generate_state_hub_fc_closing_report(
                db=db,
                company_id=company_id,
                date_to=date_to,
                search=search,
                file_format=file_format,
            )

        prod_query = db.query(Product)
        if company_id:
            prod_query = prod_query.filter(Product.company_id == company_id)
        if search and isinstance(search, str) and search.strip():
            s_val = search.strip()
            prod_query = prod_query.filter(
                or_(
                    Product.sku.ilike(f"%{s_val}%"),
                    Product.name.ilike(f"%{s_val}%")
                )
            )

        products = prod_query.order_by(Product.sku.asc()).all()
        prod_by_id = {p.id: p for p in products}
        prod_by_sku = {p.sku.strip().upper(): p for p in products if p.sku}
        known_skus = {p.sku.strip().upper(): p.sku for p in products if p.sku}
        name_to_sku = {p.name.strip().upper(): p.sku for p in products if p.name and p.sku}

        # Load warehouses + hubs for company
        wh_q = db.query(Warehouse).outerjoin(StateHub, StateHub.id == Warehouse.hub_id)
        if company_id:
            wh_q = wh_q.filter(Warehouse.company_id == company_id)
        warehouses = wh_q.order_by(Warehouse.id.asc()).all()
        hub_map = {h.id: h for h in db.query(StateHub).all()}

        def _is_chd_wh(w: Warehouse) -> bool:
            code = (w.code or "").strip().upper()
            hub = hub_map.get(w.hub_id) if w.hub_id else None
            hub_code = (hub.hub_code or "").strip().upper() if hub else ""
            hub_state = (hub.state or "").strip().upper() if hub else ""
            return (
                code in ("VSHB", "KWZ2", "IN", "CHD-24/9", "CHD - 150", "CHD - 185")
                or code.startswith("CHD")
                or hub_code in ("CHD", "CHANDIGARH")
                or "CHANDIGARH" in hub_state
            )

        chd_wh_codes = {(w.code or "").strip().upper() for w in warehouses if _is_chd_wh(w) and w.code}
        chd_wh_codes.update({"VSHB", "KWZ2", "IN"})

        use_custom_warehouses = len(selected_wh_id_list) > 0
        use_scoped_closing = (not use_custom_warehouses) and scope in (
            "AMAZON_FC_EXCL_CHD",
            "CHD_EXCL_VSHB",
            "CHD_PHYSICAL_ONLY",
            "JSPL_CLOSING_FINAL",
            "JSPL_CLOSING_PHYSICAL",
        )

        extra_sheets: List[Tuple[str, List[str], List[List[Any]], set]] = []
        today_ist = (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()
        target_date = min(date_to or today_ist, today_ist)
        period_start = date_from if (date_from and date_from <= target_date) else target_date.replace(day=1)
        opening_date = period_start - timedelta(days=1)

        def _make_entry(brand: str, sku_key: str, name: str, pack_size: str, closing_qty: float, opening_qty: float, hsn: str, gst_rate: float, pur_rate: float) -> Dict[str, Any]:
            return {
                "brand": brand,
                "sku": sku_key,
                "name": name,
                "pack_size": pack_size,
                "qty": float(closing_qty),
                "opening_qty": float(opening_qty),
                "hsn": hsn,
                "gst_rate": gst_rate,
                "pur_rate": pur_rate,
            }

        included_wh_ids: List[int] = []

        if use_custom_warehouses:
            from app.services.amazon_client import get_amazon_client, SPAPIAmazonClient
            from app.services.amazon_service import AmazonService

            wh_id_set = set(selected_wh_id_list)
            selected_whs = [w for w in warehouses if w.id in wh_id_set]
            if not selected_whs:
                raise ValueError("None of the selected warehouses belong to the active company.")

            sku_rows_map = {}
            godown_summary_rows: List[List[Any]] = []
            fc_breakdown_rows: List[List[Any]] = []
            per_wh_sku_qty: Dict[Tuple[str, str], int] = {}

            def _add_custom_entry(
                sku_key: str, brand: str, name: str, pack_size: str,
                closing_delta: float, opening_delta: float,
                hsn: str, gst_rate: float, pur_rate: float,
            ):
                if sku_key not in sku_rows_map:
                    sku_rows_map[sku_key] = _make_entry(
                        brand=brand, sku_key=sku_key, name=name, pack_size=pack_size,
                        closing_qty=0.0, opening_qty=0.0, hsn=hsn, gst_rate=gst_rate, pur_rate=pur_rate,
                    )
                sku_rows_map[sku_key]["qty"] += float(closing_delta)
                sku_rows_map[sku_key]["opening_qty"] += float(opening_delta)

            selected_db_whs = [
                w for w in selected_whs
                if str(getattr(w.warehouse_type, "value", w.warehouse_type) or "").upper() != "FULFILLMENT_CENTER"
            ]
            selected_fc_whs = [
                w for w in selected_whs
                if str(getattr(w.warehouse_type, "value", w.warehouse_type) or "").upper() == "FULFILLMENT_CENTER"
            ]

            if selected_db_whs:
                db_ids = [w.id for w in selected_db_whs]
                included_wh_ids.extend(db_ids)
                db_close = SeriesReportService._compute_db_inventory_as_of(db, company_id, db_ids, date_to)
                db_open = SeriesReportService._compute_db_inventory_as_of(db, company_id, db_ids, opening_date)
                for w in selected_db_whs:
                    w_qty = 0
                    w_val = 0.0
                    for p in products:
                        q = int(db_close.get((w.id, p.id), 0) or 0)
                        oq = int(db_open.get((w.id, p.id), 0) or 0)
                        if q != 0:
                            per_wh_sku_qty[(w.code, p.sku)] = per_wh_sku_qty.get((w.code, p.sku), 0) + q
                        if q == 0 and oq == 0:
                            continue
                        rate = float(p.item_rate or 0.0)
                        w_qty += q
                        w_val += q * rate
                        _add_custom_entry(
                            sku_key=p.sku,
                            brand=getattr(p, "brand", None) or "(NIL)",
                            name=p.name,
                            pack_size=p.unit or "",
                            closing_delta=q,
                            opening_delta=oq,
                            hsn=p.hsn or "",
                            gst_rate=float(p.default_gst_rate or 18.0),
                            pur_rate=rate,
                        )
                    godown_summary_rows.append([
                        "Physical / Central Warehouse",
                        w.code,
                        w.name,
                        f"ERP DB ({target_date.strftime('%d/%m/%Y')})",
                        w_qty,
                        round(w_val, 2),
                    ])

            if selected_fc_whs:
                fc_codes_set = {(w.code or "").strip().upper() for w in selected_fc_whs if w.code}
                ledger_parsed = False
                open_fc_sku_map: Dict[str, float] = {}
                try:
                    client = get_amazon_client(company_id=company_id, db=db) if company_id else None
                    if isinstance(client, SPAPIAmazonClient):
                        ledger_parsed, ledger_date_used, fc_close_map, fc_godowns, fc_breakdown_rows = (
                            SeriesReportService._fetch_non_empty_spapi_ledger(
                                client=client,
                                desired_date=target_date,
                                today_ist=today_ist,
                                chd_wh_codes=set(),
                                known_skus=known_skus,
                                name_to_sku=name_to_sku,
                                prod_by_sku=prod_by_sku,
                                warehouses=warehouses,
                                hub_map=hub_map,
                                amazon_service_cls=AmazonService,
                                search=search,
                                allow_create=True,
                                include_fc_codes=fc_codes_set,
                            )
                        )
                        if ledger_parsed:
                            godown_by_code = {row[1]: row for row in fc_godowns}
                            for w in selected_fc_whs:
                                code_u = (w.code or "").strip().upper()
                                if code_u in godown_by_code:
                                    godown_summary_rows.append(godown_by_code[code_u])
                                else:
                                    godown_summary_rows.append([
                                        "Amazon FC",
                                        w.code,
                                        w.name,
                                        f"Amazon SP-API Ledger ({ledger_date_used.strftime('%d/%m/%Y')})",
                                        0,
                                        0.0,
                                    ])
                            for bk in fc_breakdown_rows:
                                per_wh_sku_qty[(bk[0], bk[2])] = per_wh_sku_qty.get((bk[0], bk[2]), 0) + int(bk[5] or 0)

                            ok_open, _, fc_open_map, _, _ = SeriesReportService._fetch_non_empty_spapi_ledger(
                                client=client,
                                desired_date=opening_date,
                                today_ist=today_ist,
                                chd_wh_codes=set(),
                                known_skus=known_skus,
                                name_to_sku=name_to_sku,
                                prod_by_sku=prod_by_sku,
                                warehouses=warehouses,
                                hub_map=hub_map,
                                amazon_service_cls=AmazonService,
                                search=search,
                                allow_create=False,
                                include_fc_codes=fc_codes_set,
                            )
                            if ok_open:
                                for sk, oinfo in fc_open_map.items():
                                    open_fc_sku_map[sk] = oinfo["qty"]
                                    if sk not in fc_close_map:
                                        _add_custom_entry(
                                            sku_key=sk, brand=oinfo["brand"], name=oinfo["name"],
                                            pack_size=oinfo["pack_size"], closing_delta=0.0,
                                            opening_delta=oinfo["qty"], hsn=oinfo["hsn"],
                                            gst_rate=oinfo["gst_rate"], pur_rate=oinfo["pur_rate"],
                                        )
                            else:
                                fc_ids = [w.id for w in selected_fc_whs]
                                fc_db_open = SeriesReportService._compute_db_inventory_as_of(db, company_id, fc_ids, opening_date)
                                for p in products:
                                    oq = sum(int(fc_db_open.get((wid, p.id), 0) or 0) for wid in fc_ids)
                                    if oq != 0:
                                        open_fc_sku_map[p.sku] = float(oq)
                                        if p.sku not in fc_close_map:
                                            _add_custom_entry(
                                                sku_key=p.sku, brand=getattr(p, "brand", None) or "(NIL)", name=p.name,
                                                pack_size=p.unit or "", closing_delta=0.0, opening_delta=oq,
                                                hsn=p.hsn or "", gst_rate=float(p.default_gst_rate or 18.0),
                                                pur_rate=float(p.item_rate or 0.0),
                                            )
                            for sk, info in fc_close_map.items():
                                _add_custom_entry(
                                    sku_key=sk, brand=info["brand"], name=info["name"],
                                    pack_size=info["pack_size"], closing_delta=info["qty"],
                                    opening_delta=open_fc_sku_map.get(sk, 0.0), hsn=info["hsn"],
                                    gst_rate=info["gst_rate"], pur_rate=info["pur_rate"],
                                )
                except Exception as led_err:
                    logger.warning(f"Custom FC SP-API fetch failed for {fc_codes_set}: {led_err}")

                if not ledger_parsed:
                    fc_ids = [w.id for w in selected_fc_whs]
                    included_wh_ids.extend(fc_ids)
                    fc_close = SeriesReportService._compute_db_inventory_as_of(db, company_id, fc_ids, date_to)
                    fc_open = SeriesReportService._compute_db_inventory_as_of(db, company_id, fc_ids, opening_date)
                    for w in selected_fc_whs:
                        w_qty = 0
                        w_val = 0.0
                        for p in products:
                            q = int(fc_close.get((w.id, p.id), 0) or 0)
                            oq = int(fc_open.get((w.id, p.id), 0) or 0)
                            if q != 0:
                                per_wh_sku_qty[(w.code, p.sku)] = per_wh_sku_qty.get((w.code, p.sku), 0) + q
                            if q == 0 and oq == 0:
                                continue
                            rate = float(p.item_rate or 0.0)
                            w_qty += q
                            w_val += q * rate
                            _add_custom_entry(
                                sku_key=p.sku,
                                brand=getattr(p, "brand", None) or "(NIL)",
                                name=p.name,
                                pack_size=p.unit or "",
                                closing_delta=q,
                                opening_delta=oq,
                                hsn=p.hsn or "",
                                gst_rate=float(p.default_gst_rate or 18.0),
                                pur_rate=rate,
                            )
                        godown_summary_rows.append([
                            "Amazon FC (ERP DB)",
                            w.code,
                            w.name,
                            f"ERP DB ({target_date.strftime('%d/%m/%Y')})",
                            w_qty,
                            round(w_val, 2),
                        ])

            flows = SeriesReportService._compute_period_register_flows(
                db=db,
                company_id=company_id,
                prod_by_id=prod_by_id,
                prod_by_sku=prod_by_sku,
                included_wh_ids=included_wh_ids,
                period_start=period_start,
                period_end=target_date,
                include_purchases_and_sales=True,
            )
            search_val = search.strip().lower() if isinstance(search, str) and search.strip() else None
            for sk, fl in flows.items():
                if sk.upper().startswith("SERV"):
                    continue
                if sk not in sku_rows_map and sk.strip().upper() in prod_by_sku:
                    p = prod_by_sku[sk.strip().upper()]
                    if search_val and search_val not in p.sku.lower() and search_val not in (p.name or "").lower():
                        continue
                    _add_custom_entry(
                        sku_key=p.sku, brand=getattr(p, "brand", None) or "(NIL)", name=p.name,
                        pack_size=p.unit or "", closing_delta=0.0, opening_delta=0.0,
                        hsn=p.hsn or "", gst_rate=float(p.default_gst_rate or 18.0),
                        pur_rate=float(p.item_rate or 0.0),
                    )
                if sk in sku_rows_map:
                    sku_rows_map[sk]["flow"] = fl

            ordered_entries = [
                sku_rows_map[k]
                for k in sorted(sku_rows_map.keys())
                if (
                    sku_rows_map[k]["qty"] != 0
                    or sku_rows_map[k]["opening_qty"] != 0
                    or any(sku_rows_map[k].get("flow", {}).get(fld, 0) != 0 for fld in ("purchase", "pur_return", "receipts", "sale", "sale_return", "issues"))
                )
            ]

            if godown_summary_rows:
                sum_qty = sum(int(r[4] or 0) for r in godown_summary_rows)
                sum_val = sum(float(r[5] or 0.0) for r in godown_summary_rows)
                godown_summary_rows.append([
                    "GRAND TOTAL", "", f"As of {target_date.strftime('%d/%m/%Y')}", "", sum_qty, round(sum_val, 2)
                ])
                extra_sheets.append((
                    "Godown Summary",
                    ["Group", "Warehouse Code", "Warehouse Name", "Data Source", "Closing Qty", "Closing Value (Pur Rate)"],
                    godown_summary_rows,
                    {5, 6},
                ))
            if fc_breakdown_rows:
                fc_tot_q = sum(int(r[5] or 0) for r in fc_breakdown_rows)
                fc_tot_v = sum(float(r[7] or 0.0) for r in fc_breakdown_rows)
                fc_breakdown_rows.append([
                    "GRAND TOTAL", "", "", "", "", fc_tot_q, "", round(fc_tot_v, 2)
                ])
                extra_sheets.append((
                    "Amazon FC Breakdown",
                    ["FC Code", "Amazon MSKU", "ERP SKU", "Product Name", "Disposition", "Ending Qty", "Pur Rate", "Closing Value"],
                    fc_breakdown_rows,
                    {6, 7, 8},
                ))
            if len(selected_whs) > 1 and per_wh_sku_qty:
                wh_codes_order = [w.code for w in selected_whs]
                wh_headers = ["SKU", "Brand", "Product Name", *wh_codes_order, "Combined Qty", "Pur Rate", "Combined Value"]
                wh_rows: List[List[Any]] = []
                wh_col_totals = [0 for _ in wh_codes_order]
                comb_tot_q = 0
                comb_tot_v = 0.0
                active_custom_skus = sorted({sk for (_, sk) in per_wh_sku_qty.keys()})
                for sk in active_custom_skus:
                    p = prod_by_sku.get(sk.strip().upper())
                    entry_info = sku_rows_map.get(sk)
                    qtys = [per_wh_sku_qty.get((wc, sk), 0) for wc in wh_codes_order]
                    tot_q = sum(qtys)
                    if tot_q == 0:
                        continue
                    rate = float(p.item_rate or 0.0) if p else float((entry_info or {}).get("pur_rate", 0.0))
                    val = round(tot_q * rate, 2)
                    for idx_w, qv in enumerate(qtys):
                        wh_col_totals[idx_w] += qv
                    comb_tot_q += tot_q
                    comb_tot_v += val
                    wh_rows.append([
                        sk,
                        (getattr(p, "brand", None) or "(NIL)") if p else ((entry_info or {}).get("brand") or "(RATE MISSING)"),
                        p.name if p else ((entry_info or {}).get("name") or sk),
                        *qtys, tot_q, round(rate, 2), val,
                    ])
                if wh_rows:
                    wh_rows.append(["GRAND TOTAL", "", "", *wh_col_totals, comb_tot_q, "", round(comb_tot_v, 2)])
                    extra_sheets.append(("Warehouse Breakdown", wh_headers, wh_rows, set(range(4, len(wh_headers) + 1))))

            if len(selected_whs) == 1:
                safe_code = re.sub(r"[^A-Za-z0-9_-]+", "_", selected_whs[0].code or "WH")
                scope_label = f"WH_{safe_code}"
            elif len(selected_whs) >= len(warehouses):
                scope_label = f"All_{len(selected_whs)}_Warehouses"
            else:
                scope_label = f"{len(selected_whs)}_Warehouses"

        elif not use_scoped_closing:
            # Legacy ALL warehouses mode, respecting date_to closing and opening_date rollback accurately
            wh_ids = [w.id for w in warehouses]
            included_wh_ids = wh_ids
            stock_map = SeriesReportService._compute_db_inventory_as_of(db, company_id, wh_ids, date_to)
            open_map = SeriesReportService._compute_db_inventory_as_of(db, company_id, wh_ids, opening_date)
            sku_rows_map: Dict[str, Dict[str, Any]] = {}
            for p in products:
                qty_sum = sum(stock_map.get((wid, p.id), 0) for wid in wh_ids)
                open_sum = sum(open_map.get((wid, p.id), 0) for wid in wh_ids)
                sku_rows_map[p.sku] = _make_entry(
                    brand=getattr(p, "brand", None) or "(NIL)",
                    sku_key=p.sku,
                    name=p.name,
                    pack_size=p.unit or "",
                    closing_qty=qty_sum,
                    opening_qty=open_sum,
                    hsn=p.hsn or "",
                    gst_rate=float(p.default_gst_rate or 18.0),
                    pur_rate=float(p.item_rate or 0.0),
                )
            ordered_entries = [sku_rows_map[p.sku] for p in products]
            scope_label = "All Godowns"
        else:
            from app.services.amazon_client import get_amazon_client, SPAPIAmazonClient
            from app.services.amazon_service import AmazonService

            sku_rows_map = {}
            godown_summary_rows: List[List[Any]] = []
            fc_breakdown_rows: List[List[Any]] = []

            include_amazon_fc = scope in ("AMAZON_FC_EXCL_CHD", "JSPL_CLOSING_FINAL", "JSPL_CLOSING_PHYSICAL")
            include_chd = scope in ("CHD_EXCL_VSHB", "CHD_PHYSICAL_ONLY", "JSPL_CLOSING_FINAL", "JSPL_CLOSING_PHYSICAL")
            exclude_kwz2_from_chd = scope in ("CHD_PHYSICAL_ONLY", "JSPL_CLOSING_PHYSICAL")

            def _add_entry(
                sku_key: str, brand: str, name: str, pack_size: str,
                closing_delta: float, opening_delta: float,
                hsn: str, gst_rate: float, pur_rate: float,
            ):
                if sku_key not in sku_rows_map:
                    sku_rows_map[sku_key] = _make_entry(
                        brand=brand, sku_key=sku_key, name=name, pack_size=pack_size,
                        closing_qty=0.0, opening_qty=0.0, hsn=hsn, gst_rate=gst_rate, pur_rate=pur_rate,
                    )
                sku_rows_map[sku_key]["qty"] += float(closing_delta)
                sku_rows_map[sku_key]["opening_qty"] += float(opening_delta)

            # Part 1: Chandigarh stock (strictly excluding virtual VSHB, plus KWZ2/IN FCs for CHD_PHYSICAL_ONLY)
            chd_breakdown_skus: Dict[Tuple[int, str], int] = {}
            chd_whs: List[Warehouse] = []
            if include_chd:
                excluded_chd_codes = {"VSHB", "KWZ2", "IN"} if exclude_kwz2_from_chd else {"VSHB"}
                chd_whs = [
                    w for w in warehouses
                    if _is_chd_wh(w)
                    and (w.code or "").strip().upper() not in excluded_chd_codes
                    and not (exclude_kwz2_from_chd and str(getattr(w.warehouse_type, "value", w.warehouse_type) or "").upper() == "FULFILLMENT_CENTER")
                ]
                chd_wh_ids = [w.id for w in chd_whs]
                included_wh_ids.extend(chd_wh_ids)
                chd_stock = SeriesReportService._compute_db_inventory_as_of(db, company_id, chd_wh_ids, date_to)
                chd_open = SeriesReportService._compute_db_inventory_as_of(db, company_id, chd_wh_ids, opening_date)

                for w in chd_whs:
                    w_qty = 0
                    w_val = 0.0
                    for p in products:
                        q = int(chd_stock.get((w.id, p.id), 0) or 0)
                        oq = int(chd_open.get((w.id, p.id), 0) or 0)
                        if q != 0:
                            chd_breakdown_skus[(w.id, p.sku)] = q
                        if q == 0 and oq == 0:
                            continue
                        rate = float(p.item_rate or 0.0)
                        w_qty += q
                        w_val += q * rate
                        _add_entry(
                            sku_key=p.sku,
                            brand=getattr(p, "brand", None) or "(NIL)",
                            name=p.name,
                            pack_size=p.unit or "",
                            closing_delta=q,
                            opening_delta=oq,
                            hsn=p.hsn or "",
                            gst_rate=float(p.default_gst_rate or 18.0),
                            pur_rate=rate,
                        )
                    godown_summary_rows.append([
                        "Chandigarh Offline (3 WHs)" if exclude_kwz2_from_chd else "Chandigarh (Excl. VSHB)",
                        w.code,
                        w.name,
                        "ERP DB (As of Date)",
                        w_qty,
                        round(w_val, 2),
                    ])

                vshb_wh = next((w for w in warehouses if (w.code or "").strip().upper() == "VSHB"), None)
                if vshb_wh:
                    godown_summary_rows.append([
                        "EXCLUDED (Virtual Stock)",
                        "VSHB",
                        vshb_wh.name,
                        "Excluded per CA rule",
                        0,
                        0,
                    ])

            # Part 2: Amazon FC Stock excluding Chandigarh (matched directly to Amazon SP-API Ledger)
            if include_amazon_fc:
                ledger_parsed = False
                open_ledger_sku_map: Dict[str, float] = {}
                try:
                    client = get_amazon_client(company_id=company_id, db=db) if company_id else None
                    if isinstance(client, SPAPIAmazonClient):
                        ledger_parsed, ledger_date_used, fc_close_map, fc_godowns, fc_breakdown_rows = (
                            SeriesReportService._fetch_non_empty_spapi_ledger(
                                client=client,
                                desired_date=target_date,
                                today_ist=today_ist,
                                chd_wh_codes=chd_wh_codes,
                                known_skus=known_skus,
                                name_to_sku=name_to_sku,
                                prod_by_sku=prod_by_sku,
                                warehouses=warehouses,
                                hub_map=hub_map,
                                amazon_service_cls=AmazonService,
                                search=search,
                                allow_create=True,
                            )
                        )
                        if ledger_parsed:
                            godown_summary_rows.extend(fc_godowns)
                            # Fetch opening FC ledger for period_start - 1 day (reuse DONE or quick fetch)
                            ok_open, _, fc_open_map, _, _ = SeriesReportService._fetch_non_empty_spapi_ledger(
                                client=client,
                                desired_date=opening_date,
                                today_ist=today_ist,
                                chd_wh_codes=chd_wh_codes,
                                known_skus=known_skus,
                                name_to_sku=name_to_sku,
                                prod_by_sku=prod_by_sku,
                                warehouses=warehouses,
                                hub_map=hub_map,
                                amazon_service_cls=AmazonService,
                                search=search,
                                allow_create=False,
                            )
                            if ok_open:
                                for sk, oinfo in fc_open_map.items():
                                    open_ledger_sku_map[sk] = oinfo["qty"]
                                    if sk not in fc_close_map:
                                        _add_entry(
                                            sku_key=sk, brand=oinfo["brand"], name=oinfo["name"],
                                            pack_size=oinfo["pack_size"], closing_delta=0.0,
                                            opening_delta=oinfo["qty"], hsn=oinfo["hsn"],
                                            gst_rate=oinfo["gst_rate"], pur_rate=oinfo["pur_rate"],
                                        )
                            else:
                                # Fallback FC opening to ERP DB non-CHD FCs on opening_date
                                non_chd_ids = [w.id for w in warehouses if not _is_chd_wh(w)]
                                fc_db_open = SeriesReportService._compute_db_inventory_as_of(db, company_id, non_chd_ids, opening_date)
                                for p in products:
                                    oq = sum(int(fc_db_open.get((wid, p.id), 0) or 0) for wid in non_chd_ids)
                                    if oq != 0:
                                        open_ledger_sku_map[p.sku] = float(oq)
                                        if p.sku not in fc_close_map:
                                            _add_entry(
                                                sku_key=p.sku, brand=getattr(p, "brand", None) or "(NIL)", name=p.name,
                                                pack_size=p.unit or "", closing_delta=0.0, opening_delta=oq,
                                                hsn=p.hsn or "", gst_rate=float(p.default_gst_rate or 18.0),
                                                pur_rate=float(p.item_rate or 0.0),
                                            )

                            for sk, info in fc_close_map.items():
                                _add_entry(
                                    sku_key=sk,
                                    brand=info["brand"],
                                    name=info["name"],
                                    pack_size=info["pack_size"],
                                    closing_delta=info["qty"],
                                    opening_delta=open_ledger_sku_map.get(sk, 0.0),
                                    hsn=info["hsn"],
                                    gst_rate=info["gst_rate"],
                                    pur_rate=info["pur_rate"],
                                )
                except Exception as led_err:
                    logger.warning(f"SP-API Ledger fetch failed for company {company_id} on {target_date}: {led_err}")

                if not ledger_parsed:
                    # Fallback to ERP DB non-Chandigarh warehouses as of target_date
                    non_chd_whs = [w for w in warehouses if not _is_chd_wh(w)]
                    non_chd_ids = [w.id for w in non_chd_whs]
                    included_wh_ids.extend(non_chd_ids)
                    non_chd_stock = SeriesReportService._compute_db_inventory_as_of(db, company_id, non_chd_ids, date_to)
                    non_chd_open = SeriesReportService._compute_db_inventory_as_of(db, company_id, non_chd_ids, opening_date)
                    for w in non_chd_whs:
                        w_qty = 0
                        w_val = 0.0
                        for p in products:
                            q = int(non_chd_stock.get((w.id, p.id), 0) or 0)
                            oq = int(non_chd_open.get((w.id, p.id), 0) or 0)
                            if q == 0 and oq == 0:
                                continue
                            rate = float(p.item_rate or 0.0)
                            w_qty += q
                            w_val += q * rate
                            _add_entry(
                                sku_key=p.sku,
                                brand=getattr(p, "brand", None) or "(NIL)",
                                name=p.name,
                                pack_size=p.unit or "",
                                closing_delta=q,
                                opening_delta=oq,
                                hsn=p.hsn or "",
                                gst_rate=float(p.default_gst_rate or 18.0),
                                pur_rate=rate,
                            )
                        godown_summary_rows.append([
                            "Amazon FC (ERP DB Fallback)",
                            w.code,
                            w.name,
                            f"ERP DB Fallback ({target_date.strftime('%d/%m/%Y')})",
                            w_qty,
                            round(w_val, 2),
                        ])

            # Enrich scoped entries with period register activity (Purchases, Sales, Returns, Receipts, Issues)
            flows = SeriesReportService._compute_period_register_flows(
                db=db,
                company_id=company_id,
                prod_by_id=prod_by_id,
                prod_by_sku=prod_by_sku,
                included_wh_ids=included_wh_ids,
                period_start=period_start,
                period_end=target_date,
                include_purchases_and_sales=(scope != "AMAZON_FC_EXCL_CHD"),
            )
            search_val = search.strip().lower() if isinstance(search, str) and search.strip() else None
            for sk, fl in flows.items():
                if sk.upper().startswith("SERV"):
                    continue
                if sk not in sku_rows_map and sk.strip().upper() in prod_by_sku:
                    p = prod_by_sku[sk.strip().upper()]
                    if search_val and search_val not in p.sku.lower() and search_val not in (p.name or "").lower():
                        continue
                    _add_entry(
                        sku_key=p.sku,
                        brand=getattr(p, "brand", None) or "(NIL)",
                        name=p.name,
                        pack_size=p.unit or "",
                        closing_delta=0.0,
                        opening_delta=0.0,
                        hsn=p.hsn or "",
                        gst_rate=float(p.default_gst_rate or 18.0),
                        pur_rate=float(p.item_rate or 0.0),
                    )
                if sk in sku_rows_map:
                    sku_rows_map[sk]["flow"] = fl

            ordered_entries = [
                sku_rows_map[k]
                for k in sorted(sku_rows_map.keys())
                if (
                    sku_rows_map[k]["qty"] != 0
                    or sku_rows_map[k]["opening_qty"] != 0
                    or any(sku_rows_map[k].get("flow", {}).get(fld, 0) != 0 for fld in ("purchase", "pur_return", "receipts", "sale", "sale_return", "issues"))
                )
            ]

            if godown_summary_rows:
                sum_qty = sum(int(r[4] or 0) for r in godown_summary_rows)
                sum_val = sum(float(r[5] or 0.0) for r in godown_summary_rows)
                godown_summary_rows.append([
                    "GRAND TOTAL", "", f"As of {target_date.strftime('%d/%m/%Y')}", "", sum_qty, round(sum_val, 2)
                ])
                extra_sheets.append((
                    "Godown Summary",
                    ["Group", "Warehouse Code", "Warehouse Name", "Data Source", "Closing Qty", "Closing Value (Pur Rate)"],
                    godown_summary_rows,
                    {5, 6},
                ))
            if fc_breakdown_rows:
                fc_tot_q = sum(int(r[5] or 0) for r in fc_breakdown_rows)
                fc_tot_v = sum(float(r[7] or 0.0) for r in fc_breakdown_rows)
                fc_breakdown_rows.append([
                    "GRAND TOTAL", "", "", "", "", fc_tot_q, "", round(fc_tot_v, 2)
                ])
                extra_sheets.append((
                    "Amazon FC Breakdown",
                    ["FC Code", "Amazon MSKU", "ERP SKU", "Product Name", "Disposition", "Ending Qty", "Pur Rate", "Closing Value"],
                    fc_breakdown_rows,
                    {6, 7, 8},
                ))
            if include_chd and len(chd_whs) > 1 and chd_breakdown_skus:
                wh_headers = ["SKU", "Brand", "Product Name", *[w.code for w in chd_whs], "Combined Qty", "Pur Rate", "Combined Value"]
                wh_rows: List[List[Any]] = []
                wh_col_totals = [0 for _ in chd_whs]
                comb_tot_q = 0
                comb_tot_v = 0.0
                active_chd_skus = sorted({sk for (_, sk) in chd_breakdown_skus.keys()})
                for sk in active_chd_skus:
                    p = prod_by_sku.get(sk.strip().upper())
                    if not p:
                        continue
                    qtys = [chd_breakdown_skus.get((w.id, sk), 0) for w in chd_whs]
                    tot_q = sum(qtys)
                    if tot_q == 0:
                        continue
                    rate = float(p.item_rate or 0.0)
                    val = round(tot_q * rate, 2)
                    for idx_w, qv in enumerate(qtys):
                        wh_col_totals[idx_w] += qv
                    comb_tot_q += tot_q
                    comb_tot_v += val
                    wh_rows.append([
                        p.sku, getattr(p, "brand", None) or "(NIL)", p.name,
                        *qtys, tot_q, round(rate, 2), val,
                    ])
                if wh_rows:
                    wh_rows.append(["GRAND TOTAL", "", "", *wh_col_totals, comb_tot_q, "", round(comb_tot_v, 2)])
                    num_cols = set(range(4, len(wh_headers) + 1))
                    extra_sheets.append(("CHD Warehouse Breakdown", wh_headers, wh_rows, num_cols))

            scope_label = scope

        if not use_custom_warehouses and not use_scoped_closing:
            flows = SeriesReportService._compute_period_register_flows(
                db=db,
                company_id=company_id,
                prod_by_id=prod_by_id,
                prod_by_sku=prod_by_sku,
                included_wh_ids=included_wh_ids,
                period_start=period_start,
                period_end=target_date,
                include_purchases_and_sales=True,
            )
            for entry in ordered_entries:
                fl = flows.get(entry["sku"])
                if fl:
                    entry["flow"] = fl

        data_rows: List[List[Any]] = []
        sno = 0
        grand_closing_stock = 0.0
        grand_opening_stock = 0.0
        grand_purchase = 0.0
        grand_pur_return = 0.0
        grand_receipts = 0.0
        grand_sale = 0.0
        grand_sale_return = 0.0
        grand_net_sale = 0.0
        grand_net_sale_val = 0.0
        grand_issues = 0.0
        grand_closing_val = 0.0

        for entry in ordered_entries:
            sno += 1
            company_name = entry["brand"]
            sku = entry["sku"]
            name = entry["name"]
            pack_size = entry["pack_size"]
            closing_stock = float(entry["qty"] or 0)
            opening_stock = float(entry.get("opening_qty") or 0)
            fl = entry.get("flow") or {}
            pur_qty = float(fl.get("purchase", 0.0))
            pur_ret_qty = float(fl.get("pur_return", 0.0))
            rec_qty = float(fl.get("receipts", 0.0))
            sale_qty = float(fl.get("sale", 0.0))
            sr_qty = float(fl.get("sale_return", 0.0))
            net_sale_qty = sale_qty - sr_qty
            net_sale_val = round(float(fl.get("sale_val", 0.0)) - float(fl.get("sale_return_val", 0.0)), 2)
            iss_qty = float(fl.get("issues", 0.0))

            hsn = entry["hsn"]
            gst_rate = float(entry["gst_rate"] or 18.0)
            gst_tax = f"GST {int(gst_rate) if gst_rate.is_integer() else gst_rate}%"
            pur_rate = float(entry["pur_rate"] or 0.0)
            closing_val = round(closing_stock * pur_rate, 2)

            row = [
                sno,                                           # 0: SNO.
                company_name,                                  # 1: COMPANY NAME
                sku,                                           # 2: ITEM CODE
                name,                                          # 3: ITEM NAME
                pack_size,                                     # 4: PACK/SIZE
                closing_stock,                                 # 5: CLOSING STOCK
                opening_stock,                                 # 6: OPENING STOCK-1
                pur_qty if pur_qty != 0 else "",               # 7: PURCHASE-1
                "",                                            # 8: PUR FREE QTY
                pur_ret_qty if pur_ret_qty != 0 else "",       # 9: PUR.RETURN-1
                rec_qty if rec_qty != 0 else "",               # 10: RECEIPTS-1
                sale_qty if sale_qty != 0 else "",             # 11: SALE-1
                "",                                            # 12: SALE FREE QTY
                sr_qty if sr_qty != 0 else "",                 # 13: SALE RETURN-1
                "",                                            # 14: SR FREE QTY
                net_sale_qty if (sale_qty != 0 or sr_qty != 0) else "",  # 15: NET SALE-1
                net_sale_val if (sale_qty != 0 or sr_qty != 0 or net_sale_val != 0) else "",  # 16: NET SALE VALUE-1
                iss_qty if iss_qty != 0 else "",               # 17: ISSUES-1
                hsn,                                           # 18: GROUP9
                gst_tax,                                       # 19: GST TAX
                closing_val                                    # 20: CLOSING VALUE(PUR RATE)
            ]
            data_rows.append(row)

            grand_closing_stock += closing_stock
            grand_opening_stock += opening_stock
            grand_purchase += pur_qty
            grand_pur_return += pur_ret_qty
            grand_receipts += rec_qty
            grand_sale += sale_qty
            grand_sale_return += sr_qty
            grand_net_sale += net_sale_qty
            grand_net_sale_val += net_sale_val
            grand_issues += iss_qty
            grand_closing_val += closing_val

        if sno > 0:
            grand_row = [
                "",                                            # 0: SNO.
                "GRAND TOTALS",                                # 1: COMPANY NAME
                "", "", "",                                    # 2-4: (empty)
                grand_closing_stock,                           # 5: CLOSING STOCK
                grand_opening_stock,                           # 6: OPENING STOCK-1
                grand_purchase,                                # 7: PURCHASE-1
                "",                                            # 8: PUR FREE QTY
                grand_pur_return,                              # 9: PUR.RETURN-1
                grand_receipts,                                # 10: RECEIPTS-1
                grand_sale,                                    # 11: SALE-1
                "",                                            # 12: SALE FREE QTY
                grand_sale_return,                             # 13: SALE RETURN-1
                "",                                            # 14: SR FREE QTY
                grand_net_sale,                                # 15: NET SALE-1
                round(grand_net_sale_val, 2),                  # 16: NET SALE VALUE-1
                grand_issues,                                  # 17: ISSUES-1
                "", "",                                        # 18-19: (empty)
                round(grand_closing_val, 2)                    # 20: CLOSING VALUE(PUR RATE)
            ]
            data_rows.append(grand_row)

        as_of_tag = target_date.strftime("%Y%m%d") if date_to else datetime.utcnow().strftime("%Y%m%d")
        timestamp_str = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        filename_base = f"Inventory_Register_{scope_label}_{as_of_tag}_{timestamp_str}"

        return SeriesReportService._export_inventory_register_dataset(
            db=db,
            company_id=company_id,
            data_rows=data_rows,
            filename_base=filename_base,
            sheet_title="Report",
            report_type_label=f"Closing Stock Register ({scope_label})",
            file_format=file_format,
            extra_sheets=extra_sheets,
        )

    @staticmethod
    def generate_state_hub_fc_closing_report(
        db: Session,
        company_id: Optional[int] = None,
        date_to: Optional[Union[date, str]] = None,
        search: Optional[str] = None,
        file_format: str = "excel",
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Generates a Closing Stock (CS) Report broken down by every State Hub and every FC / Offline Godown.
        Excludes virtual VSHB stock; pulls Chandigarh offline warehouses from ERP DB and Amazon FCs
        (including KWZ2) from Amazon SP-API Ledger (falling back to ERP DB if unavailable).
        """
        from app.services.amazon_client import get_amazon_client, SPAPIAmazonClient
        from app.services.amazon_service import AmazonService

        date_to = parse_date_param(date_to)
        today_ist = (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()
        target_date = min(date_to or today_ist, today_ist)

        prod_q = db.query(Product)
        if company_id:
            prod_q = prod_q.filter(Product.company_id == company_id)
        products = prod_q.order_by(Product.sku.asc()).all()
        prod_by_sku = {p.sku.strip().upper(): p for p in products if p.sku}
        known_skus = {p.sku.strip().upper(): p.sku for p in products if p.sku}
        name_to_sku = {p.name.strip().upper(): p.sku for p in products if p.name and p.sku}

        wh_q = db.query(Warehouse)
        if company_id:
            wh_q = wh_q.filter(Warehouse.company_id == company_id)
        warehouses = wh_q.order_by(Warehouse.id.asc()).all()
        hub_q = db.query(StateHub)
        if company_id:
            hub_q = hub_q.filter(StateHub.company_id == company_id)
        hubs = hub_q.order_by(StateHub.id.asc()).all()
        hub_map = {h.id: h for h in hubs}
        wh_by_code = {(w.code or "").strip().upper(): w for w in warehouses if w.code}

        search_val = search.strip().lower() if isinstance(search, str) and search.strip() else None

        # Detail rows: [hub_label, fc_code, wh_name, msku, sku, prod_name, brand, hsn, gst_tax, disp, qty, rate, value, source]
        detail_rows: List[List[Any]] = []
        # Summary per (hub_label, fc_code): {"wh_name", "source", "skus", "qty", "val"}
        fc_summary_map: Dict[Tuple[str, str], Dict[str, Any]] = {}

        def _hub_label_for_wh(wh: Optional[Warehouse], code: str) -> str:
            if wh and wh.hub_id and wh.hub_id in hub_map:
                h = hub_map[wh.hub_id]
                if h.hub_code == "CHD":
                    return "CHD Offline (Physical)"
                if h.hub_code == "CHANDIGARH":
                    return "Chandigarh FC"
                return h.state or h.hub_code
            return "Other / Unmapped FC"

        def _ensure_fc(hub_lbl: str, code: str, wh_name: str, src: str):
            k = (hub_lbl, code)
            if k not in fc_summary_map:
                fc_summary_map[k] = {"wh_name": wh_name, "source": src, "skus": set(), "qty": 0, "val": 0.0}
            return fc_summary_map[k]

        # 1. Non-FC Physical Godowns (CHD-24/9, CHD - 150, CHD - 185), strictly excluding virtual VSHB
        offline_whs = [
            w for w in warehouses
            if (w.code or "").strip().upper() != "VSHB"
            and str(getattr(w.warehouse_type, "value", w.warehouse_type) or "").upper() != "FULFILLMENT_CENTER"
        ]
        offline_ids = [w.id for w in offline_whs]
        offline_stock = SeriesReportService._compute_db_inventory_as_of(db, company_id, offline_ids, date_to)
        for w in offline_whs:
            hl = _hub_label_for_wh(w, w.code)
            fcs = _ensure_fc(hl, w.code, w.name, f"ERP DB ({target_date.strftime('%d/%m/%Y')})")
            for p in products:
                q = int(offline_stock.get((w.id, p.id), 0) or 0)
                if q == 0:
                    continue
                if search_val and search_val not in p.sku.lower() and search_val not in (p.name or "").lower():
                    continue
                rate = float(p.item_rate or 0.0)
                val = round(q * rate, 2)
                gst_r = float(p.default_gst_rate or 18.0)
                gst_s = f"GST {int(gst_r) if gst_r.is_integer() else gst_r}%"
                fcs["skus"].add(p.sku)
                fcs["qty"] += q
                fcs["val"] += val
                detail_rows.append([
                    hl, w.code, w.name, p.sku, p.sku, p.name,
                    getattr(p, "brand", None) or "(NIL)", p.hsn or "", gst_s,
                    "PHYSICAL", q, round(rate, 2), val, f"ERP DB ({target_date.strftime('%d/%m/%Y')})",
                ])

        # 2. All Amazon FCs (including KWZ2, excluding VSHB virtual stock)
        fc_whs = [
            w for w in warehouses
            if str(getattr(w.warehouse_type, "value", w.warehouse_type) or "").upper() == "FULFILLMENT_CENTER"
        ]
        ledger_parsed = False
        ledger_date_used = target_date
        try:
            client = get_amazon_client(company_id=company_id, db=db) if company_id else None
            if isinstance(client, SPAPIAmazonClient):
                ledger_parsed, ledger_date_used, _, _, fc_bk = SeriesReportService._fetch_non_empty_spapi_ledger(
                    client=client,
                    desired_date=target_date,
                    today_ist=today_ist,
                    chd_wh_codes={"VSHB"},
                    known_skus=known_skus,
                    name_to_sku=name_to_sku,
                    prod_by_sku=prod_by_sku,
                    warehouses=warehouses,
                    hub_map=hub_map,
                    amazon_service_cls=AmazonService,
                    search=search,
                    allow_create=True,
                )
                if ledger_parsed:
                    src_lbl = f"Amazon SP-API Ledger ({ledger_date_used.strftime('%d/%m/%Y')})"
                    for w in fc_whs:
                        _ensure_fc(_hub_label_for_wh(w, w.code), w.code, w.name, src_lbl)
                    for row in fc_bk:
                        loc, raw_msku, erp_sku, prod_name, disp, q, rate, val = row
                        w_obj = wh_by_code.get(loc)
                        hl = _hub_label_for_wh(w_obj, loc)
                        w_name = w_obj.name if w_obj else loc
                        p_obj = prod_by_sku.get((erp_sku or "").strip().upper())
                        brand = (getattr(p_obj, "brand", None) or "(NIL)") if p_obj else "(RATE MISSING)"
                        hsn = (p_obj.hsn or "") if p_obj else ""
                        gst_r = float(p_obj.default_gst_rate or 18.0) if p_obj else 18.0
                        gst_s = f"GST {int(gst_r) if gst_r.is_integer() else gst_r}%"
                        fcs = _ensure_fc(hl, loc, w_name, src_lbl)
                        fcs["skus"].add(erp_sku)
                        fcs["qty"] += int(q)
                        fcs["val"] += float(val)
                        detail_rows.append([
                            hl, loc, w_name, raw_msku, erp_sku, prod_name, brand,
                            hsn, gst_s, disp, int(q), float(rate), float(val), src_lbl,
                        ])
        except Exception as e:
            logger.warning(f"State Hub & FC CS SP-API fetch failed: {e}")

        if not ledger_parsed:
            fc_ids = [w.id for w in fc_whs]
            fc_stock = SeriesReportService._compute_db_inventory_as_of(db, company_id, fc_ids, date_to)
            src_lbl = f"ERP DB Fallback ({target_date.strftime('%d/%m/%Y')})"
            for w in fc_whs:
                hl = _hub_label_for_wh(w, w.code)
                fcs = _ensure_fc(hl, w.code, w.name, src_lbl)
                for p in products:
                    q = int(fc_stock.get((w.id, p.id), 0) or 0)
                    if q == 0:
                        continue
                    if search_val and search_val not in p.sku.lower() and search_val not in (p.name or "").lower():
                        continue
                    rate = float(p.item_rate or 0.0)
                    val = round(q * rate, 2)
                    gst_r = float(p.default_gst_rate or 18.0)
                    gst_s = f"GST {int(gst_r) if gst_r.is_integer() else gst_r}%"
                    fcs["skus"].add(p.sku)
                    fcs["qty"] += q
                    fcs["val"] += val
                    detail_rows.append([
                        hl, w.code, w.name, p.sku, p.sku, p.name,
                        getattr(p, "brand", None) or "(NIL)", p.hsn or "", gst_s,
                        "DB_FC", q, round(rate, 2), val, src_lbl,
                    ])

        # Build State Hub Summary + FC Summary + Per-Hub tabs
        hub_agg: Dict[str, Dict[str, Any]] = {}
        fc_summary_rows: List[List[Any]] = []
        for (hl, code), info in sorted(fc_summary_map.items()):
            fc_summary_rows.append([
                hl, code, info["wh_name"], info["source"],
                len(info["skus"]), info["qty"], round(info["val"], 2),
            ])
            ha = hub_agg.setdefault(hl, {"fcs": [], "skus": set(), "qty": 0, "val": 0.0})
            ha["fcs"].append(code)
            ha["skus"].update(info["skus"])
            ha["qty"] += info["qty"]
            ha["val"] += info["val"]

        state_hub_rows: List[List[Any]] = []
        for hl in sorted(hub_agg.keys()):
            ha = hub_agg[hl]
            state_hub_rows.append([
                hl, ", ".join(ha["fcs"]), len(ha["skus"]), ha["qty"], round(ha["val"], 2),
            ])
        tot_qty = sum(r[3] for r in state_hub_rows)
        tot_val = round(sum(r[4] for r in state_hub_rows), 2)
        tot_skus = len({r[4] for r in detail_rows})
        state_hub_rows.append(["GRAND TOTAL", f"As of {target_date.strftime('%d/%m/%Y')}", tot_skus, tot_qty, tot_val])
        fc_summary_rows.append(["GRAND TOTAL", "", f"As of {target_date.strftime('%d/%m/%Y')}", "", tot_skus, tot_qty, tot_val])

        detail_headers = [
            "State Hub", "FC / Warehouse", "Warehouse Name", "Amazon MSKU", "ERP SKU",
            "Product Name", "Brand", "HSN", "GST Tax", "Disposition",
            "Closing Qty", "Pur Rate", "Closing Value", "Data Source",
        ]
        detail_rows_sorted = sorted(detail_rows, key=lambda r: (r[0], r[1], r[4]))
        detail_with_total = detail_rows_sorted + [[
            "GRAND TOTAL", "", "", "", "", "", "", "", "", "", tot_qty, "", tot_val, "",
        ]]

        as_of_tag = target_date.strftime("%Y%m%d")
        ts_str = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        filename_base = f"StateHub_FC_Closing_Stock_{as_of_tag}_{ts_str}"

        if file_format.lower() == "csv":
            out = io.StringIO()
            writer = csv.writer(out)
            writer.writerow(detail_headers)
            _write_csv_rows(writer, detail_with_total, {12, 13})
            content = out.getvalue()
            filename = f"{filename_base}.csv"
            filepath = os.path.join(REPORTS_DIR, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)
            if company_id:
                db.add(ReportHistory(
                    company_id=company_id, report_type="State Hub & FC Closing Stock",
                    file_path=filepath, download_link=f"/api/reports/download/{filename}",
                ))
                db.commit()
            return content, filename, "text/csv", len(detail_rows_sorted)

        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

        wb = openpyxl.Workbook()
        # Remove default sheet after creating structured sheets via _append_extra_sheets
        default_ws = wb.active
        header_fill = PatternFill(start_color="F0F0F0", end_color="F0F0F0", fill_type="solid")
        header_font = Font(name="Calibri", size=10, bold=True, color="0F172A")
        thin_border = Border(
            left=Side(style="thin", color="E2E8F0"), right=Side(style="thin", color="E2E8F0"),
            top=Side(style="thin", color="E2E8F0"), bottom=Side(style="thin", color="E2E8F0"),
        )
        grand_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")

        sheets_to_write: List[Tuple[str, List[str], List[List[Any]], set]] = [
            ("State Hub Summary", ["State Hub", "Warehouses / FCs", "Unique SKUs", "Closing Qty", "Closing Value (Pur Rate)"], state_hub_rows, {3, 4, 5}),
            ("FC Summary", ["State Hub", "FC / Warehouse", "Warehouse Name", "Data Source", "Unique SKUs", "Closing Qty", "Closing Value (Pur Rate)"], fc_summary_rows, {5, 6, 7}),
            ("All Hub & FC Details", detail_headers, detail_with_total, {11, 12, 13}),
        ]

        # Per-State-Hub individual sheets
        rows_by_hub: Dict[str, List[List[Any]]] = {}
        for r in detail_rows_sorted:
            rows_by_hub.setdefault(r[0], []).append(r)
        for hl in sorted(hub_agg.keys()):
            hrows = rows_by_hub.get(hl, [])
            hq = sum(r[10] for r in hrows)
            hv = round(sum(r[12] for r in hrows), 2)
            hrows_tot = hrows + [["GRAND TOTAL", "", "", "", "", "", "", "", "", "", hq, "", hv, ""]]
            short_title = f"Hub - {hl}"[:31].replace("/", "-").replace("\\", "-").replace("*", "").replace("?", "").replace("[", "").replace("]", "")
            sheets_to_write.append((short_title, detail_headers, hrows_tot, {11, 12, 13}))

        _append_extra_sheets(wb, sheets_to_write, header_fill, header_font, thin_border, grand_fill)
        wb.remove(default_ws)

        stream = io.BytesIO()
        wb.save(stream)
        excel_bytes = stream.getvalue()
        filename = f"{filename_base}.xlsx"
        filepath = os.path.join(REPORTS_DIR, filename)
        with open(filepath, "wb") as f:
            f.write(excel_bytes)
        if company_id:
            db.add(ReportHistory(
                company_id=company_id, report_type="State Hub & FC Closing Stock",
                file_path=filepath, download_link=f"/api/reports/download/{filename}",
            ))
            db.commit()
        return (
            excel_bytes, filename,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            len(detail_rows_sorted),
        )

    @staticmethod
    def _export_sales_return_dataset(
        db: Session,
        company_id: Optional[int],
        data_rows: List[List[Any]],
        title_str: str,
        filename_base: str,
        sheet_title: str = "Sales_Returns",
        report_type_label: str = "Sales Returns",
        file_format: str = "excel"
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Shared exporter converting 35-column sales return data rows into CSV or styled Excel (.xlsx).
        Matches exact layout of SALE RETURN FORMAT.xlsx.
        """
        num_cols = len(ACCOUNTANT_SALES_RETURN_COLUMNS)
        sales_return_net_amount_cols = {22}
        sales_return_amount_cols = {12, 15, 16, 21, 22, 24, 25, 26}
        if file_format.lower() == "csv":
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow([""] * num_cols)
            writer.writerow([title_str] * num_cols)
            writer.writerow(ACCOUNTANT_SALES_RETURN_COLUMNS)
            _write_csv_rows(writer, data_rows, sales_return_amount_cols, sales_return_net_amount_cols)
            content = output.getvalue()
            filename = f"{filename_base}.csv"
            media_type = "text/csv"
            filepath = os.path.join(REPORTS_DIR, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)
            if company_id:
                rep_hist = ReportHistory(
                    company_id=company_id,
                    report_type=report_type_label,
                    file_path=filepath,
                    download_link=f"/api/reports/download/{filename}"
                )
                db.add(rep_hist)
                db.commit()
            return content, filename, media_type, len(data_rows)

        # Excel (.xlsx) formatting matching SALE RETURN FORMAT.xlsx
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        from openpyxl.utils import get_column_letter
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = sheet_title[:31]

        # Row 1: empty row
        ws.append([""] * num_cols)

        # Row 2: Title row
        ws.append([title_str] * num_cols)
        ws.row_dimensions[2].height = 20
        title_font = Font(name="Tahoma", size=10, bold=False, color="000000")
        for c in range(1, num_cols + 1):
            cell = ws.cell(row=2, column=c)
            cell.font = title_font

        # Row 3: Header Row (Courier New 8pt bold, fill #F0F0F0)
        ws.append(ACCOUNTANT_SALES_RETURN_COLUMNS)
        ws.row_dimensions[3].height = 22
        header_fill = PatternFill(start_color="FFF0F0F0", end_color="FFF0F0F0", fill_type="solid")
        header_font = Font(name="Courier New", size=8, bold=True, color="000000")
        thin_border = Border(
            left=Side(style="thin", color="D1D5DB"),
            right=Side(style="thin", color="D1D5DB"),
            top=Side(style="thin", color="D1D5DB"),
            bottom=Side(style="thin", color="D1D5DB")
        )
        for c in range(1, num_cols + 1):
            cell = ws.cell(row=3, column=c)
            cell.fill = header_fill
            cell.font = header_font
            cell.border = thin_border
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        # Styles for data, subtotals, and grand totals
        data_font = Font(name="Tahoma", size=10, color="000000")
        subtotal_font = Font(name="Tahoma", size=10, bold=True, color="0000FF")
        subtotal_fill = PatternFill(start_color="FFDEFEF0", end_color="FFDEFEF0", fill_type="solid")
        grand_font = Font(name="Tahoma", size=10, bold=True, color="FFFFFF00")
        grand_fill = PatternFill(start_color="FF0000FF", end_color="FF0000FF", fill_type="solid")

        col_widths = {c: len(str(ACCOUNTANT_SALES_RETURN_COLUMNS[c-1])) for c in range(1, num_cols + 1)}
        current_row_idx = 4

        for r in data_rows:
            ws.append(r)
            is_subtotal = (len(r) > 1 and str(r[1]).strip() == "BILL NO. WISE TOTALS")
            is_grand = (len(r) > 1 and str(r[1]).strip() == "GRAND TOTALS")

            for c_idx in range(1, min(len(r) + 1, num_cols + 1)):
                cell = ws.cell(row=current_row_idx, column=c_idx)
                cell.border = thin_border

                if is_grand:
                    cell.font = grand_font
                    cell.fill = grand_fill
                elif is_subtotal:
                    cell.font = subtotal_font
                    cell.fill = subtotal_fill
                else:
                    cell.font = data_font

                # Numeric right-alignment: Col 12, 14, 15, 16, 21, 22, 24, 25, 26
                if c_idx in (12, 14, 15, 16, 21, 22, 24, 25, 26):
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    cell.alignment = Alignment(horizontal="left", vertical="center")

                if c_idx in sales_return_net_amount_cols:
                    _format_excel_cell(cell, is_net_amount=True)
                elif c_idx in sales_return_amount_cols:
                    _format_excel_cell(cell, is_amount=True)
                elif c_idx == 14:
                    _format_excel_cell(cell, is_qty=True)

                val_len = len(str(r[c_idx-1] or ""))
                if val_len > col_widths.get(c_idx, 0):
                    col_widths[c_idx] = val_len

            current_row_idx += 1

        for col_idx, width in col_widths.items():
            col_letter = get_column_letter(col_idx)
            ws.column_dimensions[col_letter].width = min(max(width + 3, 10), 55)

        ws.freeze_panes = "A4"

        out = io.BytesIO()
        wb.save(out)
        out.seek(0)
        content_bytes = out.getvalue()
        filename = f"{filename_base}.xlsx"

        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filepath = os.path.join(REPORTS_DIR, filename)
        with open(filepath, "wb") as f:
            f.write(content_bytes)
        if company_id:
            rep_hist = ReportHistory(
                company_id=company_id,
                report_type=report_type_label,
                file_path=filepath,
                download_link=f"/api/reports/download/{filename}"
            )
            db.add(rep_hist)
            db.commit()
        return content_bytes, filename, media_type, len(data_rows)

    @staticmethod
    def generate_accountant_sales_returns_report(
        db: Session,
        company_id: Optional[int] = None,
        date_from: Optional[Union[date, str]] = None,
        date_to: Optional[Union[date, str]] = None,
        returns_filter: str = "all",
        file_format: str = "excel",
        warehouse_ids: Optional[Union[str, List[int]]] = None,
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Generates the unified 35-column Sales Return Register for Accountant matching SALE RETURN FORMAT.xlsx.
        Combines POS Billing Returns (SR-xx) and Amazon Returns (GGSR-xx) with BILL NO. WISE TOTALS and GRAND TOTALS.
        Works seamlessly for JSPL (Company 3) and BKR (Company 2).
        """
        date_from = parse_date_param(date_from)
        date_to = parse_date_param(date_to)
        d_from_str = date_from.strftime("%d/%m/%Y") if date_from else "01/10/2026"
        d_to_str = date_to.strftime("%d/%m/%Y") if date_to else datetime.utcnow().strftime("%d/%m/%Y")
        title_str = f"SALE REPORT FOR ACCOUNTANT From {d_from_str} to {d_to_str}"

        # State GST code mapping
        STATE_CODES = {
            "JAMMU AND KASHMIR": ("Jammu and Kashmir", "01"),
            "HIMACHAL PRADESH": ("Himachal Pradesh", "02"),
            "PUNJAB": ("Punjab", "03"),
            "CHANDIGARH": ("Chandigarh", "04"),
            "UTTARAKHAND": ("Uttarakhand", "05"),
            "HARYANA": ("Haryana", "06"),
            "DELHI": ("Delhi", "07"),
            "RAJASTHAN": ("Rajasthan", "08"),
            "UTTAR PRADESH": ("Uttar Pradesh", "09"),
            "BIHAR": ("Bihar", "10"),
            "SIKKIM": ("Sikkim", "11"),
            "ARUNACHAL PRADESH": ("Arunachal Pradesh", "12"),
            "NAGALAND": ("Nagaland", "13"),
            "MANIPUR": ("Manipur", "14"),
            "MIZORAM": ("Mizoram", "15"),
            "TRIPURA": ("Tripura", "16"),
            "MEGHALAYA": ("Meghalaya", "17"),
            "ASSAM": ("Assam", "18"),
            "WEST BENGAL": ("West Bengal", "19"),
            "JHARKHAND": ("Jharkhand", "20"),
            "ODISHA": ("Odisha", "21"),
            "CHHATTISGARH": ("Chhattisgarh", "22"),
            "MADHYA PRADESH": ("Madhya Pradesh", "23"),
            "GUJARAT": ("Gujarat", "24"),
            "DADRA AND NAGAR HAVELI AND DAMAN AND DIU": ("Dadra and Nagar Haveli", "26"),
            "MAHARASHTRA": ("Maharashtra", "27"),
            "ANDHRA PRADESH": ("Andhra Pradesh", "28"),
            "KARNATAKA": ("Karnataka", "29"),
            "GOA": ("Goa", "30"),
            "LAKSHADWEEP": ("Lakshadweep", "31"),
            "KERALA": ("Kerala", "32"),
            "TAMIL NADU": ("Tamil Nadu", "33"),
            "PUDUCHERRY": ("Puducherry", "34"),
            "ANDAMAN AND NICOBAR ISLANDS": ("Andaman and Nicobar Island", "35"),
            "ANDAMAN AND NICOBAR ISLAND": ("Andaman and Nicobar Island", "35"),
            "TELANGANA": ("Telangana", "36"),
            "LADAKH": ("Ladakh", "38"),
        }

        def get_state_info(raw_state: Optional[str]) -> Tuple[str, str]:
            if not raw_state:
                return "Chandigarh", "04"
            clean = raw_state.strip().upper()
            if clean in STATE_CODES:
                return STATE_CODES[clean]
            for k, (sname, scode) in STATE_CODES.items():
                if k in clean or clean in k:
                    return sname, scode
            return raw_state.strip().title(), "00"

        # Pre-cache catalog products
        all_prods = db.query(Product).all()
        prod_map = {p.sku.upper(): p for p in all_prods if p.sku}

        data_rows: List[List[Any]] = []
        sno = 0
        grand_tax = 0.0
        grand_qty = 0
        grand_gross = 0.0
        grand_net = 0.0

        include_pos = returns_filter in ("all", "pos", "billing", "sr", "offline", "website")
        include_amazon = returns_filter in ("all", "amazon", "ggsr")
        is_wh_subset, sel_wh_ids, sel_wh_codes = SeriesReportService._parse_warehouse_filter(
            db, company_id, warehouse_ids
        )
        sel_wh_id_set = set(sel_wh_ids)
        allowed_ret_refs = set()
        if is_wh_subset:
            ref_q = db.query(InventoryMovement.reference_id).filter(
                InventoryMovement.warehouse_id.in_(sel_wh_ids),
                InventoryMovement.reference_id.isnot(None),
            )
            if company_id:
                ref_q = ref_q.filter(InventoryMovement.company_id == company_id)
            allowed_ret_refs = {str(r[0]).strip().upper() for r in ref_q.distinct().all() if r[0]}

        # 1. POS & WEBSITE (HALTE) SALES RETURNS (Confirmed only, SR series: SR-20+)
        if include_pos:
            from app.models.schema import HalteWebsiteOrder
            pos_q = db.query(SalesReturn).filter(
                SalesReturn.status == "Completed",
                ~SalesReturn.return_type.ilike("%AMAZON%"),
                ~SalesReturn.return_type.ilike("%GGSR%"),
            )
            if returns_filter == "website":
                pos_q = pos_q.filter(or_(SalesReturn.return_type.ilike("%WEBSITE%"), SalesReturn.return_type.ilike("%HALTE%")))
            elif returns_filter == "offline":
                pos_q = pos_q.filter(SalesReturn.return_type == "OFFLINE")
            if company_id:
                pos_q = pos_q.filter(SalesReturn.company_id == company_id)
            if date_from:
                pos_q = pos_q.filter(func.coalesce(SalesReturn.return_date, SalesReturn.created_at) >= datetime.combine(date_from, datetime.min.time()))
            if date_to:
                pos_q = pos_q.filter(func.coalesce(SalesReturn.return_date, SalesReturn.created_at) <= datetime.combine(date_to, datetime.max.time()))

            pos_q = pos_q.options(
                selectinload(SalesReturn.items).selectinload(SalesReturnItem.product),
                selectinload(SalesReturn.sale)
            )
            pos_returns = pos_q.order_by(func.coalesce(SalesReturn.return_date, SalesReturn.created_at).asc(), SalesReturn.id.asc()).all()
            if is_wh_subset:
                pos_returns = [
                    r for r in pos_returns
                    if ((r.return_number or "").strip().upper() in allowed_ret_refs)
                    or (r.sale and (
                        ((r.sale.invoice_number or "").strip().upper() in allowed_ret_refs)
                        or ((r.sale.bill_number or "").strip().upper() in allowed_ret_refs)
                    ))
                ]

            for ret in pos_returns:
                items = ret.items or []
                if not items:
                    continue

                bill_no = ret.return_number or f"SR-{ret.id}"
                r_date = ret.return_date or ret.created_at
                bill_date = r_date.strftime("%d/%m/%Y") if r_date else ""
                party_name = (ret.customer_name or (ret.sale.customer_name if ret.sale else None) or "Retail Customer A/C").ljust(70)
                original_bill = (
                    (ret.sale.invoice_number or ret.sale.bill_number)
                    if ret.sale and (ret.sale.invoice_number or ret.sale.bill_number)
                    else (f"JGST-{ret.sale_id}" if ret.sale_id else "")
                )

                # State & Website metadata enrichment when no linked Sale row
                sale_state = ret.sale.customer_state if (ret.sale and ret.sale.customer_state) else "Chandigarh"
                cust_mobile = (ret.sale.customer_mobile or ret.sale.customer_phone) if ret.sale else None
                order_no_val = " "
                if not ret.sale and ("WEBSITE" in (ret.return_type or "").upper() or "HALTE" in (ret.return_type or "").upper()) and ret.customer_name:
                    cname_clean = ret.customer_name.strip()
                    first_sku = (items[0].sku_snapshot or "").strip().upper()
                    h_candidates = db.query(HalteWebsiteOrder).filter(
                        func.lower(func.trim(HalteWebsiteOrder.customer_name)) == cname_clean.lower()
                    ).order_by(HalteWebsiteOrder.order_time.desc()).all()
                    matched_ho = None
                    for hc in h_candidates:
                        ho_skus = {str(it.get("sku", "")).strip().upper() for it in (hc.items or [])}
                        if first_sku and first_sku in ho_skus:
                            matched_ho = hc
                            break
                    if not matched_ho and len(h_candidates) == 1:
                        matched_ho = h_candidates[0]
                    if matched_ho:
                        order_no_val = f"HN-{matched_ho.order_id}"
                        if not cust_mobile and matched_ho.customer_phone:
                            cust_mobile = matched_ho.customer_phone
                        if matched_ho.ship_state:
                            cand_state, cand_code = get_state_info(matched_ho.ship_state)
                            if cand_code != "00":
                                sale_state = cand_state
                        if not original_bill:
                            original_bill = f"HALTE-{matched_ho.order_id}"

                gst_state_name, gst_state_code = get_state_info(sale_state)
                gst_no = (
                    ret.sale.customer_gstin
                    if (ret.sale and (ret.sale.invoice_type or "B2C").strip().upper() == "B2B" and ret.sale.customer_gstin)
                    else ""
                ) or " "

                b_tax = 0.0
                b_qty = 0
                b_gross = 0.0
                b_net = 0.0

                for it in items:
                    sno += 1
                    item_code = it.sku_snapshot or ""
                    prod = prod_map.get(item_code.upper())
                    item_name = it.product_name_snapshot or (prod.name if prod else item_code)
                    pack_size = it.unit_snapshot or (prod.unit if prod else "PCS")
                    qty = it.returned_quantity or 1
                    rate_unit = float(it.unit_price or 0.0)
                    gross_amt = round(qty * rate_unit, 2)
                    gst_rate = float(it.tax_rate or (prod.default_gst_rate if prod else 18.0) or 18.0)
                    tax_amt = round(gross_amt * (gst_rate / 100.0), 2)
                    net_amt = round(float(it.total_price or (gross_amt + tax_amt)), 2)
                    hsn_code = it.hsn_snapshot or (prod.hsn if prod else "84248200")
                    hsn_desc = prod.category if prod and prod.category else "Agricultural or horticultural"

                    # Format row in exact 35 columns
                    row = [
                        sno,                                            # 0: SNO.
                        bill_no,                                        # 1: BILL NO.
                        bill_date,                                      # 2: BILL DATE
                        item_name,                                      # 3: ITEM NAME
                        item_code,                                      # 4: ITEM CODE
                        None,                                           # 5: ADJUST/ITEM
                        party_name,                                     # 6: PARTY NAME
                        gst_no,                                         # 7: GST NO.
                        gst_state_name,                                 # 8: GST STATE NAME
                        gst_state_code,                                 # 9: GST STATE CODE
                        pack_size,                                      # 10: PACK / SIZE
                        -abs(tax_amt),                                  # 11: TAX (RS)
                        "1",                                            # 12: LOT NUMBER
                        -abs(qty),                                      # 13: TOTAL QUANTITY
                        round(rate_unit, 2),                            # 14: RATE/UNIT
                        -abs(gross_amt),                                # 15: GROSS AMOUNT
                        None,                                           # 16: CD(%)
                        None,                                           # 17: FREIGHT
                        None,                                           # 18: ADJUSTMENT
                        None,                                           # 19: ADJUST/UNIT
                        f"{gst_rate:.2f}",                              # 20: TAX (%)
                        -abs(net_amt),                                  # 21: NET AMOUNT
                        None,                                           # 22: CD VALUE
                        -abs(gross_amt),                                # 23: AMOUNT W/O TAX
                        -abs(net_amt),                                  # 24: CREDIT
                        None,                                           # 25: CASH
                        None,                                           # 26: SCHEME(RS.)
                        original_bill,                                  # 27: REMARKS-1
                        cust_mobile,                                    # 28: RCU MOBILE NO.
                        " ",                                            # 29: REMARKS-2
                        None,                                           # 30: RCU DISCOUNT CARD NO.
                        None,                                           # 31: RCU EMAIL ID
                        order_no_val,                                   # 32: ORDER NO.
                        hsn_code,                                       # 33: HSN CODE
                        hsn_desc                                        # 34: HSN DESCRIPTION
                    ]
                    data_rows.append(row)

                    b_tax += tax_amt
                    b_qty += qty
                    b_gross += gross_amt
                    b_net += net_amt

                # Subtotal row for this bill
                subtotal_row = [
                    None,                                           # 0: SNO.
                    "BILL NO. WISE TOTALS",                         # 1: BILL NO.
                    None, None, None, None, None, None, None, None, None, # 2-10
                    -round(b_tax, 2),                               # 11: TAX (RS)
                    None,                                           # 12: LOT NUMBER
                    -b_qty,                                         # 13: TOTAL QUANTITY
                    None,                                           # 14: RATE/UNIT
                    -round(b_gross, 2),                             # 15: GROSS AMOUNT
                    None, None, None, None, None,                   # 16-20
                    -round(b_net, 2),                               # 21: NET AMOUNT
                    None,                                           # 22: CD VALUE
                    -round(b_gross, 2),                             # 23: AMOUNT W/O TAX
                    -round(b_net, 2),                               # 24: CREDIT
                    None, None, None, None, None, None, None, None, None, None # 25-34
                ]
                data_rows.append(subtotal_row)

                grand_tax += b_tax
                grand_qty += b_qty
                grand_gross += b_gross
                grand_net += b_net

        # 2. AMAZON RETURNS (GGSR series is exclusively for VSHB, IN, KWZ)
        if include_amazon:
            dt_from = datetime.combine(date_from, datetime.min.time()) if date_from else None
            dt_to = datetime.combine(date_to, datetime.max.time()) if date_to else None

            def _in_range(dt_val: Optional[datetime]) -> bool:
                if not dt_val:
                    return not (dt_from or dt_to)
                if dt_from and dt_val < dt_from:
                    return False
                if dt_to and dt_val > dt_to:
                    return False
                return True

            ggsr_prefix_re = re.compile(r'^(?:VSHB|IN|KWZ)[A-Z0-9]*-', re.IGNORECASE)
            wh_code_by_id = {
                w.id: (w.code or "").strip().upper()
                for w in db.query(Warehouse.id, Warehouse.code).all()
            }

            def _is_ggsr_eligible(inv_no: Optional[str], wh_id: Optional[int] = None, net_type: Any = None, r_dt: Optional[datetime] = None) -> bool:
                if inv_no and str(inv_no).strip():
                    if company_id in (None, 3):
                        return bool(ggsr_prefix_re.match(str(inv_no).strip()))
                    return True
                # For BKR (company_id=2), allow any manual/Order-Excel/MTR return across dates;
                # for JSPL (company_id=3), only include un-invoiced (Pending MTR) Dec+ returns for VSHB/IN/KWZ.
                if company_id == 2:
                    return True
                if not r_dt or r_dt < datetime(2026, 12, 1):
                    return False
                wh_c = wh_code_by_id.get(wh_id, "")
                net_str = (getattr(net_type, "value", str(net_type or ""))).upper()
                if company_id in (None, 3):
                    return wh_c in ("VSHB", "IN", "KWZ", "KWZ2") or net_str == "MFN"
                return bool(wh_id)

            # Historical returns already closed in accountant's GGSR-242..260 register (through 31/10/2026)
            HISTORICAL_GGSR_MAP = {
                "VSHB-1153": (242, datetime(2026, 10, 30)),
                "VSHB-1193": (243, datetime(2026, 10, 30)),
                "VSHB-1186": (244, datetime(2026, 10, 30)),
                "VSHB-1203": (245, datetime(2026, 10, 30)),
                "VSHB-1216": (246, datetime(2026, 10, 30)),
                "IN-523":    (247, datetime(2026, 10, 30)),
                "IN-480":    (248, datetime(2026, 10, 30)),
                "IN-234":    (249, datetime(2026, 10, 30)),
                "KWZ2-21":   (250, datetime(2026, 10, 31)),
                "VSHB-1234": (251, datetime(2026, 10, 31)),
                "IN-430":    (252, datetime(2026, 10, 31)),
                "VSHB-1251": (253, datetime(2026, 10, 31)),
                "VSHB-1215": (254, datetime(2026, 10, 31)),
                "VSHB-1254": (255, datetime(2026, 10, 31)),
                "VSHB-1247": (256, datetime(2026, 10, 31)),
                "VSHB-1294": (257, datetime(2026, 10, 31)),
                "VSHB-1283": (258, datetime(2026, 10, 31)),
                "VSHB-1200": (259, datetime(2026, 10, 31)),
                "IN-315":    (260, datetime(2026, 10, 31)),
            }

            # Pre-load AmazonReturn entries to cross-reference inspection dates/notes and catch returns not yet in MTR
            ar_q = db.query(AmazonReturn)
            if company_id:
                ar_q = ar_q.filter(AmazonReturn.company_id == company_id)
            all_ar_rows = ar_q.order_by(AmazonReturn.id.asc()).all()
            ar_by_order_sku: Dict[Tuple[str, str], List[AmazonReturn]] = {}
            for ar in all_ar_rows:
                key = ((ar.amazon_order_id or "").strip(), (ar.sku or "").strip().upper())
                ar_by_order_sku.setdefault(key, []).append(ar)

            # Query returned allocations (MTR Refund rows + Dec Pending-MTR returns)
            mtr_reconciled_months = SeriesReportService._get_mtr_reconciled_months(db, company_id)
            amz_q = db.query(AmazonLiveAllocation).filter(
                AmazonLiveAllocation.status == AllocationStatus.RETURNED
            )
            if company_id:
                amz_q = amz_q.filter(AmazonLiveAllocation.company_id == company_id)
            all_returned_allocs = amz_q.order_by(AmazonLiveAllocation.id.asc()).all()

            raw_entries = []
            consumed_ar_ids = set()
            returned_qty_by_key: Dict[Tuple[str, str], int] = {}

            for alloc in all_returned_allocs:
                inv_clean = (alloc.invoice_number or "").strip()
                o_key = (alloc.order_id or "").strip()
                s_key = (alloc.sku or "").strip().upper()
                linked_ars = ar_by_order_sku.get((o_key, s_key), [])
                matched_ar = None
                for cand in linked_ars:
                    if cand.id not in consumed_ar_ids:
                        matched_ar = cand
                        break

                hist_info = HISTORICAL_GGSR_MAP.get(inv_clean.upper()) if inv_clean else None
                primary_dt = alloc.shipment_date or alloc.invoice_date or alloc.updated_at or alloc.created_at or alloc.order_date
                insp_dt = matched_ar.inspected_at if matched_ar else None

                if hist_info:
                    canonical_dt = hist_info[1]
                elif primary_dt and primary_dt < datetime(2026, 10, 1) and insp_dt and insp_dt < datetime(2026, 11, 1):
                    canonical_dt = insp_dt
                else:
                    canonical_dt = primary_dt

                if not _is_ggsr_eligible(inv_clean, alloc.warehouse_id, alloc.amazon_network_at_allocation, canonical_dt):
                    continue
                if is_wh_subset and not SeriesReportService._matches_wh_alloc(alloc.warehouse_id, inv_clean, sel_wh_id_set, sel_wh_codes):
                    continue

                returned_qty_by_key[(o_key, s_key)] = returned_qty_by_key.get((o_key, s_key), 0) + abs(int(alloc.allocated_qty or alloc.reconciled_qty or 1))

                if matched_ar:
                    consumed_ar_ids.add(matched_ar.id)

                if not canonical_dt:
                    continue

                notes = (matched_ar.inspection_notes or "").strip() if matched_ar and matched_ar.inspection_notes else " "
                raw_entries.append({
                    "r_dt": canonical_dt,
                    "sort_id": alloc.id,
                    "order_id": alloc.order_id,
                    "sku": alloc.sku,
                    "invoice_number": inv_clean or f"AMZ-{o_key}",
                    "state_name": alloc.state_name or "Haryana",
                    "customer_gstin": alloc.customer_gstin,
                    "qty": abs(int(alloc.allocated_qty or alloc.reconciled_qty or 1)),
                    "net_amt": abs(float(alloc.net_amount or 0.0)) if alloc.net_amount is not None else 0.0,
                    "gross_amt": abs(float(alloc.gross_amount or 0.0)) if alloc.gross_amount is not None else 0.0,
                    "tax_amt": abs(float(alloc.tax_amount or 0.0)) if alloc.tax_amount is not None else 0.0,
                    "hsn_code": alloc.hsn_code,
                    "notes": notes or " ",
                })

            # Also include AmazonReturn records that have not yet been marked RETURNED via MTR upload
            unmatched_ars = [ar for ar in all_ar_rows if ar.id not in consumed_ar_ids]
            shipped_by_order_sku: Dict[Tuple[str, str], AmazonLiveAllocation] = {}
            shipped_by_order: Dict[str, AmazonLiveAllocation] = {}
            if unmatched_ars:
                unmatched_orders = list({(ar.amazon_order_id or "").strip() for ar in unmatched_ars if ar.amazon_order_id})
                if unmatched_orders:
                    ship_q = db.query(AmazonLiveAllocation).filter(
                        AmazonLiveAllocation.order_id.in_(unmatched_orders),
                        AmazonLiveAllocation.status != AllocationStatus.CANCELLED,
                    )
                    if company_id:
                        ship_q = ship_q.filter(AmazonLiveAllocation.company_id == company_id)
                    for sa in ship_q.order_by(AmazonLiveAllocation.id.asc()).all():
                        sk = ((sa.order_id or "").strip(), (sa.sku or "").strip().upper())
                        if sk not in shipped_by_order_sku or (sa.invoice_number and not shipped_by_order_sku[sk].invoice_number) or (sa.net_amount or 0) > 0:
                            shipped_by_order_sku[sk] = sa
                        ok = (sa.order_id or "").strip()
                        if ok not in shipped_by_order or (sa.invoice_number and not shipped_by_order[ok].invoice_number):
                            shipped_by_order[ok] = sa

            # Deduplicate unmatched AmazonReturn entries per (order_id, sku) up to shipped qty (preferring Received/inspected)
            unmatched_by_key: Dict[Tuple[str, str], List[AmazonReturn]] = {}
            for ar in unmatched_ars:
                uk = ((ar.amazon_order_id or "").strip(), (ar.sku or "").strip().upper())
                unmatched_by_key.setdefault(uk, []).append(ar)

            deduped_unmatched_ars: List[AmazonReturn] = []
            for uk, ar_group in unmatched_by_key.items():
                sa_ref = shipped_by_order_sku.get(uk) or shipped_by_order.get(uk[0])
                shipped_qty = abs(int(sa_ref.allocated_qty or sa_ref.reconciled_qty or 1)) if sa_ref else len(ar_group)
                max_qty = max(0, shipped_qty - returned_qty_by_key.get(uk, 0))
                if max_qty <= 0:
                    continue
                ar_group_sorted = sorted(
                    ar_group,
                    key=lambda x: (
                        0 if x.inspected_at else 1,
                        0 if (x.return_status or "").lower() == "received" else 1,
                        -(x.id or 0)
                    )
                )
                deduped_unmatched_ars.extend(ar_group_sorted[:max_qty])

            for ar in deduped_unmatched_ars:
                o_key = (ar.amazon_order_id or "").strip()
                s_key = (ar.sku or "").strip().upper()
                sa = shipped_by_order_sku.get((o_key, s_key)) or shipped_by_order.get(o_key)

                orig_inv = sa.invoice_number.strip() if sa and sa.invoice_number else None
                if not orig_inv and ar.return_reason:
                    m_inv = re.search(r'\b([A-Z]{2,6}\d?-\d+)\b', ar.return_reason)
                    if m_inv:
                        orig_inv = m_inv.group(1).strip()

                hist_info = HISTORICAL_GGSR_MAP.get(orig_inv.upper()) if orig_inv else None
                primary_ar_dt = ar.received_at or ar.requested_at or ar.inspected_at
                if hist_info:
                    chosen_dt = hist_info[1]
                elif primary_ar_dt and primary_ar_dt < datetime(2026, 10, 1) and ar.inspected_at and ar.inspected_at < datetime(2026, 11, 1):
                    chosen_dt = ar.inspected_at
                else:
                    chosen_dt = primary_ar_dt

                # Once an official MTR is ingested for a Nov 2026+ month, only MTR Refund rows appear in GGSR
                if chosen_dt and chosen_dt >= datetime(2026, 11, 1) and (chosen_dt.year, chosen_dt.month) in mtr_reconciled_months:
                    continue

                if not _is_ggsr_eligible(
                    orig_inv,
                    sa.warehouse_id if sa else None,
                    sa.amazon_network_at_allocation if sa else None,
                    chosen_dt,
                ):
                    continue
                if is_wh_subset and not SeriesReportService._matches_wh_alloc(
                    sa.warehouse_id if sa else None, orig_inv, sel_wh_id_set, sel_wh_codes
                ):
                    continue
                if not chosen_dt:
                    continue

                raw_entries.append({
                    "r_dt": chosen_dt,
                    "sort_id": 1000000 + ar.id,
                    "order_id": ar.amazon_order_id,
                    "sku": ar.sku,
                    "invoice_number": orig_inv or f"AMZ-{o_key}",
                    "state_name": (sa.state_name if sa and sa.state_name else "Haryana"),
                    "customer_gstin": sa.customer_gstin if sa else None,
                    "qty": abs(int(ar.quantity or 1)),
                    "net_amt": abs(float(sa.net_amount or 0.0)) if sa and sa.net_amount is not None else 0.0,
                    "gross_amt": abs(float(sa.gross_amount or 0.0)) if sa and sa.gross_amount is not None else 0.0,
                    "tax_amt": abs(float(sa.tax_amount or 0.0)) if sa and sa.tax_amount is not None else 0.0,
                    "hsn_code": sa.hsn_code if sa else None,
                    "notes": (ar.inspection_notes or "").strip() or " ",
                })

            # Consolidate split return rows for the same invoice/date/sku (e.g. qty 1+1 -> qty 2 on VSHB-1294 & VSHB-1314)
            grouped_map: Dict[Tuple[str, date, str], dict] = {}
            for e in raw_entries:
                gk = (e["invoice_number"].upper(), e["r_dt"].date(), (e["sku"] or "").strip().upper())
                if gk not in grouped_map:
                    grouped_map[gk] = dict(e)
                else:
                    existing = grouped_map[gk]
                    existing["qty"] += e["qty"]
                    existing["net_amt"] += e["net_amt"]
                    existing["gross_amt"] += e["gross_amt"]
                    existing["tax_amt"] += e["tax_amt"]
                    existing["sort_id"] = min(existing["sort_id"], e["sort_id"])
                    if e["notes"] and e["notes"].strip() and not (existing["notes"] or "").strip():
                        existing["notes"] = e["notes"]

            all_consolidated = list(grouped_map.values())

            # Assign permanent GGSR bill numbers chronologically:
            # - Nov 1..30, 2026 starts at GGSR-261 (GGSR-261..GGSR-299)
            # - Dec 1, 2026 onwards starts at GGSR-309 (GGSR-309+)
            nov_2026_only = sorted(
                [
                    e for e in all_consolidated
                    if e["invoice_number"].upper() not in HISTORICAL_GGSR_MAP
                    and datetime(2026, 11, 1) <= e["r_dt"] < datetime(2026, 12, 1)
                ],
                key=lambda e: (e["r_dt"], e["sort_id"])
            )
            dec_2026_onwards = sorted(
                [
                    e for e in all_consolidated
                    if e["invoice_number"].upper() not in HISTORICAL_GGSR_MAP
                    and e["r_dt"] >= datetime(2026, 12, 1)
                ],
                key=lambda e: (e["r_dt"], e["sort_id"])
            )
            pre_nov_legacy = sorted(
                [
                    e for e in all_consolidated
                    if e["invoice_number"].upper() not in HISTORICAL_GGSR_MAP
                    and e["r_dt"] < datetime(2026, 11, 1)
                ],
                key=lambda e: (e["r_dt"], e["sort_id"])
            )

            bill_no_by_inv: Dict[Tuple[str, date], int] = {}
            ggsr_counter = 260
            for e in nov_2026_only:
                inv_day_key = (e["invoice_number"].upper(), e["r_dt"].date())
                if inv_day_key not in bill_no_by_inv:
                    ggsr_counter += 1
                    bill_no_by_inv[inv_day_key] = ggsr_counter
                e["bill_num_int"] = bill_no_by_inv[inv_day_key]

            dec_counter = 308
            for e in dec_2026_onwards:
                inv_day_key = (e["invoice_number"].upper(), e["r_dt"].date())
                if inv_day_key not in bill_no_by_inv:
                    dec_counter += 1
                    bill_no_by_inv[inv_day_key] = dec_counter
                e["bill_num_int"] = bill_no_by_inv[inv_day_key]

            legacy_counter = 200
            for e in pre_nov_legacy:
                inv_day_key = (e["invoice_number"].upper(), e["r_dt"].date())
                if inv_day_key not in bill_no_by_inv:
                    legacy_counter += 1
                    bill_no_by_inv[inv_day_key] = legacy_counter
                e["bill_num_int"] = bill_no_by_inv[inv_day_key]

            for e in all_consolidated:
                hist_info = HISTORICAL_GGSR_MAP.get(e["invoice_number"].upper())
                if hist_info:
                    e["bill_num_int"] = hist_info[0]

            combined_entries = [e for e in all_consolidated if _in_range(e["r_dt"])]
            combined_entries.sort(key=lambda e: (e["r_dt"], e.get("bill_num_int", 0), e["sort_id"]))

            for idx_e, entry in enumerate(combined_entries):
                sno += 1
                bill_no = f"GGSR-{entry['bill_num_int']}"

                r_dt = entry["r_dt"]
                bill_date = r_dt.strftime("%d/%m/%Y") if r_dt else ""

                state_raw = entry["state_name"] or "Haryana"
                gst_state_name, gst_state_code = get_state_info(state_raw)
                state_abbr = (gst_state_name[:3] if len(gst_state_name) >= 3 else "HRY").upper()
                if gst_state_name.upper() == "HARYANA":
                    state_abbr = "HRY"
                elif gst_state_name.upper() == "UTTARAKHAND":
                    state_abbr = "UT"
                elif gst_state_name.upper() == "RAJASTHAN":
                    state_abbr = "RJ"
                elif gst_state_name.upper() == "TAMIL NADU":
                    state_abbr = "TN"
                elif gst_state_name.upper() == "ARUNACHAL PRADESH":
                    state_abbr = "AR"
                elif gst_state_name.upper() == "SIKKIM":
                    state_abbr = "SK"
                elif "ANDAMAN" in gst_state_name.upper():
                    state_abbr = "AN"

                party_name = f"AMAZON SELLER PORTAL CUSTOMER ({state_abbr})".ljust(70)
                original_inv = entry["invoice_number"] or ""

                item_code = entry["sku"] or ""
                prod = prod_map.get(item_code.upper())
                item_name = prod.name if prod else item_code
                pack_size = prod.unit if (prod and prod.unit) else (prod.brand if (prod and prod.brand) else "PCS")
                qty = entry["qty"] or 1

                net_amt = abs(float(entry["net_amt"] or 0.0))
                gross_amt = abs(float(entry["gross_amt"] or 0.0))
                tax_amt = abs(float(entry["tax_amt"] or 0.0))

                gst_rate = float(prod.default_gst_rate or 18.0) if prod else 18.0
                if gross_amt > 0 and tax_amt > 0:
                    calculated_rate = round((tax_amt / gross_amt) * 100)
                    if calculated_rate in (5, 12, 18, 28):
                        gst_rate = float(calculated_rate)

                if gross_amt == 0.0 and net_amt > 0.0:
                    gross_amt = round(net_amt / (1 + (gst_rate / 100.0)), 2)
                    tax_amt = round(net_amt - gross_amt, 2)
                elif net_amt == 0.0 and gross_amt > 0.0:
                    tax_amt = round(gross_amt * (gst_rate / 100.0), 2)
                    net_amt = round(gross_amt + tax_amt, 2)

                rate_unit = round(gross_amt / qty, 2) if qty > 0 else gross_amt
                hsn_code = entry["hsn_code"] or (prod.hsn if prod else "84248200")
                hsn_desc = prod.category if prod and prod.category else "Agricultural or horticultural"

                row = [
                    sno,                                            # 0: SNO.
                    bill_no,                                        # 1: BILL NO.
                    bill_date,                                      # 2: BILL DATE
                    item_name,                                      # 3: ITEM NAME
                    item_code,                                      # 4: ITEM CODE
                    None,                                           # 5: ADJUST/ITEM
                    party_name,                                     # 6: PARTY NAME
                    entry["customer_gstin"] or " ",                 # 7: GST NO.
                    gst_state_name,                                 # 8: GST STATE NAME
                    gst_state_code,                                 # 9: GST STATE CODE
                    pack_size,                                      # 10: PACK / SIZE
                    -abs(tax_amt),                                  # 11: TAX (RS)
                    "1",                                            # 12: LOT NUMBER
                    -abs(qty),                                      # 13: TOTAL QUANTITY
                    round(abs(rate_unit), 2),                       # 14: RATE/UNIT
                    -abs(gross_amt),                                # 15: GROSS AMOUNT
                    None,                                           # 16: CD(%)
                    None,                                           # 17: FREIGHT
                    None,                                           # 18: ADJUSTMENT
                    None,                                           # 19: ADJUST/UNIT
                    f"{gst_rate:.2f}",                              # 20: TAX (%)
                    -abs(net_amt),                                  # 21: NET AMOUNT
                    None,                                           # 22: CD VALUE
                    -abs(gross_amt),                                # 23: AMOUNT W/O TAX
                    -abs(net_amt),                                  # 24: CREDIT
                    None,                                           # 25: CASH
                    None,                                           # 26: SCHEME(RS.)
                    original_inv,                                   # 27: REMARKS-1
                    None,                                           # 28: RCU MOBILE NO.
                    entry["notes"],                                 # 29: REMARKS-2
                    None,                                           # 30: RCU DISCOUNT CARD NO.
                    None,                                           # 31: RCU EMAIL ID
                    entry["order_id"] or " ",                       # 32: ORDER NO.
                    hsn_code,                                       # 33: HSN CODE
                    hsn_desc                                        # 34: HSN DESCRIPTION
                ]
                data_rows.append(row)

                if idx_e == 0 or combined_entries[idx_e - 1]["bill_num_int"] != entry["bill_num_int"]:
                    b_amz_tax = 0.0
                    b_amz_qty = 0
                    b_amz_gross = 0.0
                    b_amz_net = 0.0
                b_amz_tax += tax_amt
                b_amz_qty += qty
                b_amz_gross += gross_amt
                b_amz_net += net_amt

                grand_tax += tax_amt
                grand_qty += qty
                grand_gross += gross_amt
                grand_net += net_amt

                is_last_in_bill = (idx_e == len(combined_entries) - 1) or (combined_entries[idx_e + 1]["bill_num_int"] != entry["bill_num_int"])
                if is_last_in_bill:
                    subtotal_row = [
                        None,                                           # 0: SNO.
                        "BILL NO. WISE TOTALS",                         # 1: BILL NO.
                        None, None, None, None, None, None, None, None, None, # 2-10
                        -round(b_amz_tax, 2),                           # 11: TAX (RS)
                        None,                                           # 12: LOT NUMBER
                        -b_amz_qty,                                     # 13: TOTAL QUANTITY
                        None,                                           # 14: RATE/UNIT
                        -round(b_amz_gross, 2),                         # 15: GROSS AMOUNT
                        None, None, None, None, None,                   # 16-20
                        -round(b_amz_net, 2),                           # 21: NET AMOUNT
                        None,                                           # 22: CD VALUE
                        -round(b_amz_gross, 2),                         # 23: AMOUNT W/O TAX
                        -round(b_amz_net, 2),                           # 24: CREDIT
                        None, None, None, None, None, None, None, None, None, None # 25-34
                    ]
                    data_rows.append(subtotal_row)

        # Grand Totals Row
        if sno > 0:
            grand_total_row = [
                None,                                           # 0: SNO.
                "GRAND TOTALS",                                 # 1: BILL NO.
                None, None, None, None, None, None, None, None, None, # 2-10
                -round(grand_tax, 2),                           # 11: TAX (RS)
                None,                                           # 12: LOT NUMBER
                -grand_qty,                                     # 13: TOTAL QUANTITY
                None,                                           # 14: RATE/UNIT
                -round(grand_gross, 2),                         # 15: GROSS AMOUNT
                None, None, None, None, None,                   # 16-20
                -round(grand_net, 2),                           # 21: NET AMOUNT
                None,                                           # 22: CD VALUE
                -round(grand_gross, 2),                         # 23: AMOUNT W/O TAX
                -round(grand_net, 2),                           # 24: CREDIT
                None, None, None, None, None, None, None, None, None, None # 25-34
            ]
            data_rows.append(grand_total_row)

        timestamp_str = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        comp_label = "JSPL" if company_id == 3 else ("BKR" if company_id == 2 else "All")
        if returns_filter in ("pos", "billing", "sr", "offline", "website"):
            filename_base = f"POS_Sales_Returns_{comp_label}_{timestamp_str}"
            sheet_title = "POS_Sales_Returns"
            report_type_label = f"Accountant POS Returns ({comp_label})"
        elif returns_filter in ("amazon", "ggsr"):
            filename_base = f"Amazon_Returns_{comp_label}_{timestamp_str}"
            sheet_title = "Amazon_Returns"
            report_type_label = f"Accountant Amazon Returns ({comp_label})"
        else:
            filename_base = f"Sales_Returns_{comp_label}_{timestamp_str}"
            sheet_title = "Sales_Returns"
            report_type_label = f"Accountant Sales Returns ({comp_label})"

        return SeriesReportService._export_sales_return_dataset(
            db=db,
            company_id=company_id,
            data_rows=data_rows,
            title_str=title_str,
            filename_base=filename_base,
            sheet_title=sheet_title,
            report_type_label=report_type_label,
            file_format=file_format
        )

    @staticmethod
    def generate_amazon_returns_report(
        db: Session,
        company_id: Optional[int] = None,
        date_from: Optional[Union[date, str]] = None,
        date_to: Optional[Union[date, str]] = None,
        file_format: str = "excel",
        warehouse_ids: Optional[Union[str, List[int]]] = None,
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Generates Amazon Returns in the exact 35-column format matching SALE RETURN FORMAT.xlsx.
        """
        return SeriesReportService.generate_accountant_sales_returns_report(
            db=db,
            company_id=company_id,
            date_from=date_from,
            date_to=date_to,
            returns_filter="amazon",
            file_format=file_format,
            warehouse_ids=warehouse_ids,
        )

    @staticmethod
    def generate_sales_returns_report(
        db: Session,
        company_id: Optional[int] = None,
        date_from: Optional[Union[date, str]] = None,
        date_to: Optional[Union[date, str]] = None,
        returns_filter: str = "pos",
        file_format: str = "excel",
        warehouse_ids: Optional[Union[str, List[int]]] = None,
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Generates POS & Website Sales Returns (SR series only, excluding Amazon GGSR)
        in the exact 35-column format matching SALE RETURN FORMAT.xlsx.
        """
        return SeriesReportService.generate_accountant_sales_returns_report(
            db=db,
            company_id=company_id,
            date_from=date_from,
            date_to=date_to,
            returns_filter=returns_filter or "pos",
            file_format=file_format,
            warehouse_ids=warehouse_ids,
        )

    @staticmethod
    def generate_amazon_mtr_report(
        db: Session,
        company_id: Optional[int] = None,
        warehouse_code: Optional[str] = None,
        date_from: Optional[Union[date, str]] = None,
        date_to: Optional[Union[date, str]] = None,
        file_format: str = "excel",
        warehouse_ids: Optional[Union[str, List[int]]] = None,
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Generates the Amazon Merchant Tax Report (MTR) in the official 86-column Logic ERP format.
        Matches media_1792838959189_748ab04f.xlsx and B2C & B2B JSPL OCTOBER.xlsx uploaded by user.
        Includes all invoices: Shipments, Refunds (with Credit Notes), and Cancellations.
        """
        import openpyxl
        from openpyxl.utils import get_column_letter

        date_from = parse_date_param(date_from)
        date_to = parse_date_param(date_to)
        if date_from is None:
            now_dt = datetime.utcnow()
            date_from = date(now_dt.year, now_dt.month, 1)

        wh_clean = (warehouse_code or "").strip().upper()
        is_in_series = (wh_clean in ("IN", "VSHB"))
        alloc_date_col = get_allocation_date_expr(db, is_in_series)

        # Exclude zero-qty synthetic stubs and un-invoiced S02-* replacements while capturing Shipments, Refunds, Cancels, FreeReplacements
        alloc_query = db.query(AmazonLiveAllocation).filter(
            or_(
                AmazonLiveAllocation.allocated_qty > 0,
                AmazonLiveAllocation.reconciled_qty > 0,
            ),
            or_(
                ~AmazonLiveAllocation.order_id.ilike("S02-%"),
                and_(
                    AmazonLiveAllocation.invoice_number.isnot(None),
                    AmazonLiveAllocation.invoice_number != "",
                ),
            ),
        )
        if company_id:
            alloc_query = alloc_query.filter(AmazonLiveAllocation.company_id == company_id)

        matched_wh = None
        is_wh_subset, sel_wh_ids, sel_wh_codes = SeriesReportService._parse_warehouse_filter(
            db, company_id, warehouse_ids
        )
        if is_wh_subset:
            alloc_query = alloc_query.filter(SeriesReportService._alloc_wh_clause(sel_wh_ids, sel_wh_codes))
        elif wh_clean and wh_clean not in ("ALL", "AMAZON"):
            if wh_clean == "MFN":
                alloc_query = alloc_query.filter(AmazonLiveAllocation.amazon_network_at_allocation == AmazonNetworkType.MFN)
            elif wh_clean == "AFN":
                alloc_query = alloc_query.filter(AmazonLiveAllocation.amazon_network_at_allocation == AmazonNetworkType.AFN)
            elif wh_clean == "IN":
                alloc_query = alloc_query.filter(
                    or_(
                        AmazonLiveAllocation.warehouse_id == 38,
                        AmazonLiveAllocation.invoice_number.ilike("IN-%")
                    )
                )
            else:
                wh_q = db.query(Warehouse).filter(func.upper(Warehouse.code) == wh_clean, Warehouse.status == "ACTIVE")
                if company_id:
                    wh_cand = wh_q.filter(Warehouse.company_id == company_id).first()
                    matched_wh = wh_cand if wh_cand else wh_q.first()
                else:
                    matched_wh = wh_q.first()

                if matched_wh:
                    alloc_query = alloc_query.filter(
                        or_(
                            AmazonLiveAllocation.warehouse_id == matched_wh.id,
                            AmazonLiveAllocation.invoice_number.ilike(f"{wh_clean}-%")
                        )
                    )
                else:
                    alloc_query = alloc_query.filter(AmazonLiveAllocation.invoice_number.ilike(f"{wh_clean}-%"))

        if date_from:
            alloc_query = alloc_query.filter(alloc_date_col >= datetime.combine(date_from, datetime.min.time()))
        if date_to:
            alloc_query = alloc_query.filter(alloc_date_col <= datetime.combine(date_to, datetime.max.time()))

        sort_date_col = alloc_date_col
        allocations = alloc_query.order_by(
            sort_date_col.asc(),
            AmazonLiveAllocation.invoice_number.asc(),
            AmazonLiveAllocation.id.asc()
        ).all()

        # Deduplicate while preserving split-FC shipments, multi-unit refunds, and multiple invoice cancels.
        # Drop un-invoiced SP-API stubs in MTR-reconciled months or when an MTR row already covers (order_id, sku).
        mtr_reconciled_months = SeriesReportService._get_mtr_reconciled_months(db, company_id)
        mtr_covered_os = SeriesReportService._get_mtr_covered_order_skus(
            db, company_id, [a.order_id for a in allocations if not (a.invoice_number or "").strip()]
        )
        dedup_allocs = []
        seen_mtr_keys: Dict[Tuple[str, ...], int] = {}
        for a in allocations:
            oid_k = (a.order_id or "").strip()
            sku_k = (a.sku or "").strip().upper()
            inv_k = (a.invoice_number or "").strip().upper()
            line_k = (a.amazon_line_item_id or "").strip().upper()
            a_st = (a.status.value if hasattr(a.status, "value") else str(a.status or "")).upper()

            if "_REPL" in line_k:
                tt = "FreeReplacement"
            elif a_st == "CANCELLED" or "_CANCEL" in line_k:
                tt = "Cancel"
            elif a_st in ("RETURNED", "REFUNDED") or "-C-" in inv_k or inv_k.startswith("CN-") or "_REF" in line_k:
                tt = "Refund"
            elif a_st in ("PENDING", "UNSHIPPED") and not inv_k:
                # Pending / unshipped orders have not been invoiced or dispatched yet
                continue
            else:
                tt = "Shipment"

            if tt == "Shipment" and not inv_k:
                if (oid_k, sku_k) in mtr_covered_os:
                    continue
                eff_dt = a.shipment_date or a.invoice_date or a.order_date
                if not line_k.startswith("MANUAL_") and eff_dt and (eff_dt.year, eff_dt.month) in mtr_reconciled_months:
                    continue

            if tt == "Refund":
                key = (oid_k, sku_k, tt, inv_k, line_k)
            else:
                key = (oid_k, sku_k, tt, inv_k)

            if key not in seen_mtr_keys:
                seen_mtr_keys[key] = len(dedup_allocs)
                dedup_allocs.append(a)
            else:
                idx = seen_mtr_keys[key]
                prev = dedup_allocs[idx]
                if float(a.net_amount or 0) > float(prev.net_amount or 0) or (
                    "_CANCEL" in (prev.amazon_line_item_id or "") and "_CANCEL" not in (a.amazon_line_item_id or "")
                ):
                    dedup_allocs[idx] = a
        allocations = dedup_allocs

        # Cache reference lookups
        all_warehouses = db.query(Warehouse).all()
        wh_map = {w.id: w for w in all_warehouses}
        wh_code_map = {w.code.upper(): w for w in all_warehouses if w.code}
        hub_map = {h.id: h for h in db.query(StateHub).all()}

        all_products = db.query(Product).all()
        prod_map_by_company = {(p.company_id, p.sku.upper()): p for p in all_products if p.sku}
        prod_map_sku = {p.sku.upper(): p for p in all_products if p.sku}

        # Official GSTIN mapping for JSPL FC locations (verified against Amazon Seller Central MTR)
        FC_GSTIN_MAP = {
            "AMD2": "24AAFCJ8215N1ZA",
            "BLR4": "29AAFCJ8215N1Z0",
            "BLR5": "29AAFCJ8215N1Z0",
            "BLR7": "29AAFCJ8215N1Z0",
            "BLR8": "29AAFCJ8215N1Z0",
            "BOM5": "27AAFCJ8215N1Z4",
            "BOM7": "27AAFCJ8215N1Z4",
            "CCX1": "19AAFCJ8215N1Z1",
            "CCX2": "19AAFCJ8215N1Z1",
            "CJB1": "33AAFCJ8215N1ZB",
            "DEL2": "07AAFCJ8215N1ZU",
            "DEL4": "07AAFCJ8215N1ZU",
            "DEL5": "07AAFCJ8215N1ZU",
            "HYD8": "36AAFCJ8215N1Z5",
            "IDX2": "23AAFCJ8215N1ZC",
            "IN":   "04AAFCJ8215N1ZC",
            "KWZ2": "04AAFCJ8215N1ZC",
            "LKO1": "09AAFCJ8215N1Z2",
            "MAA4": "33AAFCJ8215N1ZB",
            "MAA5": "33AAFCJ8215N1ZB",
            "PNQ3": "27AAFCJ8215N1Z4",
            "VSHB": "04AAFCJ8215N1ZC",
        }

        data_rows: List[List[Any]] = []

        for alloc in allocations:
            wh = wh_map.get(alloc.warehouse_id)
            if not wh and alloc.invoice_number and "-" in alloc.invoice_number:
                prefix = alloc.invoice_number.split("-")[0].upper()
                wh = wh_code_map.get(prefix)

            prod, base_prod = resolve_product_and_base(
                alloc.sku, alloc.company_id, prod_map_by_company, prod_map_sku
            )

            # Dates
            inv_dt = alloc.invoice_date or alloc.shipment_date or alloc.order_date or alloc.created_at
            ord_dt = alloc.order_date or alloc.created_at or inv_dt
            ship_dt = alloc.shipment_date or inv_dt

            # Determine transaction type
            alloc_status_str = (alloc.status.value if hasattr(alloc.status, "value") else str(alloc.status or "")).upper()
            line_id_upper = (alloc.amazon_line_item_id or "").upper()
            is_repl = "_REPL" in line_id_upper
            is_cancelled = (not is_repl) and (alloc_status_str == "CANCELLED" or "_CANCEL" in line_id_upper)
            is_returned = (not is_repl) and (not is_cancelled) and (
                alloc_status_str in ("RETURNED", "REFUNDED")
                or "-C-" in (alloc.invoice_number or "")
                or (alloc.invoice_number or "").startswith("CN-")
                or "_REF" in line_id_upper
            )

            if is_repl:
                trans_type = "FreeReplacement"
                invoice_num = alloc.invoice_number
            elif is_cancelled:
                trans_type = "Cancel"
                invoice_num = alloc.invoice_number
            elif is_returned:
                trans_type = "Refund"
                invoice_num = alloc.invoice_number
            else:
                trans_type = "Shipment"
                invoice_num = alloc.invoice_number

            order_id = alloc.order_id or ""
            wh_prefix = (wh.code if wh else ("IN" if (alloc.invoice_number or "").startswith("IN-") else "VSHB"))
            shipment_id = f"A{alloc.id:09d}{wh_prefix}"
            shipment_item_id = int(alloc.amazon_line_item_id) if (alloc.amazon_line_item_id and alloc.amazon_line_item_id.isdigit()) else (575786880000 + alloc.id)
            qty = alloc.allocated_qty or alloc.reconciled_qty or 1
            alloc_sku_upper = (alloc.sku or "").strip().upper()
            prod_name_clean = (prod.name or "").strip() if prod else ""
            if prod_name_clean and prod_name_clean.upper() != alloc_sku_upper:
                item_desc = prod_name_clean
            elif base_prod and base_prod.name:
                item_desc = base_prod.name
            else:
                item_desc = prod_name_clean or (alloc.sku or "")
            asin = getattr(prod, "asin", None) or "B0DYNNSY96"
            hsn = (
                alloc.hsn_code
                or (prod.hsn if prod and prod.hsn else "")
                or (base_prod.hsn if base_prod and base_prod.hsn else "")
                or ""
            )
            sku = alloc.sku or ""

            # FC GSTIN (prefer exact invoice-prefix FC map, then StateHub GSTIN, then CHD default)
            wh_hub = hub_map.get(wh.hub_id) if (wh and wh.hub_id) else None
            seller_gstin = (
                FC_GSTIN_MAP.get(wh_prefix.upper())
                or (wh_hub.gstin.strip() if (wh_hub and wh_hub.gstin) else None)
                or "04AAFCJ8215N1ZC"
            )

            # Ship-to State & Customer details
            is_b2b = bool(alloc.customer_gstin and len(alloc.customer_gstin.strip()) >= 15)
            buyer_gstin = alloc.customer_gstin.strip() if is_b2b else None
            bill_state_name, bill_state_code, _ = resolve_state_info(
                alloc.state_name or "CHANDIGARH", buyer_gstin, fallback_state="Chandigarh"
            )
            ship_state_name, ship_state_code, default_b2c_party = resolve_state_info(
                alloc.state_name or "CHANDIGARH",
                None if (alloc.state_name and alloc.state_name.strip()) else buyer_gstin,
                fallback_state="Chandigarh"
            )
            fallback_rate = (
                float(prod.default_gst_rate)
                if (prod and prod.default_gst_rate is not None)
                else (float(base_prod.default_gst_rate) if (base_prod and base_prod.default_gst_rate is not None) else 18.0)
            )
            tax_rate = fallback_rate

            # Amounts calculation
            if is_cancelled or is_repl:
                invoice_amt = 0.0
                tax_exclusive_gross = 0.0
                total_tax_amt = 0.0
                cgst_amt = 0.0
                sgst_amt = 0.0
                igst_amt = 0.0
                tax_rate = 0.0
                credit_note_no = None
                credit_note_date = None
            else:
                raw_net = float(alloc.net_amount) if alloc.net_amount is not None else None
                raw_gross = float(alloc.gross_amount) if alloc.gross_amount is not None else None
                raw_tax = float(alloc.tax_amount) if alloc.tax_amount is not None else None

                if raw_gross is not None and raw_net is not None:
                    if raw_tax is None:
                        raw_tax = round(raw_net - raw_gross, 2)
                    tax_rate = derive_gst_rate(raw_gross, raw_tax, fallback_rate)
                elif raw_net is not None and raw_net != 0.0:
                    raw_gross = round(raw_net / (1 + (tax_rate / 100.0)), 2)
                    raw_tax = round(raw_net - raw_gross, 2)
                elif raw_gross is not None and raw_gross != 0.0:
                    raw_tax = round(raw_gross * (tax_rate / 100.0), 2)
                    raw_net = round(raw_gross + raw_tax, 2)
                else:
                    raw_gross = 0.0
                    raw_tax = 0.0
                    raw_net = 0.0
                    tax_rate = 0.0

                # Intrastate vs Interstate
                is_intra = (seller_gstin[:2] == bill_state_code)
                if abs(raw_tax) <= 0.005:
                    cgst_amt = 0.0
                    sgst_amt = 0.0
                    igst_amt = 0.0
                elif is_intra:
                    cgst_amt = round(raw_tax / 2.0, 2)
                    sgst_amt = round(raw_tax - cgst_amt, 2)
                    igst_amt = 0.0
                else:
                    cgst_amt = 0.0
                    sgst_amt = 0.0
                    igst_amt = round(raw_tax, 2)

                tax_exclusive_gross = round(raw_gross, 2)
                invoice_amt = round(raw_net, 2)
                total_tax_amt = round(raw_tax, 2)

                if is_returned:
                    qty = -abs(qty)
                    tax_exclusive_gross = -abs(tax_exclusive_gross)
                    total_tax_amt = -abs(total_tax_amt)
                    cgst_amt = -abs(cgst_amt)
                    sgst_amt = -abs(sgst_amt)
                    igst_amt = -abs(igst_amt)
                    invoice_amt = -abs(invoice_amt)
                    credit_note_no = f"CN-{alloc.id}"
                    credit_note_date = inv_dt
                else:
                    credit_note_no = None
                    credit_note_date = None

            cgst_rate = round(tax_rate / 2.0, 2) if (cgst_amt != 0.0) else 0.0
            sgst_rate = round(tax_rate / 2.0, 2) if (sgst_amt != 0.0) else 0.0
            igst_rate = round(tax_rate, 2) if (igst_amt != 0.0) else 0.0

            # 86-column official Logic ERP MTR Row
            row = [
                seller_gstin,           # 0: Seller Gstin
                invoice_num,            # 1: Invoice Number
                inv_dt,                 # 2: Invoice Date
                trans_type,             # 3: Transaction Type
                order_id,               # 4: Order Id
                shipment_id,            # 5: Shipment Id
                ship_dt if not is_cancelled else None, # 6: Shipment Date
                ord_dt if not is_cancelled else None,  # 7: Order Date
                shipment_item_id,       # 8: Shipment Item Id
                qty,                    # 9: Quantity
                item_desc,              # 10: Item Description
                asin,                   # 11: Asin
                hsn,                    # 12: Hsn/sac
                sku,                    # 13: Sku
                None,                   # 14: Item Serial No.
                "Amazon Seller Services Private Limited", # 15: Bill From Name
                "Bengaluru",            # 16: Bill From City
                "Karnataka",            # 17: Bill From State
                "560042",               # 18: Bill From Postal Code
                wh_prefix,              # 19: Ship From Name
                "Plot no: 150, Industrial & Business Park-2", # 20: Ship From Address
                "Chandigarh",           # 21: Ship From City
                "IN",                   # 22: Ship From Country
                seller_gstin,           # 23: Ship From Gstin
                "160002",               # 24: Ship From Postal Code
                "Chandigarh",           # 25: Ship From State
                (alloc.party_name or "").strip() or default_b2c_party, # 26: Ship To Name
                ship_state_name,        # 27: Ship To City
                "IN",                   # 28: Ship To Country
                invoice_amt,            # 29: Invoice Amount
                tax_exclusive_gross,    # 30: Tax Exclusive Gross
                total_tax_amt,          # 31: Total Tax Amount
                cgst_rate,              # 32: Cgst Rate
                cgst_amt,               # 33: Cgst Amount
                sgst_rate,              # 34: Sgst Rate
                sgst_amt,               # 35: Sgst Amount
                igst_rate,              # 36: Igst Rate
                igst_amt,               # 37: Igst Amount
                0.0,                    # 38: Utgst Rate
                0.0,                    # 39: Utgst Amount
                0.0,                    # 40: Cess Rate
                0.0,                    # 41: Cess Amount
                None,                   # 42: Warehouse Id
                bill_state_name,        # 43: Customer Bill To State
                ship_state_name,        # 44: Customer Ship To State
                buyer_gstin,            # 45: Buyer Gstin
                "IN",                   # 46: Place of Supply
                "Principal Place",      # 47: Ship From Place
                None,                   # 48: Shipping Partner
                None,                   # 49: Tracking Number
                None,                   # 50: Carrier Status
                None,                   # 51: Fulfillment Channel
                None,                   # 52: Sales Channel
                None,                   # 53: Ship Service Level
                None,                   # 54: Principal Amount
                None,                   # 55: Shipping Amount
                None,                   # 56: Gift Wrap Amount
                None,                   # 57: Item Promo Discount
                None,                   # 58: Shipment Promo Discount
                None,                   # 59: TCS CGST Rate
                None,                   # 60: TCS CGST Amount
                None,                   # 61: TCS SGST Rate
                None,                   # 62: TCS SGST Amount
                None,                   # 63: TCS IGST Rate
                None,                   # 64: TCS IGST Amount
                None,                   # 65: TCS UTGST Rate
                None,                   # 66: TCS UTGST Amount
                None,                   # 67: TCS Cess Rate
                None,                   # 68: TCS Cess Amount
                None,                   # 69: Shipping HSN
                None,                   # 70: Gift Wrap HSN
                None,                   # 71: Gift Wrap Tax Amount
                None,                   # 72: Shipping Tax Amount
                None,                   # 73: Shipping Discount
                None,                   # 74: Shipping Discount Tax Amount
                None,                   # 75: Gift Wrap Discount
                None,                   # 76: Gift Wrap Discount Tax Amount
                credit_note_no,         # 77: Credit Note No
                credit_note_date,       # 78: Credit Note Date
                None,                   # 79: Is B2B
                None,                   # 80: Reverse Charge
                None,                   # 81: E-Commerce Operator GSTIN
                None,                   # 82: E-Commerce Operator Name
                None,                   # 83: Original Invoice Number
                None,                   # 84: Original Invoice Date
                None                    # 85: Reason for Credit Note
            ]
            data_rows.append(row)

        timestamp_str = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        suffix = f"_{wh_clean}" if wh_clean and wh_clean != "ALL" else ""
        filename_base = f"Amazon_MTR_Report{suffix}_{timestamp_str}"

        # 86 Official MTR Headers
        MTR_HEADERS = [
            "Seller Gstin", "Invoice Number", "Invoice Date", "Transaction Type", "Order Id",
            "Shipment Id", "Shipment Date", "Order Date", "Shipment Item Id", "Quantity",
            "Item Description", "Asin", "Hsn/sac", "Sku", "Item Serial No.",
            "Bill From Name", "Bill From City", "Bill From State", "Bill From Postal Code",
            "Ship From Name", "Ship From Address", "Ship From City", "Ship From Country",
            "Ship From Gstin", "Ship From Postal Code", "Ship From State",
            "Ship To Name", "Ship To City", "Ship To Country", "Invoice Amount",
            "Tax Exclusive Gross", "Total Tax Amount", "Cgst Rate", "Cgst Amount",
            "Sgst Rate", "Sgst Amount", "Igst Rate", "Igst Amount", "Utgst Rate",
            "Utgst Amount", "Cess Rate", "Cess Amount", "Warehouse Id",
            "Customer Bill To State", "Customer Ship To State", "Buyer Gstin",
            "Place of Supply", "Ship From Place", "Shipping Partner", "Tracking Number",
            "Carrier Status", "Fulfillment Channel", "Sales Channel", "Ship Service Level",
            "Principal Amount", "Shipping Amount", "Gift Wrap Amount", "Item Promo Discount",
            "Shipment Promo Discount", "TCS CGST Rate", "TCS CGST Amount", "TCS SGST Rate",
            "TCS SGST Amount", "TCS IGST Rate", "TCS IGST Amount", "TCS UTGST Rate",
            "TCS UTGST Amount", "TCS Cess Rate", "TCS Cess Amount", "Shipping HSN",
            "Gift Wrap HSN", "Gift Wrap Tax Amount", "Shipping Tax Amount",
            "Shipping Discount", "Shipping Discount Tax Amount", "Gift Wrap Discount",
            "Gift Wrap Discount Tax Amount", "Credit Note No", "Credit Note Date",
            "Is B2B", "Reverse Charge", "E-Commerce Operator GSTIN",
            "E-Commerce Operator Name", "Original Invoice Number",
            "Original Invoice Date", "Reason for Credit Note"
        ]

        mtr_net_amount_cols = {30}
        mtr_amount_cols = {30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 55, 56, 57, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 69, 72, 73, 74, 75, 76, 77}
        if file_format.lower() == "csv":
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(MTR_HEADERS)
            _write_csv_rows(writer, data_rows, mtr_amount_cols, mtr_net_amount_cols)
            content = output.getvalue()
            filename = f"{filename_base}.csv"
            media_type = "text/csv"
            filepath = os.path.join(REPORTS_DIR, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)
            if company_id:
                rep_hist = ReportHistory(
                    company_id=company_id,
                    report_type=f"Amazon MTR ({wh_clean or 'All'})",
                    file_path=filepath,
                    download_link=f"/api/reports/download/{filename}"
                )
                db.add(rep_hist)
                db.commit()
            return content, filename, media_type, len(data_rows)

        # Excel (.xlsx) formatting matching 456.xlsx and B2C & B2B JSPL OCTOBER.xlsx
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = (wh_clean or "MTR_Report")[:31]

        ws.append(MTR_HEADERS)
        for r in data_rows:
            ws.append(r)

        from openpyxl.styles import Alignment
        for row_idx in range(2, ws.max_row + 1):
            for c_idx in range(1, len(MTR_HEADERS) + 1):
                cell = ws.cell(row=row_idx, column=c_idx)
                if c_idx in mtr_net_amount_cols:
                    if cell.value is not None and cell.value != "":
                        _format_excel_cell(cell, is_net_amount=True)
                        cell.alignment = Alignment(horizontal="right")
                elif c_idx in mtr_amount_cols:
                    if cell.value is not None and cell.value != "":
                        _format_excel_cell(cell, is_amount=True)
                        cell.alignment = Alignment(horizontal="right")
                elif c_idx == 10:
                    if cell.value is not None and cell.value != "":
                        _format_excel_cell(cell, is_qty=True)
                        cell.alignment = Alignment(horizontal="right")

        out = io.BytesIO()
        wb.save(out)
        out.seek(0)
        content_bytes = out.getvalue()
        filename = f"{filename_base}.xlsx"

        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filepath = os.path.join(REPORTS_DIR, filename)
        with open(filepath, "wb") as f:
            f.write(content_bytes)
        if company_id:
            rep_hist = ReportHistory(
                company_id=company_id,
                report_type=f"Amazon MTR ({wh_clean or 'All'})",
                file_path=filepath,
                download_link=f"/api/reports/download/{filename}"
            )
            db.add(rep_hist)
            db.commit()
        return content_bytes, filename, media_type, len(data_rows)

    @staticmethod
    def generate_sales_challan_register(
        db: Session,
        company_id: Optional[int] = None,
        date_from: Optional[Union[date, str]] = None,
        date_to: Optional[Union[date, str]] = None,
        file_format: str = "csv",
        warehouse_ids: Optional[Union[str, List[int]]] = None,
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Generates the 45-column Sales Challan Register (SCH / CH series) in Accountant format
        with bill-wise subtotals, conversion bill references, and grand totals.
        """
        date_from = parse_date_param(date_from)
        date_to = parse_date_param(date_to)
        d_from_str = date_from.strftime("%d/%m/%Y") if date_from else "01/04/2026"
        d_to_str = date_to.strftime("%d/%m/%Y") if date_to else datetime.utcnow().strftime("%d/%m/%Y")
        title_str = f"SALES CHALLAN REGISTER From {d_from_str} to {d_to_str}"

        is_wh_subset, selected_wh_ids, _ = SeriesReportService._parse_warehouse_filter(
            db, company_id, warehouse_ids
        )

        q = (
            db.query(DeliveryChallan)
            .options(selectinload(DeliveryChallan.items))
        )
        if company_id:
            q = q.filter(DeliveryChallan.company_id == company_id)

        date_col = func.coalesce(DeliveryChallan.challan_date, DeliveryChallan.created_at)
        if date_from:
            q = q.filter(date_col >= datetime.combine(date_from, datetime.min.time()))
        if date_to:
            q = q.filter(date_col <= datetime.combine(date_to, datetime.max.time()))

        all_challans = q.order_by(date_col.asc(), DeliveryChallan.id.asc()).all()
        challans = [
            c for c in all_challans
            if (
                (isinstance(c.shipping_snapshot, dict) and c.shipping_snapshot.get("challan_type") == "SALES_CHALLAN")
                or (c.challan_number or "").upper().startswith(("SCH-", "CH-"))
            )
            and (c.status or "").strip().lower() != "cancelled"
        ]

        if is_wh_subset:
            wh_id_set = set(selected_wh_ids)
            challans = [
                c for c in challans
                if isinstance(c.shipping_snapshot, dict) and c.shipping_snapshot.get("warehouse_id") in wh_id_set
            ]

        sale_ids = [c.sale_id for c in challans if c.sale_id]
        conv_inv_map: Dict[int, str] = {}
        if sale_ids:
            for sid, ino, bno in db.query(Sale.id, Sale.invoice_number, Sale.bill_number).filter(Sale.id.in_(sale_ids)).all():
                conv_inv_map[sid] = ino or bno or ""

        comp = db.query(Company).filter(Company.id == company_id).first() if company_id else None
        origin_state = "Chandigarh"
        origin_city = "Chandigarh"
        if comp and getattr(comp, "state", None) and str(comp.state).strip():
            origin_state = str(comp.state).strip().title()
        elif company_id:
            central_hub = db.query(StateHub).filter(StateHub.company_id == company_id, StateHub.state.isnot(None)).first()
            if central_hub and (central_hub.state or "").strip():
                origin_state = central_hub.state.strip().title()
                if (central_hub.city or "").strip():
                    origin_city = central_hub.city.strip().title()

        prod_q = db.query(Product)
        if company_id:
            prod_q = prod_q.filter(Product.company_id == company_id)
        prods = prod_q.all()
        prod_by_id = {p.id: p for p in prods}
        prod_by_sku = {p.sku.strip().upper(): p for p in prods if p.sku}

        data_rows: List[List[Any]] = []
        sno = 0
        grand_qty = 0
        grand_gross = 0.0
        grand_sgst = 0.0
        grand_cgst = 0.0
        grand_igst = 0.0
        grand_net = 0.0
        grand_disc = 0.0
        grand_cash = 0.0

        for ch in challans:
            ship = ch.shipping_snapshot if isinstance(ch.shipping_snapshot, dict) else {}
            buyer = ch.buyer_snapshot if isinstance(ch.buyer_snapshot, dict) else {}
            extras_list = ship.get("item_extras") if isinstance(ship.get("item_extras"), list) else []
            extras_by_idx = {int(ex.get("index", i)): ex for i, ex in enumerate(extras_list) if isinstance(ex, dict)}

            ch_dt = ch.challan_date or ch.created_at or datetime.utcnow()
            ch_dt_str = ch_dt.strftime("%d/%m/%Y")
            bill_no = ch.challan_number or f"CH-{ch.id}"
            conv_inv = conv_inv_map.get(ch.sale_id, "") if ch.sale_id else ""
            is_converted = bool(ch.sale_id) or (ch.status or "").strip().lower() == "converted"
            status_note = f"Converted ({conv_inv})" if is_converted and conv_inv else ("Converted" if is_converted else "Active")

            party_name = (buyer.get("name") or "Cash Customer").strip()
            cust_gstin = (buyer.get("gstin") or "").strip()
            dest_state = (buyer.get("state") or buyer.get("place_of_supply") or origin_state).strip()
            is_inter_state = bool(ship.get("is_inter_state")) or (dest_state.lower() != origin_state.lower())
            payment_terms = (buyer.get("payment_terms") or "CREDIT").strip().upper()
            godown_name = (ship.get("warehouse_name") or ship.get("warehouse_code") or "Chandigarh").strip()

            b_qty = 0
            b_gross = 0.0
            b_sgst = 0.0
            b_cgst = 0.0
            b_igst = 0.0
            b_net = 0.0
            b_disc = 0.0

            for idx_item, it in enumerate(ch.items):
                sno += 1
                ex = extras_by_idx.get(idx_item, {})
                sku_u = (it.sku_snapshot or "").strip().upper()
                prod = prod_by_id.get(it.product_id) or prod_by_sku.get(sku_u)

                item_code = it.sku_snapshot or (prod.sku if prod else "")
                item_name = it.product_name_snapshot or (prod.name if prod else item_code)
                hsn_code = (it.hsn_snapshot or (prod.hsn if prod else "") or "").strip()
                hsn_desc = (prod.category if prod and prod.category else "Other")
                pack_size = (ex.get("pack_grade") or it.unit_snapshot or (prod.unit if prod else "") or "PCS").strip()

                qty = int(it.quantity or 0)
                unit_rate = round(float(it.unit_price or 0.0), 2)
                gst_rate = float(it.tax_rate if it.tax_rate is not None else (prod.default_gst_rate if prod and prod.default_gst_rate is not None else 18.0))
                cd_pct = float(ex.get("cd_percent") or 0.0)
                disc_amt = round(float(ex.get("discount_amount") or 0.0), 2)

                if ex.get("taxable_amount") is not None:
                    gross_amt = round(float(ex["taxable_amount"]), 2)
                else:
                    raw_gross = unit_rate * qty
                    if cd_pct > 0 and disc_amt == 0.0:
                        disc_amt = round(raw_gross * (cd_pct / 100.0), 2)
                    gross_amt = round(max(0.0, raw_gross - disc_amt), 2)

                tax_amt = round(float(it.tax_amount or 0.0), 2)
                net_amt = round(float(it.total_price or (gross_amt + tax_amt)), 2)

                if abs(gst_rate) <= 0.005:
                    group_tax = "GST TAXFREE"
                    sgst = cgst = igst = 0.0
                    tax_3 = "0.00"
                    tax_region = "IGST" if is_inter_state else "CGST/SGST"
                elif is_inter_state:
                    sgst = cgst = 0.0
                    igst = round(float(ex.get("igst") if ex.get("igst") is not None else tax_amt), 2)
                    tax_3 = f"{gst_rate:.2f}"
                    tax_region = "IGST"
                    group_tax = f"GST {gst_rate:.2f}%"
                else:
                    sgst = round(float(ex.get("sgst") if ex.get("sgst") is not None else (tax_amt / 2.0)), 2)
                    cgst = round(float(ex.get("cgst") if ex.get("cgst") is not None else (tax_amt - sgst)), 2)
                    igst = 0.0
                    tax_3 = f"{(gst_rate / 2.0):.2f}"
                    tax_region = "CGST/SGST"
                    group_tax = f"GST {gst_rate:.2f}%"

                pur_rate = float(prod.item_rate) if (prod and prod.item_rate and float(prod.item_rate) > 0) else 0.0
                pur_rate_str = f"{round(pur_rate, 2):g}" if pur_rate > 0 else ""
                rate_1_str = f"{pur_rate:.4f}" if pur_rate > 0 else ""
                sch_val = str(ex.get("sch_value") or "").strip()

                row = [
                    sno,
                    bill_no,
                    ch_dt_str,
                    item_code,
                    item_name,
                    hsn_code,
                    group_tax,
                    cust_gstin,
                    dest_state,
                    party_name,
                    pack_size,
                    qty,
                    unit_rate,
                    gross_amt,
                    sgst if sgst > 0 else "",
                    cgst if cgst > 0 else "",
                    igst if igst > 0 else "",
                    "",
                    round(cd_pct, 2) if cd_pct > 0 else "",
                    "",
                    tax_3,
                    net_amt,
                    disc_amt if disc_amt > 0 else "",
                    net_amt if payment_terms == "CASH" else "",
                    tax_region,
                    sch_val,
                    status_note,
                    (ch.remarks or "").strip(),
                    (ch.eway_bill or "").strip(),
                    (buyer.get("mobile") or buyer.get("phone") or "").strip(),
                    (buyer.get("email") or "").strip(),
                    "",
                    "",
                    conv_inv,
                    godown_name,
                    pur_rate_str,
                    rate_1_str,
                    "",
                    (ch.transport_mode or "BY HAND").strip(),
                    (buyer.get("place_of_supply") or dest_state),
                    (buyer.get("address") or "").strip(),
                    origin_city,
                    origin_state,
                    hsn_code,
                    hsn_desc,
                ]
                data_rows.append(row)

                b_qty += qty
                b_gross += gross_amt
                b_sgst += sgst
                b_cgst += cgst
                b_igst += igst
                b_net += net_amt
                b_disc += disc_amt

            if ch.items:
                bill_net_final = float(ship.get("net_amount")) if ship.get("net_amount") is not None else b_net
                cash_val = bill_net_final if payment_terms == "CASH" else 0.0
                subtotal_row = [
                    "", "BILL NO. WISE TOTALS",
                    "", "", "", "", "", "", "", "", "",
                    b_qty, "", round(b_gross, 2),
                    round(b_sgst, 2) if b_sgst > 0 else "",
                    round(b_cgst, 2) if b_cgst > 0 else "",
                    round(b_igst, 2) if b_igst > 0 else "",
                    "", "", "", "", round(bill_net_final, 2),
                    round(b_disc, 2) if b_disc > 0 else "",
                    round(cash_val, 2) if cash_val > 0 else "",
                    "", "", "", "", "", "", "", "", "", "", "",
                    "", "", "", "", "", "", "", "", "", ""
                ]
                data_rows.append(subtotal_row)

                grand_qty += b_qty
                grand_gross += b_gross
                grand_sgst += b_sgst
                grand_cgst += b_cgst
                grand_igst += b_igst
                grand_net += _round_whole(bill_net_final)
                grand_disc += b_disc
                if payment_terms == "CASH":
                    grand_cash += _round_whole(bill_net_final)

        if sno > 0:
            grand_total_row = [
                "", "GRAND TOTALS",
                "", "", "", "", "", "", "", "", "",
                grand_qty, "", round(grand_gross, 2),
                round(grand_sgst, 2) if grand_sgst > 0 else "",
                round(grand_cgst, 2) if grand_cgst > 0 else "",
                round(grand_igst, 2) if grand_igst > 0 else "",
                "", "", "", "", round(grand_net, 2),
                round(grand_disc, 2) if grand_disc > 0 else "",
                round(grand_cash, 2) if grand_cash > 0 else "",
                "", "", "", "", "", "", "", "", "", "", "",
                "", "", "", "", "", "", "", "", "", ""
            ]
            data_rows.append(grand_total_row)

        timestamp_str = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        filename_base = f"Sales_Challan_Register_{timestamp_str}"
        return SeriesReportService._export_dataset(
            db=db,
            company_id=company_id,
            data_rows=data_rows,
            title_str=title_str,
            filename_base=filename_base,
            sheet_title="Challan_Reg",
            report_type_label="Sales Challan Register",
            file_format=file_format,
        )

    @staticmethod
    def generate_accountant_report(
        db: Session,
        report_type: str = "sales",
        company_id: Optional[int] = None,
        series: str = "GST",
        vendor_id: Optional[int] = None,
        date_from: Optional[Union[date, str]] = None,
        date_to: Optional[Union[date, str]] = None,
        file_format: str = "csv",
        warehouse_ids: Optional[Union[str, List[int]]] = None,
    ) -> Tuple[Union[str, bytes], str, str, int]:
        """
        Master dispatcher generating the requested report category in the exact 47-column accountant format
        or official 86-column Amazon MTR format.
        """
        date_from = parse_date_param(date_from)
        date_to = parse_date_param(date_to)
        rt = (report_type or "sales").strip().lower()
        if rt in ("purchases", "purchase", "purchase_register"):
            return SeriesReportService.generate_purchase_report(
                db=db,
                company_id=company_id,
                vendor_id=vendor_id,
                date_from=date_from,
                date_to=date_to,
                file_format=file_format,
                warehouse_ids=warehouse_ids,
            )
        elif rt in ("amazon_returns", "amazon-returns", "amazon_return"):
            return SeriesReportService.generate_amazon_returns_report(
                db=db,
                company_id=company_id,
                date_from=date_from,
                date_to=date_to,
                file_format=file_format,
                warehouse_ids=warehouse_ids,
            )
        elif rt in ("sales_returns", "sales-returns", "pos_returns", "returns"):
            return SeriesReportService.generate_sales_returns_report(
                db=db,
                company_id=company_id,
                date_from=date_from,
                date_to=date_to,
                returns_filter="pos",
                file_format=file_format,
                warehouse_ids=warehouse_ids,
            )
        elif rt in ("amazon_mtr", "amazon-mtr", "mtr"):
            return SeriesReportService.generate_amazon_mtr_report(
                db=db,
                company_id=company_id,
                warehouse_code=series,
                date_from=date_from,
                date_to=date_to,
                file_format=file_format,
                warehouse_ids=warehouse_ids,
            )
        elif rt in ("inventory", "stock", "closing_stock", "inventory_register"):
            return SeriesReportService.generate_inventory_register(
                db=db,
                company_id=company_id,
                series=series,
                date_from=date_from,
                date_to=date_to,
                file_format=file_format,
                warehouse_ids=warehouse_ids,
            )
        elif rt in ("sales_challans", "sales-challans", "sales_challan", "challans", "challan_register"):
            return SeriesReportService.generate_sales_challan_register(
                db=db,
                company_id=company_id,
                date_from=date_from,
                date_to=date_to,
                file_format=file_format,
                warehouse_ids=warehouse_ids,
            )
        else:
            return SeriesReportService.generate_series_sales_report(
                db=db,
                company_id=company_id,
                series=series,
                date_from=date_from,
                date_to=date_to,
                file_format=file_format,
                warehouse_ids=warehouse_ids,
            )
