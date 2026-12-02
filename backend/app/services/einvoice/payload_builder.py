"""
E-Invoice INV-01 Payload Builder (Version 1.1)
==============================================
Transforms an ERP Sale record and warehouse/company context into the
official Government of India E-Invoice JSON standard.
"""

import re
from datetime import datetime
from typing import Dict, Any, List, Optional
from sqlalchemy.orm import Session
from app.models.schema import Sale, Warehouse

# Standard 3-character GST Unit Codes
VALID_GST_UOMS = {
    "PCS": "PCS",
    "NOS": "NOS",
    "SET": "SET",
    "KGS": "KGS",
    "KG": "KGS",
    "MTR": "MTR",
    "BOX": "BOX",
    "PKT": "PAC",
    "PAC": "PAC",
    "BAG": "BAG",
    "BTL": "BTL",
    "CAN": "CAN",
    "ROL": "ROL",
    "UNT": "UNT"
}

STATE_NAME_TO_CODE = {
    "jammu and kashmir": "01",
    "himachal pradesh": "02",
    "punjab": "03",
    "chandigarh": "04",
    "uttarakhand": "05",
    "haryana": "06",
    "delhi": "07",
    "rajasthan": "08",
    "uttar pradesh": "09",
    "bihar": "10",
    "sikkim": "11",
    "arunachal pradesh": "12",
    "nagaland": "13",
    "manipur": "14",
    "mizoram": "15",
    "tripura": "16",
    "meghalaya": "17",
    "assam": "18",
    "west bengal": "19",
    "jharkhand": "20",
    "odisha": "21",
    "chhattisgarh": "22",
    "madhya pradesh": "23",
    "gujarat": "24",
    "daman and diu": "26",
    "dadra and nagar haveli": "26",
    "dadra and nagar haveli and daman and diu": "26",
    "maharashtra": "27",
    "andhra pradesh": "37",
    "karnataka": "29",
    "goa": "30",
    "lakshadweep": "31",
    "kerala": "32",
    "tamil nadu": "33",
    "puducherry": "34",
    "andaman and nicobar islands": "35",
    "telangana": "36",
    "ladakh": "38",
    "other territory": "97",
    # Common 2-letter state abbreviations
    "ch": "04", "pb": "03", "hr": "06", "dl": "07", "up": "09", "mp": "23",
    "hp": "02", "rj": "08", "uk": "05", "ua": "05", "wb": "19", "mh": "27",
    "ka": "29", "tn": "33", "kl": "32", "gj": "24", "ap": "37", "ts": "36",
    "br": "10", "jh": "20", "od": "21", "or": "21", "cg": "22", "ct": "22"
}

def clean_pin(val: Any) -> int:
    """Extract 6-digit numeric PIN code."""
    if not val:
        return 160002 # Default fallback
    m = re.search(r'\b\d{6}\b', str(val))
    return int(m.group(0)) if m else 160002

def clean_state_code(val: Any, default: str = "04") -> str:
    """Format state code as strict 2-digit numeric string (e.g., '04', '23', '29')."""
    if not val:
        return default
    s = str(val).strip()
    if s.isdigit():
        return s.zfill(2)
    # Check if string starts with 2 digits (e.g. GSTIN '04AAFCJ...', or '04 - Chandigarh')
    if len(s) >= 2 and s[:2].isdigit():
        return s[:2]
    s_lower = s.lower()
    if s_lower in STATE_NAME_TO_CODE:
        return STATE_NAME_TO_CODE[s_lower]
    # Check partial contains (e.g. "Madhya Pradesh - 452010")
    for name, code in STATE_NAME_TO_CODE.items():
        if len(name) > 2 and name in s_lower:
            return code
    return default

def clean_str(val: Any, default: str = "", max_len: int = 100) -> str:
    """Clean string, strip whitespace, and limit length."""
    if val is None:
        return default
    s = str(val).strip()
    return s[:max_len] if s else default

def clean_addr(val: Any, default: str = "Market", max_len: int = 100) -> str:
    """Clean address, remove newlines/tabs, and normalize spacing for GST IRP."""
    if not val:
        return default
    s = str(val).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = re.sub(r'\s+', ' ', s).strip()
    return s[:max_len] if s else default

