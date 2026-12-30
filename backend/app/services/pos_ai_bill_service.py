import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx
from dotenv import dotenv_values
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.schema import (
    Company,
    CompanySettings,
    Customer,
    Inventory,
    Product,
    Warehouse,
    WarehouseStatus,
)

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ENV_PATH = os.path.join(BASE_DIR, ".env")

SKU_PATTERN = re.compile(r"\b[A-Za-z]{2}\d{4}[0-9A-Za-z\-]*\b")
GSTIN_PATTERN = re.compile(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b")

INDIAN_STATES: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("01", "Jammu & Kashmir", ("jammu", "kashmir", "srinagar", "j&k", "jk")),
    ("02", "Himachal Pradesh", ("himachal", "shimla", "solan", "baddi", "manali", "kangra", "hp")),
    ("03", "Punjab", ("punjab", "mohali", "zirakpur", "ludhiana", "amritsar", "jalandhar", "patiala", "bathinda", "kharar", "pb")),
    ("04", "Chandigarh", ("chandigarh", "chandihar", "chandighar", "chandigadh", "chd", "panchkula", "manimajra")),
    ("05", "Uttarakhand", ("uttarakhand", "dehradun", "haridwar", "roorkee", "rishikesh", "nainital", "haldwani", "uk")),
    ("06", "Haryana", ("haryana", "gurgaon", "gurugram", "faridabad", "ambala", "karnal", "panipat", "hisar", "rohtak", "sonipat", "panchkula haryana", "hr")),
    ("07", "Delhi", ("delhi", "new delhi", "dl")),
    ("08", "Rajasthan", ("rajasthan", "jaipur", "udaipur", "jodhpur", "kota", "ajmer", "rj")),
    ("09", "Uttar Pradesh", ("uttar pradesh", "noida", "lucknow", "kanpur", "agra", "varanasi", "ghaziabad", "meerut", "prayagraj", "up")),
    ("10", "Bihar", ("bihar", "patna", "gaya", "muzaffarpur", "bhagalpur", "br")),
    ("11", "Sikkim", ("sikkim", "gangtok")),
    ("12", "Arunachal Pradesh", ("arunachal", "itanagar")),
    ("13", "Nagaland", ("nagaland", "kohima", "dimapur")),
    ("14", "Manipur", ("manipur", "imphal")),
    ("15", "Mizoram", ("mizoram", "aizawl")),
    ("16", "Tripura", ("tripura", "agartala")),
    ("17", "Meghalaya", ("meghalaya", "shillong")),
    ("18", "Assam", ("assam", "guwahati", "dispur")),
    ("19", "West Bengal", ("west bengal", "kolkata", "calcutta", "siliguri", "howrah", "wb")),
    ("20", "Jharkhand", ("jharkhand", "ranchi", "jamshedpur", "dhanbad", "jh")),
    ("21", "Odisha", ("odisha", "orissa", "bhubaneswar", "cuttack", "od")),
    ("22", "Chhattisgarh", ("chhattisgarh", "raipur", "bilaspur", "cg")),
    ("23", "Madhya Pradesh", ("madhya pradesh", "bhopal", "indore", "jabalpur", "gwalior", "mp")),
    ("24", "Gujarat", ("gujarat", "ahmedabad", "surat", "vadodara", "rajkot", "gj")),
    ("27", "Maharashtra", ("maharashtra", "mumbai", "pune", "nagpur", "nashik", "thane", "mh")),
    ("29", "Karnataka", ("karnataka", "bengaluru", "bangalore", "mysore", "hubli", "ka")),
    ("30", "Goa", ("goa", "panaji", "margao")),
    ("32", "Kerala", ("kerala", "kochi", "cochin", "trivandrum", "kozhikode", "kl")),
    ("33", "Tamil Nadu", ("tamil nadu", "tamilnadu", "chennai", "coimbatore", "madurai", "tn")),
    ("34", "Puducherry", ("puducherry", "pondicherry")),
    ("36", "Telangana", ("telangana", "hyderabad", "warangal", "ts")),
    ("37", "Andhra Pradesh", ("andhra pradesh", "visakhapatnam", "vijayawada", "guntur", "ap")),
]