def build_einvoice_payload(sale: Sale, db: Optional[Session] = None) -> Dict[str, Any]:
    """
    Builds the official INV-01 Version 1.1 JSON payload for the IRP API.
    """
    # 1. Basic Document Details
    doc_no = sale.invoice_number or sale.bill_number
    # GST rules mandate Doc No length <= 16 characters
    if len(doc_no) > 16:
        # If invoice number is longer than 16 chars, take the suffix or sanitized number
        doc_no = doc_no[-16:]

    sale_date = getattr(sale, "sale_date", None) or getattr(sale, "created_at", None) or datetime.utcnow()
    formatted_date = sale_date.strftime("%d/%m/%Y")

    # 2. Seller Details (Resolved from snapshot with company fallback)
    seller_gstin = clean_str(sale.company_gstin_snapshot, max_len=15).upper()
    seller_name = clean_str(sale.company_name_snapshot, default="", max_len=100)
    seller_addr = clean_addr(sale.company_address_snapshot, default="", max_len=100)

    # Fallback to registered company profile if snapshot is empty
    if not seller_gstin or len(seller_gstin) < 15:
        if sale.company_id == 3:
            seller_gstin = "04AAFCJ8215N1ZC"
            seller_name = "JAGAN SHOPSMART PRIVATE LIMITED"
            seller_addr = "Plot no: 150, Industrial & Business Park-2"
        else:
            seller_gstin = "04AEFPS6301F1ZU"
            seller_name = "B K RAMAN AND CO"
            seller_addr = "Plot No.150, Business & Industrial Park -2"

    seller_state_code = clean_state_code((seller_gstin[:2] if len(seller_gstin) >= 2 and seller_gstin[:2].isdigit() else None) or sale.company_state_code_snapshot or "04")
    seller_state_name = clean_str(sale.company_state_snapshot, default="Chandigarh", max_len=50)
    seller_pin = clean_pin(seller_addr)
    seller_phone = clean_str(sale.company_phone_snapshot, max_len=12)
    seller_email = clean_str(sale.company_email_snapshot, max_len=100)

    # 3. Buyer Details
    buyer_gstin = clean_str(sale.customer_gstin, max_len=15).upper()
    buyer_name = clean_str(sale.customer_name, default="Cash Customer", max_len=100)
    buyer_addr = clean_addr(sale.customer_address, default="Market", max_len=100)
    buyer_loc = clean_str(sale.customer_state or getattr(sale, "customer_city", "Local"), default="Local", max_len=50)
    buyer_pin = clean_pin(sale.customer_address)
    gstin_stcd = buyer_gstin[:2] if (len(buyer_gstin) >= 15 and buyer_gstin[:2].isdigit()) else None
    buyer_state_code = clean_state_code(gstin_stcd or sale.customer_state_code or sale.customer_state or seller_state_code)
    pos = clean_state_code(sale.place_of_supply, default=buyer_state_code)

    # 4. Supply Type (B2B by default for GST customers, or SEZWP, EXPWOP, etc.)
    sup_typ = "B2B"

    # 5. Items List
    items_list = []
    tot_ass_val = 0.0
    tot_cgst = 0.0
    tot_sgst = 0.0
    tot_igst = 0.0
    tot_discount = 0.0

    raw_items = sale.items or []
    for idx, item in enumerate(raw_items, start=1):
        hsn = clean_str(item.hsn_sac, default="84672100", max_len=8)
        # Ensure HSN has at least 4 digits
        if len(hsn) < 4:
            hsn = hsn.ljust(4, '0')

        qty = max(1.0, float(item.quantity or 1))
        unit = VALID_GST_UOMS.get(clean_str(item.unit, default="PCS").upper(), "PCS")
        selling_price = float(item.selling_price or 0.0)
        discount = float(item.discount or 0.0)
        tot_discount += discount

        tot_amt = round(qty * selling_price, 2)
        ass_amt = round(float(item.taxable_amount or (tot_amt - discount)), 2)
        gst_rate = float(item.gst_rate or 0.0)
        
        is_intra = (seller_state_code == pos)

        raw_cgst = float(item.cgst or 0.0)
        raw_sgst = float(item.sgst or 0.0)
        raw_igst = float(item.igst or 0.0)
        tot_tax_line = raw_cgst + raw_sgst + raw_igst
        if tot_tax_line == 0.0 and gst_rate > 0.0:
            tot_tax_line = ass_amt * (gst_rate / 100.0)

        if is_intra:
            # Intra-state transaction: strictly equal CGST + SGST (UTGST), IGST MUST be 0.0
            half_tax = round(ass_amt * (gst_rate / 200.0), 2) if gst_rate > 0.0 else round(tot_tax_line / 2.0, 2)
            cgst_amt = half_tax
            sgst_amt = half_tax
            igst_amt = 0.0
        else:
            # Inter-state transaction (all outside): strictly IGST, CGST and SGST MUST be 0.0
            cgst_amt = 0.0
            sgst_amt = 0.0
            igst_amt = round(tot_tax_line, 2)

        tot_item_val = round(ass_amt + cgst_amt + sgst_amt + igst_amt, 2)

        tot_ass_val += ass_amt
        tot_cgst += cgst_amt
        tot_sgst += sgst_amt
        tot_igst += igst_amt

        item_dict = {
            "SlNo": str(idx),
            "PrdDesc": clean_str(item.product_name or item.sku, default=f"Item {idx}", max_len=100),
            "IsServc": "N",
            "HsnCd": hsn,
            "Qty": qty,
            "Unit": unit,
            "UnitPrice": round(selling_price, 2),
            "TotAmt": tot_amt,
            "Discount": round(discount, 2),
            "AssAmt": ass_amt,
            "GstRt": gst_rate,
            "IgstAmt": igst_amt,
            "CgstAmt": cgst_amt,
            "SgstAmt": sgst_amt,
            "CesRt": 0.0,
            "CesAmt": 0.0,
            "CesNonAdvlAmt": 0.0,
            "StateCesRt": 0.0,
            "StateCesAmt": 0.0,
            "StateCesNonAdvlAmt": 0.0,
            "OthChrg": 0.0,
            "TotItemVal": tot_item_val
        }
        items_list.append(item_dict)

    # 6. Value Details
    tot_ass_val = round(tot_ass_val, 2)
    tot_cgst = round(tot_cgst, 2)
    tot_sgst = round(tot_sgst, 2)
    tot_igst = round(tot_igst, 2)
    tot_inv_val = round(float(getattr(sale, "grand_total", None) or getattr(sale, "total_amount", None) or (tot_ass_val + tot_cgst + tot_sgst + tot_igst)), 2)
    calculated_total = round(tot_ass_val + tot_cgst + tot_sgst + tot_igst, 2)
    rnd_off_amt = round(tot_inv_val - calculated_total, 2)

    val_dtls = {
        "AssVal": tot_ass_val,
        "CgstVal": tot_cgst,
        "SgstVal": tot_sgst,
        "IgstVal": tot_igst,
        "CesVal": 0.0,
        "StCesVal": 0.0,
        "Discount": round(tot_discount, 2),
        "OthChrg": 0.0,
        "RndOffAmt": rnd_off_amt,
        "TotInvVal": tot_inv_val
    }

    # 7. Assembled INV-01 Payload
    payload = {
        "Version": "1.1",
        "TranDtls": {
            "TaxSch": "GST",
            "SupTyp": sup_typ,
            "RegRev": "N",
            "EcmGstin": None,
            "IgstOnIntra": "N"
        },
        "DocDtls": {
            "Typ": "INV",
            "No": doc_no,
            "Dt": formatted_date
        },
        "SellerDtls": {
            "Gstin": seller_gstin,
            "LglNm": seller_name,
            "TrdNm": seller_name,
            "Addr1": seller_addr[:100],
            "Loc": seller_state_name[:50],
            "Pin": seller_pin,
            "Stcd": seller_state_code,
            "Ph": seller_phone or None,
            "Em": seller_email or None
        },
        "BuyerDtls": {
            "Gstin": buyer_gstin,
            "LglNm": buyer_name,
            "TrdNm": buyer_name,
            "Pos": pos,
            "Addr1": buyer_addr[:100],
            "Loc": buyer_loc[:50],
            "Pin": buyer_pin,
            "Stcd": buyer_state_code,
            "Ph": clean_str(sale.customer_phone, max_len=12) or None,
            "Em": clean_str(sale.customer_email, max_len=100) or None
        },
        "ItemList": items_list,
        "ValDtls": val_dtls
    }

    # Optional Dispatch Details if origin warehouse is provided and has distinct address
    origin_wh_id = getattr(sale, "origin_warehouse_id", None)
    if origin_wh_id and db:
        wh = db.query(Warehouse).filter(Warehouse.id == origin_wh_id).first()
        if wh and getattr(wh, "address", None) and str(wh.address).strip():
            hub = getattr(wh, "hub", None)
            hub_city = getattr(hub, "city", None) if hub else None
            hub_stcd = getattr(hub, "state_code", None) if hub else None
            payload["DispDtls"] = {
                "Nm": clean_str(getattr(wh, "name", "Warehouse"), default="Warehouse", max_len=100),
                "Addr1": clean_addr(wh.address, default="Warehouse Address", max_len=100),
                "Loc": clean_str(hub_city, default="Warehouse", max_len=50),
                "Pin": clean_pin(wh.address),
                "Stcd": clean_state_code(hub_stcd or seller_state_code)
            }

    # Optional E-Way Bill Details (for road transport)
    veh_no = getattr(sale, "vehicle_number", None)
    dispatch_through = getattr(sale, "dispatch_through", None)
    lr_no = getattr(sale, "lr_rr_number", None)
    if veh_no or dispatch_through:
        clean_vno = clean_str(veh_no, default="", max_len=20).replace(" ", "").upper()
        if clean_vno or dispatch_through:
            payload["EwbDtls"] = {
                "TransId": None,
                "TransName": clean_str(dispatch_through, default="", max_len=100) or None,
                "Distance": 0,
                "TransDocNo": clean_str(lr_no, default="", max_len=15) or None,
                "TransDocDt": formatted_date if lr_no else None,
                "VehNo": clean_vno or None,
                "VehType": "R"
            }

    return payload