def _get_gemini_api_key() -> Optional[str]:
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if key:
        return key.strip()
    if os.path.exists(ENV_PATH):
        cfg = dotenv_values(ENV_PATH)
        key = cfg.get("GEMINI_API_KEY") or cfg.get("GOOGLE_API_KEY")
        if key:
            return key.strip()
    return None


def _match_indian_state(text: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    if not text or not str(text).strip():
        return None, None
    s = re.sub(r"[^a-z0-9& ]", " ", str(text).lower()).strip()
    if not s:
        return None, None
    # Exact canonical name first
    for code, name, _ in INDIAN_STATES:
        if s == name.lower() or name.lower() in s:
            return name, code
    # Alias / typo word match
    words = set(s.split())
    for code, name, aliases in INDIAN_STATES:
        for alias in aliases:
            if " " in alias:
                if alias in s:
                    return name, code
            elif alias in words or any(alias in w and len(alias) >= 4 for w in words):
                return name, code
    # Small edit-distance match for misspelled Chandigarh/Haryana/etc.
    for w in words:
        if len(w) >= 6:
            if w.startswith("chand"):
                return "Chandigarh", "04"
            if w.startswith("hary"):
                return "Haryana", "06"
            if w.startswith("himach"):
                return "Himachal Pradesh", "02"
            if w.startswith("punj"):
                return "Punjab", "03"
            if w.startswith("uttarak"):
                return "Uttarakhand", "05"
    return None, None


def _state_from_gstin(gstin: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    if not gstin or len(gstin) < 2:
        return None, None
    sc = gstin[:2]
    for code, name, _ in INDIAN_STATES:
        if code == sc:
            return name, code
    return None, sc


def _normalize_phone_with_warning(raw: Optional[str]) -> Tuple[str, Optional[str]]:
    if not raw or not str(raw).strip():
        return "", None
    digits = re.sub(r"\D", "", str(raw))
    if not digits:
        return "", None
    if len(digits) == 10:
        return digits, None
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:], None
    if len(digits) == 13 and digits.startswith("091"):
        return digits[3:], None
    if len(digits) == 11 and digits.startswith("0"):
        return digits[1:], None
    if len(digits) > 10:
        trimmed = digits[:10]
        return trimmed, f"Phone '{digits}' had {len(digits)} digits; trimmed to '{trimmed}' — please verify before completing."
    return digits, f"Phone '{digits}' has only {len(digits)} digits (10 digits required)."


def _extract_json(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def _deterministic_fallback_parse(raw_text: str) -> Dict[str, Any]:
    """Fast local parser if Gemini is unavailable or times out."""
    txt = " ".join((raw_text or "").strip().split())
    lower = txt.lower()

    gstin = None
    m_gstin = GSTIN_PATTERN.search(txt.upper())
    if m_gstin:
        gstin = m_gstin.group(1)

    # Extract phone (10-13 digits, optionally prefixed with +91)
    phone = None
    for m in re.finditer(r"(?:\+?91[\s\-]*)?\b0?\d{10,13}\b", txt):
        cand = re.sub(r"\D", "", m.group(0))
        if 10 <= len(cand) <= 13:
            phone = cand
            break

    # Extract GST percentage
    gst_rate = None
    m_gst = re.search(r"\bgst\s*[:@]?\s*(\d+(?:\.\d+)?)\s*%?", lower) or re.search(r"(\d+(?:\.\d+)?)\s*%\s*gst", lower)
    if m_gst:
        gst_rate = float(m_gst.group(1))

    # Extract total/base amount (ignore phone & GST rate digits)
    txt_no_phone_gst = txt
    if phone:
        txt_no_phone_gst = txt_no_phone_gst.replace(phone, " ")
    if m_gst:
        txt_no_phone_gst = re.sub(re.escape(m_gst.group(0)), " ", txt_no_phone_gst, flags=re.IGNORECASE)

    amount = None
    is_incl = True
    m_amt = re.search(
        r"\b(?:total\s*amount|grand\s*total|final\s*amount|bill\s*amount|total|amount|amt|rs\.?|inr|₹)\s*[:=\-]?\s*(\d+(?:\.\d+)?)",
        txt_no_phone_gst,
        flags=re.IGNORECASE,
    )
    if m_amt:
        amount = float(m_amt.group(1))
    else:
        nums = re.findall(r"\b\d+(?:\.\d+)?\b", txt_no_phone_gst)
        if nums:
            amount = float(nums[0])

    if re.search(r"\b(excl|excluding|before\s+gst|plus\s+gst|\+\s*gst|taxable)\b", lower):
        is_incl = False

    # From X to Y
    from_loc, to_loc = None, None
    m_route = re.search(r"\bfrom\s+([a-zA-Z& ]+?)\s+to\s+([a-zA-Z& ]+?)(?=\s+\d|\s+(?:upi|cash|card|neft|gst|total|amount)\b|$)", lower)
    if m_route:
        from_loc = m_route.group(1).strip()
        to_loc = m_route.group(2).strip()

    # Payment method
    pay_method = "Cash"
    if re.search(r"\b(upi|gpay|phonepe|paytm)\b", lower):
        pay_method = "UPI"
    elif re.search(r"\b(neft|rtgs|imps|bank)\b", lower):
        pay_method = "Bank Transfer"
    elif re.search(r"\b(card|pos)\b", lower):
        pay_method = "Card"
    elif re.search(r"\bcod\b", lower):
        pay_method = "COD"
    elif re.search(r"\bcredit\b", lower):
        pay_method = "Credit"
    elif re.search(r"\bcheque\b", lower):
        pay_method = "Cheque"

    # Bill prefix only if explicitly used as a series/prefix (avoid matching "gst 5%")
    prefix = None
    m_pref = re.search(
        r"\b(?:series|bill\s*(?:series|no)?|prefix)\s*[:=\-]?\s*(JGST|GST|SERVICE|SERV|AFN|MFN|BKR)\b|\b(JGST|GST|SERVICE|SERV|AFN|MFN|BKR)-",
        txt.upper(),
    )
    if m_pref:
        prefix = m_pref.group(1) or m_pref.group(2)

    # Explicit SKUs in raw text
    skus = SKU_PATTERN.findall(txt.upper())
    items = []
    if skus:
        for sk in skus:
            items.append({
                "sku_or_name": sk,
                "quantity": 1,
                "amount": amount if len(skus) == 1 else None,
                "is_tax_inclusive": is_incl,
                "gst_rate": gst_rate,
            })

    # Customer name: strip known structured tokens from start/leftover
    name_guess = txt
    for pat in (
        r"\b(?:total\s*amount|grand\s*total|final\s*amount|bill\s*amount|total|amount|amt|rs\.?|inr|₹)\s*[:=\-]?\s*\d+(?:\.\d+)?",
        r"\bgst\s*[:@]?\s*\d+(?:\.\d+)?\s*%?",
        r"\d+(?:\.\d+)?\s*%\s*gst",
        r"\bfrom\s+[a-zA-Z& ]+?\s+to\s+[a-zA-Z& ]+",
        r"(?:\+?91[\s\-]*)?\b0?\d{10,13}\b",
        r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b",
        r"\b(?:upi|gpay|phonepe|paytm|cash|card|neft|rtgs|bank|cod|credit|cheque|b2b|b2c)\b",
    ):
        name_guess = re.sub(pat, " ", name_guess, flags=re.IGNORECASE)
    for sk in skus:
        name_guess = re.sub(re.escape(sk), " ", name_guess, flags=re.IGNORECASE)
    name_clean = " ".join(name_guess.split()).strip(" ,.-:")
    customer_name = name_clean.title() if name_clean and len(name_clean) <= 60 else ""

    return {
        "customer_name": customer_name,
        "phone": phone,
        "gstin": gstin,
        "from_location": from_loc,
        "to_location": to_loc,
        "payment_method": pay_method,
        "invoice_prefix": prefix,
        "invoice_type": "B2B" if gstin else "B2C",
        "gst_rate": gst_rate,
        "total_amount": amount,
        "amount_is_tax_inclusive": is_incl,
        "items": items,
        "notes": None,
    }


def _call_gemini_bill_parser(raw_text: str) -> Optional[Dict[str, Any]]:
    api_key = _get_gemini_api_key()
    if not api_key:
        return None

    model = os.getenv("GEMINI_BILL_MODEL", "gemini-3.1-flash-lite")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    prompt = (
        "Extract Indian GST billing details from the raw cashier text below.\n"
        "Return ONLY valid JSON with these exact keys (use null when not stated):\n"
        "{\n"
        '  "customer_name": string or null (proper title case, fix obvious casing),\n'
        '  "phone": string or null (digits only from phone in text),\n'
        '  "gstin": string or null (15-char uppercase Indian GSTIN if present),\n'
        '  "address": string or null,\n'
        '  "from_location": string or null (origin city/state, correct obvious spelling typos like chandihar->Chandigarh),\n'
        '  "to_location": string or null (destination/buyer city/state, correct spelling typos),\n'
        '  "payment_method": "Cash" | "UPI" | "Card" | "Bank Transfer" | "COD" | "Credit" | "Cheque",\n'
        '  "invoice_type": "B2C" | "B2B" (B2B only if GSTIN present or B2B explicitly requested),\n'
        '  "invoice_prefix": string or null (e.g. "GST", "JGST", "SERVICE", "SERV" only if explicitly mentioned),\n'
        '  "warehouse_hint": string or null (e.g. "24/9", "150", "185", "VSHB" if mentioned),\n'
        '  "gst_rate": number or null (GST %, e.g. 5, 12, 18, 28),\n'
        '  "total_amount": number or null (bill total/amount if no per-item breakdown),\n'
        '  "amount_is_tax_inclusive": boolean (true if "total amount", "total", "final", "incl"; false if "before gst", "excl", "+ gst", "taxable"),\n'
        '  "vehicle_number": string or null,\n'
        '  "buyer_order_no": string or null,\n'
        '  "notes": string or null,\n'
        '  "items": [\n'
        '    {"sku_or_name": string, "quantity": integer, "amount": number or null, "is_tax_inclusive": boolean, "gst_rate": number or null}\n'
        "  ]\n"
        "}\n\n"
        "Rules:\n"
        "- ALWAYS extract any product SKU codes (such as JH4026, LG0831-1, CA0150, HM0755) or explicit product names with their quantity and price/amount into items[].\n"
        "- ONLY leave items empty [] if NO SKU or product item is mentioned (e.g. only customer name, total amount, GST%, and route/location).\n"
        "- Do NOT include phone numbers or GST percentages inside customer_name.\n\n"
        f"Raw text:\n{raw_text}"
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.0,
            "maxOutputTokens": 1024,
            "responseMimeType": "application/json",
        },
    }

    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.post(url, params={"key": api_key}, json=payload)
        if resp.status_code >= 400:
            logger.warning("Gemini AI bill parser error (%s): %s", resp.status_code, resp.text[:250])
            return None
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts") or []
        text_out = "".join(p.get("text", "") for p in parts if "text" in p)
        if not text_out.strip():
            return None
        parsed = _extract_json(text_out)
        if isinstance(parsed, dict):
            return parsed
    except Exception as exc:
        logger.warning("Gemini AI bill parser fallback triggered: %s", exc)
    return None


def _get_or_create_service_item(db: Session, company_id: int) -> Product:
    svc = (
        db.query(Product)
        .filter(Product.company_id == company_id, Product.sku == "SERVICE CHARGE")
        .first()
    )
    if svc:
        return svc
    svc = Product(
        company_id=company_id,
        sku="SERVICE CHARGE",
        name="SERVICE CHARGE",
        category="SERV",
        unit="SERV",
        hsn="9987",
        item_rate=0.0,
        default_gst_rate=18.0,
        status="Active",
    )
    db.add(svc)
    db.flush()
    return svc


def _match_catalog_product(db: Session, company_id: int, query_text: str) -> Optional[Product]:
    q = (query_text or "").strip()
    if not q:
        return None
    # 1. Exact SKU (case-insensitive, variant-preserving)
    exact = (
        db.query(Product)
        .filter(Product.company_id == company_id, func.upper(Product.sku) == q.upper())
        .first()
    )
    if exact:
        return exact
    # 2. Extracted standard SKU pattern
    m = SKU_PATTERN.search(q.upper())
    if m:
        by_sku = (
            db.query(Product)
            .filter(Product.company_id == company_id, func.upper(Product.sku) == m.group(0))
            .first()
        )
        if by_sku:
            return by_sku
    # 3. Name match only for specific multi-char product queries
    if len(q) >= 3 and q.upper() not in ("SERVICE", "SERVICE CHARGE", "CHARGES", "FREIGHT", "DELIVERY"):
        by_name = (
            db.query(Product)
            .filter(
                Product.company_id == company_id,
                Product.name.ilike(f"%{q}%"),
                func.coalesce(Product.status, "Active") == "Active",
            )
            .order_by(func.length(Product.name).asc())
            .first()
        )
        if by_name:
            return by_name
    return None


class PosAiBillService:
    @staticmethod
    def parse_raw_text(
        db: Session,
        company_id: int,
        raw_text: str,
        service_mode: bool = False,
        current_prefix: Optional[str] = None,
        selected_warehouse_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        from app.api.routers.pos import (
            _resolve_default_warehouse,
            _resolve_chd_pool_warehouses,
            _short_chd_label,
            _get_latest_purchase_rates,
        )

        text_clean = (raw_text or "").strip()
        if not text_clean:
            raise ValueError("Please enter bill details text to parse.")

        ai_data = _call_gemini_bill_parser(text_clean)
        parser_used = "gemini" if ai_data is not None else "fallback"
        if ai_data is None:
            ai_data = _deterministic_fallback_parse(text_clean)

        warnings: List[str] = []

        # Seller company state
        settings = db.query(CompanySettings).filter(CompanySettings.company_id == company_id).first()
        company = db.query(Company).filter(Company.id == company_id).first()
        seller_state = (settings.state if settings and settings.state else "Chandigarh")
        seller_state_code = (settings.state_code if settings and settings.state_code else "04")

        # Customer name & phone
        cust_name = str(ai_data.get("customer_name") or "").strip()
        clean_mobile, phone_warn = _normalize_phone_with_warning(ai_data.get("phone"))
        if phone_warn:
            warnings.append(phone_warn)

        gstin_raw = str(ai_data.get("gstin") or "").strip().upper() or None
        invoice_type = "B2B" if (gstin_raw or str(ai_data.get("invoice_type") or "").upper() == "B2B") else "B2C"

        # State / Place of Supply
        to_state, to_sc = _match_indian_state(ai_data.get("to_location"))
        from_state, from_sc = _match_indian_state(ai_data.get("from_location"))
        if not to_state and gstin_raw:
            to_state, to_sc = _state_from_gstin(gstin_raw)

        # Match existing customer if name or 10-digit mobile matches
        matched_cust = None
        if clean_mobile and len(clean_mobile) == 10:
            matched_cust = (
                db.query(Customer)
                .filter(Customer.company_id == company_id, Customer.mobile == clean_mobile)
                .first()
            )
        if not matched_cust and cust_name:
            matched_cust = (
                db.query(Customer)
                .filter(Customer.company_id == company_id, func.lower(Customer.name) == cust_name.lower())
                .first()
            )

        buyer_state = to_state or (matched_cust.state if matched_cust and matched_cust.state else None) or from_state or seller_state
        buyer_sc = to_sc or (matched_cust.state_code if matched_cust and matched_cust.state_code else None) or from_sc or seller_state_code
        place_of_supply = to_state or (matched_cust.place_of_supply if matched_cust and matched_cust.place_of_supply else None) or buyer_state

        is_inter_state = bool(seller_state_code and buyer_sc and seller_state_code != buyer_sc)

        # Resolve warehouse (honor hint like "150", "24/9", "VSHB" if present, else default)
        default_wh = _resolve_default_warehouse(db, company_id)
        chosen_wh_id = selected_warehouse_id or (default_wh.id if default_wh else None)
        wh_hint = str(ai_data.get("warehouse_hint") or "").strip().upper()
        if wh_hint:
            active_whs = (
                db.query(Warehouse)
                .filter(Warehouse.company_id == company_id, Warehouse.status == WarehouseStatus.ACTIVE)
                .all()
            )
            matched_wh = next(
                (w for w in active_whs if wh_hint in (w.code or "").upper() or wh_hint in (w.name or "").upper()),
                None,
            )
            if matched_wh:
                chosen_wh_id = matched_wh.id

        # Build cart lines
        raw_items = ai_data.get("items") or []
        # Ensure explicit catalog SKUs mentioned in raw text are never dropped even if LLM leaves items empty
        if not raw_items:
            no_gstin_txt = GSTIN_PATTERN.sub(" ", text_clean.upper())
            explicit_skus = []
            for sk in SKU_PATTERN.findall(no_gstin_txt):
                if sk not in explicit_skus:
                    explicit_skus.append(sk)
            for sk in explicit_skus:
                m_qty = re.search(rf"\b(\d+)\s*(?:x|pcs|pc|qty|nos)?\s*{re.escape(sk)}\b", no_gstin_txt, flags=re.IGNORECASE)
                raw_items.append({
                    "sku_or_name": sk,
                    "quantity": int(m_qty.group(1)) if m_qty else 1,
                    "amount": ai_data.get("total_amount") if len(explicit_skus) == 1 else None,
                    "is_tax_inclusive": ai_data.get("amount_is_tax_inclusive", True),
                    "gst_rate": ai_data.get("gst_rate"),
                })
        global_gst = ai_data.get("gst_rate")
        global_total = ai_data.get("total_amount")
        global_is_incl = ai_data.get("amount_is_tax_inclusive", True)

        built_items: List[Dict[str, Any]] = []
        matched_products: List[Product] = []

        # Attempt to resolve explicit items
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            q_sku = str(it.get("sku_or_name") or "").strip()
            qty = max(1, int(it.get("quantity") or 1))
            prod = _match_catalog_product(db, company_id, q_sku)
            if not prod:
                # If only a generic service label or empty, fall through to service item below
                if q_sku and q_sku.upper() not in ("SERVICE", "SERVICE CHARGE", "CHARGES", "FREIGHT", "DELIVERY", "BILL"):
                    warnings.append(f"Item '{q_sku}' not found in catalog — billed as Service Charge.")
                continue
            matched_products.append(prod)

            gst_rate = float(
                it.get("gst_rate")
                if it.get("gst_rate") is not None
                else (global_gst if global_gst is not None else (prod.default_gst_rate if prod.default_gst_rate is not None else 18.0))
            )
            raw_amt = it.get("amount")
            is_incl = bool(it.get("is_tax_inclusive", global_is_incl))
            if raw_amt is not None and float(raw_amt) > 0:
                amt_val = float(raw_amt)
                if is_incl:
                    taxable = round(amt_val / (1.0 + gst_rate / 100.0), 2)
                    unit_excl = round(taxable / qty, 2)
                    tax_amt = round(amt_val - taxable, 2)
                else:
                    unit_excl = round(amt_val / qty, 2)
                    taxable = round(qty * unit_excl, 2)
                    tax_amt = round(taxable * (gst_rate / 100.0), 2)
            else:
                unit_excl = round(float(prod.item_rate or 0.0), 2)
                taxable = round(qty * unit_excl, 2)
                tax_amt = round(taxable * (gst_rate / 100.0), 2)

            cgst = 0.0 if is_inter_state else round(tax_amt / 2.0, 2)
            sgst = 0.0 if is_inter_state else round(tax_amt - cgst, 2)
            igst = tax_amt if is_inter_state else 0.0
            line_total = round(taxable + cgst + sgst + igst, 2)

            built_items.append({
                "prod": prod,
                "quantity": qty,
                "selling_price": unit_excl,
                "gst_rate": gst_rate,
                "taxable_amount": taxable,
                "cgst": cgst,
                "sgst": sgst,
                "igst": igst,
                "line_total": line_total,
            })

        # Fallback: single SERVICE CHARGE line when no catalog SKU matched
        if not built_items:
            svc_prod = _get_or_create_service_item(db, company_id)
            matched_products.append(svc_prod)
            gst_rate = float(global_gst if global_gst is not None else (svc_prod.default_gst_rate if svc_prod.default_gst_rate is not None else 18.0))
            amt_val = float(global_total or 0.0)
            if amt_val > 0:
                if global_is_incl:
                    taxable = round(amt_val / (1.0 + gst_rate / 100.0), 2)
                    unit_excl = taxable
                    tax_amt = round(amt_val - taxable, 2)
                else:
                    unit_excl = round(amt_val, 2)
                    taxable = unit_excl
                    tax_amt = round(taxable * (gst_rate / 100.0), 2)
            else:
                unit_excl = 0.0
                taxable = 0.0
                tax_amt = 0.0
                warnings.append("No bill amount was detected — please enter Rate before completing.")

            cgst = 0.0 if is_inter_state else round(tax_amt / 2.0, 2)
            sgst = 0.0 if is_inter_state else round(tax_amt - cgst, 2)
            igst = tax_amt if is_inter_state else 0.0
            line_total = round(taxable + cgst + sgst + igst, 2)

            built_items.append({
                "prod": svc_prod,
                "quantity": 1,
                "selling_price": unit_excl,
                "gst_rate": gst_rate,
                "taxable_amount": taxable,
                "cgst": cgst,
                "sgst": sgst,
                "igst": igst,
                "line_total": line_total,
            })

        # Hydrate warehouse stocks & cashier-only buy rates for matched catalog products
        chd_pool = _resolve_chd_pool_warehouses(db, company_id)
        chd_stock_map: Dict[Tuple[int, int], int] = {}
        non_svc_ids = [p.id for p in matched_products if p.sku != "SERVICE CHARGE" and p.category != "SERV"]
        if chd_pool and non_svc_ids:
            inv_rows = (
                db.query(Inventory.product_id, Inventory.warehouse_id, func.coalesce(Inventory.available_qty, 0))
                .filter(
                    Inventory.company_id == company_id,
                    Inventory.warehouse_id.in_([w.id for w in chd_pool]),
                    Inventory.product_id.in_(non_svc_ids),
                )
                .all()
            )
            for pid, wid, aq in inv_rows:
                chd_stock_map[(pid, wid)] = int(aq or 0)

        purchase_rates = _get_latest_purchase_rates(
            db,
            company_id,
            product_ids=non_svc_ids,
            skus=[p.sku for p in matched_products if p.sku and p.sku != "SERVICE CHARGE"],
        )

        cart_items: List[Dict[str, Any]] = []
        for entry in built_items:
            p = entry["prod"]
            is_svc = p.sku == "SERVICE CHARGE" or p.category in ("SERV", "SERVICE") or p.hsn == "9987"
            wh_stocks = []
            combined_chd = 0
            line_wh_id = None if is_svc else chosen_wh_id
            avail_stock = 999999 if is_svc else 0

            if not is_svc and chd_pool:
                for cw in chd_pool:
                    qv = chd_stock_map.get((p.id, cw.id), 0)
                    if qv > 0:
                        combined_chd += qv
                    wh_stocks.append({
                        "warehouse_id": cw.id,
                        "code": cw.code,
                        "label": _short_chd_label(cw),
                        "available_stock": qv,
                    })
                sel = next((ws for ws in wh_stocks if ws["warehouse_id"] == line_wh_id), None)
                avail_stock = sel["available_stock"] if sel else combined_chd
                if avail_stock <= 0:
                    in_stk = next((ws for ws in wh_stocks if ws["available_stock"] > 0), None)
                    if in_stk:
                        line_wh_id = in_stk["warehouse_id"]
                        avail_stock = in_stk["available_stock"]

            cost_info = purchase_rates.get((p.sku or "").strip().upper(), {})
            cart_items.append({
                "product_id": p.id,
                "sku": p.sku,
                "product_name": p.name,
                "name": p.name,
                "hsn_sac": p.hsn or ("9987" if is_svc else ""),
                "unit": p.unit or ("SERV" if is_svc else "PCS"),
                "pack_grade": "SERV" if is_svc else (p.category or ""),
                "warehouse_id": line_wh_id,
                "warehouse_stocks": wh_stocks,
                "combined_available_stock": 999999 if is_svc else (combined_chd if wh_stocks else avail_stock),
                "available_stock": avail_stock,
                "quantity": entry["quantity"],
                "selling_price": entry["selling_price"],
                "discount_percent": 0,
                "discount": 0.0,
                "gst_rate": entry["gst_rate"],
                "gst_needs_confirmation": False,
                "taxable_amount": entry["taxable_amount"],
                "cgst": entry["cgst"],
                "sgst": entry["sgst"],
                "igst": entry["igst"],
                "line_total": entry["line_total"],
                "purchase_rate": cost_info.get("purchase_rate"),
                "purchase_gst_pct": cost_info.get("purchase_gst_pct"),
                "purchase_rate_source": cost_info.get("purchase_rate_source"),
            })

        # Resolve Bill Series prefix cleanly
        only_service = all(it["sku"] == "SERVICE CHARGE" or it["hsn_sac"] == "9987" for it in cart_items)
        comp_code = (company.code or "").strip().upper() if company else ""
        explicit_pref = str(ai_data.get("invoice_prefix") or "").strip().upper() or None
        if explicit_pref:
            resolved_prefix = explicit_pref
        elif service_mode or (only_service and comp_code != "BKR"):
            resolved_prefix = "SERVICE"
        elif only_service and comp_code == "BKR":
            resolved_prefix = "SERV"
        else:
            resolved_prefix = (current_prefix or "GST").strip().upper()

        total_taxable = round(sum(it["taxable_amount"] for it in cart_items), 2)
        total_cgst = round(sum(it["cgst"] for it in cart_items), 2)
        total_sgst = round(sum(it["sgst"] for it in cart_items), 2)
        total_igst = round(sum(it["igst"] for it in cart_items), 2)
        total_tax = round(total_cgst + total_sgst + total_igst, 2)
        grand_total = round(sum(it["line_total"] for it in cart_items), 2)

        delivery_note = None
        if from_state or to_state:
            f_lbl = str(ai_data.get("from_location") or from_state or seller_state).strip().title()
            t_lbl = str(ai_data.get("to_location") or to_state or buyer_state).strip().title()
            if to_state and from_state:
                delivery_note = f"{from_state} to {to_state}"
            elif f_lbl or t_lbl:
                delivery_note = f"{f_lbl} to {t_lbl}".strip()

        can_auto_submit = bool(
            cart_items
            and grand_total > 0
            and (not clean_mobile or len(clean_mobile) == 10)
            and (invoice_type != "B2B" or (gstin_raw and GSTIN_PATTERN.match(gstin_raw) and (cust_name or matched_cust)))
        )

        return {
            "parser_used": parser_used,
            "can_auto_submit": can_auto_submit,
            "warnings": warnings,
            "invoice_type": invoice_type,
            "invoice_prefix": resolved_prefix,
            "warehouse_id": chosen_wh_id,
            "payment_method": str(ai_data.get("payment_method") or "Cash"),
            "is_inter_state": is_inter_state,
            "only_service": only_service,
            "customer": {
                "name": (matched_cust.name if matched_cust else cust_name) or "",
                "mobile": clean_mobile or (matched_cust.mobile if matched_cust else "") or "",
                "gstin": gstin_raw or (matched_cust.gstin if matched_cust and invoice_type == "B2B" else "") or "",
                "address": str(ai_data.get("address") or (matched_cust.address if matched_cust else "") or ""),
                "state": buyer_state,
                "state_code": buyer_sc,
                "place_of_supply": place_of_supply,
                "email": (matched_cust.email if matched_cust else "") or "",
                "phone": (matched_cust.phone if matched_cust else "") or "",
            },
            "invoice_info": {
                "buyer_order_no": str(ai_data.get("buyer_order_no") or ""),
                "vehicle_number": str(ai_data.get("vehicle_number") or ""),
                "delivery_note": delivery_note or str(ai_data.get("notes") or ""),
                "destination": to_state or "",
            },
            "items": cart_items,
            "totals": {
                "taxable": total_taxable,
                "cgst": total_cgst,
                "sgst": total_sgst,
                "igst": total_igst,
                "tax": total_tax,
                "grand": grand_total,
            },
        }
