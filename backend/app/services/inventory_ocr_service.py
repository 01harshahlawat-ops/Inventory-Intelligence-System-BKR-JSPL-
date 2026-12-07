import base64
import csv
import io
import json
import logging
import mimetypes
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import httpx
from dotenv import dotenv_values
from sqlalchemy.orm import Session

from app.models.schema import Inventory, Product, Warehouse, WarehouseStatus

logger = logging.getLogger(__name__)

# AGENTS.md standard SKU pattern: 2 alphabetic chars followed by 4+ digits, optionally hyphen/alnum suffix
SKU_PATTERN = re.compile(r"\b[A-Za-z]{2}\d{4}[0-9A-Za-z\-]*\b")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic"}
SPREADSHEET_EXTS = {".xlsx", ".xls", ".csv"}
PDF_EXTS = {".pdf"}

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ENV_PATH = os.path.join(BASE_DIR, ".env")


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


def _norm_sku(val: Optional[str]) -> str:
    if not val:
        return ""
    return " ".join(str(val).strip().upper().split())


def _parse_row_date(val: Optional[str]) -> Optional[datetime]:
    s = str(val or "").strip()
    if not s or s.lower() in ("nan", "none", "null"):
        return None
    for fmt in (
        "%d %b %y", "%d %b %Y", "%d %B %y", "%d %B %Y",
        "%Y-%m-%d", "%Y-%m-%d %H:%M:%S",
        "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y",
        "%m/%d/%Y", "%m-%d-%Y",
    ):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _safe_int_qty(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        return None
    try:
        if isinstance(val, str):
            cleaned = re.sub(r"[^\d.\-]", "", val.strip())
            if not cleaned or cleaned in ("-", "."):
                return None
            num = float(cleaned)
        else:
            num = float(val)
        return int(round(num))
    except (ValueError, TypeError):
        return None


def _extract_json_from_gemini_text(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def _spreadsheet_to_text_for_llm(file_bytes: bytes, ext: str, max_chars: int = 35000) -> str:
    parts: List[str] = []
    if ext == ".csv":
        decoded = file_bytes.decode("utf-8", errors="replace")
        reader = csv.reader(io.StringIO(decoded))
        rows = list(reader)
        parts.append("Sheet: CSV")
        for idx, row in enumerate(rows[:300], start=1):
            if any(str(c).strip() for c in row):
                parts.append(f"Row {idx}: " + " | ".join(str(c).strip() for c in row))
    else:
        import pandas as pd
        xl = pd.ExcelFile(io.BytesIO(file_bytes))
        for sheet_name in xl.sheet_names[:5]:
            df = xl.parse(sheet_name, header=None, dtype=str)
            parts.append(f"Sheet: {sheet_name}")
            for idx, row in enumerate(df.head(300).itertuples(index=False, name=None), start=1):
                cells = [str(c).strip() if c is not None and str(c).lower() != "nan" else "" for c in row]
                if any(cells):
                    parts.append(f"Row {idx}: " + " | ".join(cells))
    joined = "\n".join(parts)
    return joined[:max_chars]


class InventoryOCRService:
    """
    Extracts SKU + quantity inventory records from xlsx, csv, pdf, and handwritten/photo images
    using strict spreadsheet parsing when clean and Gemini API OCR for unstructured/visual files.
    Enforces strict SKU variant isolation (AGENTS.md): never merges base SKUs with suffixed variants.
    """

    @staticmethod
    def _call_gemini(
        parts: List[Dict[str, Any]],
        user_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        api_key = _get_gemini_api_key()
        if not api_key:
            raise ValueError(
                "Document scanner service is not configured on the server. Please contact your administrator."
            )

        hint_section = f"\nUser hint/context about this file: {user_hint.strip()}\n" if user_hint and user_hint.strip() else ""
        prompt = (
            "You are a precision warehouse inventory OCR & data extraction assistant.\n"
            "Extract all product inventory line items from the provided document (PDF, handwritten ledger, photo, or spreadsheet).\n"
            f"{hint_section}"
            "Strict rules:\n"
            "1. SKU extraction: Look carefully for SKU codes matching patterns like 2 letters + 4 or more digits + optional suffix (e.g., LG0831, LG0831-1, HM0502-P, JH4007, AC12345). Preserve exact suffixes like '-1', '-2', '-P' — NEVER drop or alter suffixes.\n"
            "2. Handwriting & tables: Read handwritten digits and crossed-out corrections carefully; use the final intended quantity. If quantity is unclear or illegible, set quantity to null and note why.\n"
            "3. Metadata clues: If the document mentions a warehouse/location name (e.g. 'Chandigarh', 'WH-01', 'Zirakpur', 'FC'), stock action ('opening stock', 'closing count', 'physical stock', 'inward', 'purchase', 'dispatch', 'deduct', 'sold'), reference/slip number, or date, extract them.\n"
            "4. Ignore summary/total rows (e.g. 'Grand Total', 'Total Qty').\n\n"
            "Return ONLY valid JSON matching this schema:\n"
            "{\n"
            '  "detected_warehouse": string or null,\n'
            '  "detected_mode_hint": "ADD" | "REPLACE" | "DEDUCT" | null,\n'
            '  "detected_reference": string or null,\n'
            '  "detected_date": string or null,\n'
            '  "summary_notes": string or null,\n'
            '  "items": [\n'
            "    {\n"
            '      "raw_text": string,\n'
            '      "extracted_sku": string or null,\n'
            '      "product_name": string or null,\n'
            '      "quantity": integer or null,\n'
            '      "row_date": string or null,\n'
            '      "counted_by": string or null,\n'
            '      "confidence": "high" | "medium" | "low",\n'
            '      "notes": string or null\n'
            "    }\n"
            "  ]\n"
            "}"
        )

        model = os.getenv("GEMINI_OCR_MODEL", "gemini-3.5-flash")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [{"parts": [{"text": prompt}] + parts}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 65536,
                "responseMimeType": "application/json",
            },
        }

        try:
            with httpx.Client(timeout=90.0) as client:
                resp = client.post(url, params={"key": api_key}, json=payload)
        except httpx.TimeoutException as exc:
            raise ValueError("Document scan timed out while reading the file. Please try a clearer or smaller file.") from exc
        except httpx.RequestError as exc:
            raise ValueError("Document scanner service is temporarily unreachable. Please try again.") from exc

        if resp.status_code >= 400:
            logger.error("Document scanner upstream error (%s): %s", resp.status_code, resp.text[:400])
            raise ValueError("Unable to extract data from this document. Please ensure the file is legible and try again.")

        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise ValueError("No readable inventory lines were detected in this file.")
        raw_parts = candidates[0].get("content", {}).get("parts") or []
        text_out = "".join(p.get("text", "") for p in raw_parts if "text" in p)
        if not text_out.strip():
            raise ValueError("No inventory data could be extracted from this file.")

        try:
            parsed = _extract_json_from_gemini_text(text_out)
        except json.JSONDecodeError as exc:
            logger.warning("Failed to parse structured JSON output: %s", text_out[:500])
            raise ValueError("Could not parse structured line items from this document. Please retry.") from exc

        if not isinstance(parsed, dict) or not isinstance(parsed.get("items"), list):
            raise ValueError("Extracted document payload did not contain an items list.")
        return parsed

    @staticmethod
    def _load_company_context(db: Session, company_id: int) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
        warehouses = (
            db.query(Warehouse)
            .filter(Warehouse.company_id == company_id, Warehouse.status == WarehouseStatus.ACTIVE)
            .order_by(Warehouse.id.asc())
            .all()
        )
        wh_list = [
            {
                "id": w.id,
                "name": w.name,
                "code": w.code,
                "warehouse_type": w.warehouse_type.value if hasattr(w.warehouse_type, "value") else str(w.warehouse_type),
            }
            for w in warehouses
        ]

        inv_rows = db.query(Inventory).filter(Inventory.company_id == company_id).all()
        stock_by_product: Dict[int, Dict[str, int]] = {}
        for inv in inv_rows:
            pid_map = stock_by_product.setdefault(inv.product_id, {})
            pid_map[str(inv.warehouse_id)] = int(inv.current_qty or 0)

        products = (
            db.query(Product)
            .filter(Product.company_id == company_id)
            .order_by(Product.sku.asc())
            .all()
        )
        catalog: List[Dict[str, Any]] = []
        sku_map: Dict[str, Dict[str, Any]] = {}
        for p in products:
            norm = _norm_sku(p.sku)
            entry = {
                "id": p.id,
                "sku": p.sku,
                "name": p.name,
                "brand": p.brand or "",
                "barcode": p.barcode or "",
                "stock_by_warehouse": stock_by_product.get(p.id, {}),
            }
            catalog.append(entry)
            if norm:
                sku_map[norm] = entry
        return wh_list, sku_map, catalog

    @staticmethod
    def _parse_structured_table(rows: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        if not rows:
            return [], {}
        fieldnames = list(rows[0].keys())
        col_map = {str(c).lower().strip(): c for c in fieldnames if c is not None}

        def find_col(names):
            for n in names:
                if n in col_map:
                    return col_map[n]
            return None

        sku_col = find_col(("sku", "item sku", "product sku", "seller sku", "item_sku"))
        code_col = find_col(("item code", "item_code", "part no", "part code", "model", "code", "article", "product code"))
        desc_col = find_col(("item name", "product name", "description", "title", "item description", "product"))
        brand_col = find_col(("brand", "make", "company"))
        qty_col = find_col(("quantity", "qty", "stock", "count", "current_qty", "closing stock", "opening stock"))
        wh_col = find_col(("godown", "warehouse", "location", "fc"))
        date_col = find_col(("date", "counted date"))
        counted_col = find_col(("counted by", "counted_by", "user", "person"))

        if not qty_col or not (sku_col or code_col or desc_col):
            return [], {}

        items: List[Dict[str, Any]] = []
        detected_wh = None
        detected_date = None

        for r in rows:
            sku_v = str(r.get(sku_col) or "").strip() if sku_col else ""
            code_v = str(r.get(code_col) or "").strip() if code_col else ""
            desc_v = str(r.get(desc_col) or "").strip() if desc_col else ""
            brand_v = str(r.get(brand_col) or "").strip() if brand_col else ""
            date_v = str(r.get(date_col) or "").strip() if date_col else ""
            counted_v = str(r.get(counted_col) or "").strip() if counted_col else ""
            for v_name in ("nan", "none", "null"):
                if sku_v.lower() == v_name:
                    sku_v = ""
                if code_v.lower() == v_name:
                    code_v = ""
                if desc_v.lower() == v_name:
                    desc_v = ""
                if brand_v.lower() == v_name:
                    brand_v = ""
                if date_v.lower() == v_name:
                    date_v = ""
                if counted_v.lower() == v_name:
                    counted_v = ""

            if not (sku_v or code_v or desc_v):
                continue

            if not detected_wh and wh_col:
                wv = str(r.get(wh_col) or "").strip()
                if wv and wv.lower() not in ("nan", "none"):
                    detected_wh = wv
            if not detected_date and date_v:
                detected_date = date_v

            raw_parts = [p for p in (brand_v, sku_v, code_v, desc_v) if p]
            items.append({
                "raw_text": " | ".join(raw_parts),
                "extracted_sku": sku_v or code_v,
                "item_code": code_v,
                "brand": brand_v,
                "product_name": desc_v or (f"{brand_v} {code_v}".strip() if brand_v and code_v else None),
                "quantity": _safe_int_qty(r.get(qty_col)),
                "row_date": date_v or None,
                "counted_by": counted_v or None,
                "confidence": "high",
                "notes": None,
            })

        meta = {}
        if detected_wh:
            meta["detected_warehouse"] = detected_wh
        if detected_date:
            meta["detected_date"] = detected_date
        return items, meta

    @staticmethod
    def _match_item_strict(
        extracted_sku: Optional[str],
        raw_text: Optional[str],
        product_name: Optional[str],
        sku_map: Dict[str, Dict[str, Any]],
        catalog: List[Dict[str, Any]],
        item_code: Optional[str] = None,
        brand: Optional[str] = None,
    ) -> Tuple[Optional[Dict[str, Any]], str, List[Dict[str, str]]]:
        """
        Strict SKU variant isolation (AGENTS.md):
        1. Exact normalized SKU match from extracted_sku.
        2. Regex SKU pattern match from raw_text / product_name against exact catalog SKUs.
        3. Unique Item Code / Part Number lookup scoped by Brand when SKU column is absent/empty.
        4. Never silently collapse `-1` variant into base SKU. Provide manual suggestions instead.
        """
        candidates: List[str] = []
        if extracted_sku:
            candidates.append(_norm_sku(extracted_sku))

        for txt in (extracted_sku, raw_text, product_name):
            if not txt:
                continue
            for m in SKU_PATTERN.findall(str(txt)):
                norm_m = _norm_sku(m)
                if norm_m and norm_m not in candidates:
                    candidates.append(norm_m)

        for cand in candidates:
            if cand in sku_map:
                return sku_map[cand], cand, []

        # Part / Item-Code match (e.g. BRAND=GARDENA, ITEM CODE=18301 -> LG0735)
        code_str = (item_code or "").strip()
        if not code_str and extracted_sku and re.fullmatch(r"\d{2,8}", str(extracted_sku).strip()):
            code_str = str(extracted_sku).strip()

        part_matches: List[Dict[str, Any]] = []
        if code_str:
            part_pat = re.compile(rf"(?<!\d)0*{re.escape(code_str)}(?:-\d+)?(?!\d)", re.IGNORECASE)
            brand_up = (brand or "").strip().upper()
            for entry in catalog:
                bc = (entry.get("barcode") or "").strip()
                pname = entry.get("name") or ""
                # Strip leading SKU prefix from product name so SKU digits don't collide with part codes
                pname_body = re.sub(r"^[A-Za-z]{2}\d+[0-9A-Za-z\-]*\s+", "", pname)
                if bc == code_str or part_pat.search(pname_body):
                    if brand_up:
                        ebrand = (entry.get("brand") or "").upper()
                        ename_up = pname.upper()
                        if brand_up not in ebrand and brand_up not in ename_up:
                            continue
                    part_matches.append(entry)

            non_mrg = [m for m in part_matches if "-MRG-" not in (m.get("sku") or "").upper()]
            if non_mrg:
                part_matches = non_mrg

            if len(part_matches) == 1:
                return part_matches[0], code_str, []

        # Build helpful manual suggestions without auto-selecting across variants or ambiguous codes
        suggestions: List[Dict[str, Any]] = []
        seen_skus = set()
        for pm in part_matches[:5]:
            seen_skus.add(pm["sku"])
            suggestions.append({"sku": pm["sku"], "name": pm["name"], "_score": 100})

        search_tokens = set(re.findall(r"[A-Za-z0-9]{2,}", f"{extracted_sku or ''} {code_str} {product_name or ''} {raw_text or ''}".upper()))
        for entry in catalog:
            c_norm = _norm_sku(entry["sku"])
            name_upper = (entry["name"] or "").upper()
            score = 0
            for cand in candidates:
                if cand and (c_norm.startswith(cand) or cand.startswith(c_norm)):
                    score += 5
            for tok in search_tokens:
                if tok in c_norm:
                    score += 3
                elif len(tok) >= 3 and tok in name_upper:
                    score += 1
            if score > 0 and entry["sku"] not in seen_skus:
                seen_skus.add(entry["sku"])
                suggestions.append({"sku": entry["sku"], "name": entry["name"], "_score": score})

        suggestions.sort(key=lambda x: x["_score"], reverse=True)
        clean_suggestions = [{"sku": s["sku"], "name": s["name"]} for s in suggestions[:5]]
        detected_sku = candidates[0] if candidates else (code_str or extracted_sku or "")
        return None, detected_sku, clean_suggestions

    @staticmethod
    def parse_and_match(
        db: Session,
        company_id: int,
        file_bytes: bytes,
        filename: str,
        user_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        ext = os.path.splitext(filename or "")[1].lower()
        wh_list, sku_map, catalog = InventoryOCRService._load_company_context(db, company_id)

        source_method = "document_scanner"
        doc_meta: Dict[str, Any] = {
            "detected_warehouse": None,
            "detected_mode_hint": None,
            "detected_reference": None,
            "detected_date": None,
            "summary_notes": None,
        }
        raw_items: List[Dict[str, Any]] = []

        if ext == ".csv" and not (user_hint and user_hint.strip()):
            try:
                decoded = file_bytes.decode("utf-8-sig", errors="replace")
                reader = csv.DictReader(io.StringIO(decoded))
                parsed_items, meta_clues = InventoryOCRService._parse_structured_table(list(reader))
                if parsed_items:
                    source_method = "structured_spreadsheet"
                    raw_items = parsed_items
                    doc_meta.update(meta_clues)
            except Exception as exc:
                logger.info("Structured CSV parse fallback to document scanner for %s: %s", filename, exc)
                raw_items = []
        elif ext in (".xlsx", ".xls") and not (user_hint and user_hint.strip()):
            try:
                import pandas as pd
                df = pd.read_excel(io.BytesIO(file_bytes), dtype=str)
                parsed_items, meta_clues = InventoryOCRService._parse_structured_table(df.to_dict("records"))
                if parsed_items:
                    source_method = "structured_spreadsheet"
                    raw_items = parsed_items
                    doc_meta.update(meta_clues)
            except Exception as exc:
                logger.info("Structured Excel parse fallback to document scanner for %s: %s", filename, exc)
                raw_items = []

        if not raw_items:
            if ext in SPREADSHEET_EXTS:
                sheet_text = _spreadsheet_to_text_for_llm(file_bytes, ext)
                if not sheet_text.strip():
                    raise ValueError("The uploaded spreadsheet appears to be empty.")
                llm_res = InventoryOCRService._call_gemini(
                    [{"text": f"Spreadsheet filename: {filename}\n\n{sheet_text}"}],
                    user_hint=user_hint,
                )
            elif ext in PDF_EXTS or ext in IMAGE_EXTS:
                mime_type, _ = mimetypes.guess_type(filename)
                if ext == ".pdf":
                    mime_type = "application/pdf"
                elif ext in (".jpg", ".jpeg"):
                    mime_type = "image/jpeg"
                elif not mime_type:
                    mime_type = f"image/{ext.lstrip('.') or 'png'}"
                b64 = base64.b64encode(file_bytes).decode("ascii")
                llm_res = InventoryOCRService._call_gemini(
                    [{"inline_data": {"mime_type": mime_type, "data": b64}}],
                    user_hint=user_hint,
                )
            else:
                raise ValueError(
                    f"Unsupported file format '{ext or 'unknown'}'. Supported formats: .xlsx, .xls, .csv, .pdf, and images (.png, .jpg, .jpeg, .webp)."
                )

            source_method = "document_scanner"
            doc_meta = {
                "detected_warehouse": llm_res.get("detected_warehouse"),
                "detected_mode_hint": llm_res.get("detected_mode_hint"),
                "detected_reference": llm_res.get("detected_reference"),
                "detected_date": llm_res.get("detected_date"),
                "summary_notes": llm_res.get("summary_notes"),
            }
            raw_items = llm_res.get("items") or []

        # Suggest best matching warehouse if Gemini detected one
        suggested_warehouse_id = None
        wh_hint = (doc_meta.get("detected_warehouse") or "").strip().lower()
        if wh_hint:
            for wh in wh_list:
                if (wh.get("code") and wh["code"].lower() in wh_hint) or (wh["name"].lower() in wh_hint) or (wh_hint in wh["name"].lower()):
                    suggested_warehouse_id = wh["id"]
                    break
        doc_meta["suggested_warehouse_id"] = suggested_warehouse_id

        matched_rows: List[Dict[str, Any]] = []
        sku_occurrences: Dict[str, int] = {}

        for idx, raw in enumerate(raw_items, start=1):
            ext_sku = raw.get("extracted_sku")
            raw_txt = raw.get("raw_text")
            prod_name = raw.get("product_name")
            qty = _safe_int_qty(raw.get("quantity"))

            match_entry, detected_sku, suggestions = InventoryOCRService._match_item_strict(
                ext_sku,
                raw_txt,
                prod_name,
                sku_map,
                catalog,
                item_code=raw.get("item_code"),
                brand=raw.get("brand"),
            )
            if match_entry:
                norm_m = _norm_sku(match_entry["sku"])
                sku_occurrences[norm_m] = sku_occurrences.get(norm_m, 0) + 1

            status = "MATCHED"
            if not match_entry:
                status = "UNMATCHED"
            elif qty is None or qty < 0:
                status = "INVALID_QTY"

            matched_rows.append({
                "row_index": idx,
                "raw_text": raw_txt or ext_sku or prod_name or "",
                "extracted_sku": detected_sku,
                "item_code": raw.get("item_code"),
                "brand": raw.get("brand"),
                "product_name": prod_name or "",
                "quantity": qty,
                "row_date": raw.get("row_date"),
                "counted_by": raw.get("counted_by"),
                "matched_sku": match_entry["sku"] if match_entry else None,
                "matched_product_id": match_entry["id"] if match_entry else None,
                "matched_product_name": match_entry["name"] if match_entry else None,
                "stock_by_warehouse": match_entry["stock_by_warehouse"] if match_entry else {},
                "suggested_skus": suggestions,
                "confidence": raw.get("confidence") or "medium",
                "notes": raw.get("notes"),
                "status": status,
                "has_duplicate": False,
            })

        # Deduplicate repeated SKUs so the latest-date (or latest-row) entry wins (Z only, never Y+Z or Y-Z)
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        ordered_keys: List[str] = []
        for row in matched_rows:
            if row["matched_sku"]:
                gkey = f"MATCH::{_norm_sku(row['matched_sku'])}"
            elif row["extracted_sku"]:
                gkey = f"RAW::{_norm_sku(row['extracted_sku'])}"
            else:
                gkey = f"IDX::{row['row_index']}"
            if gkey not in grouped:
                grouped[gkey] = []
                ordered_keys.append(gkey)
            grouped[gkey].append(row)

        deduped_rows: List[Dict[str, Any]] = []
        superseded_count = 0
        for gkey in ordered_keys:
            entries = grouped[gkey]
            if len(entries) == 1:
                deduped_rows.append(entries[0])
                continue

            def _sort_key(item):
                dt = _parse_row_date(item.get("row_date"))
                return (dt or datetime.min, item.get("row_index") or 0)

            winner = max(entries, key=_sort_key)
            superseded = [e for e in entries if e["row_index"] != winner["row_index"]]
            superseded_count += len(superseded)

            win_meta_parts = [p for p in (winner.get("row_date"), winner.get("counted_by"), f"row #{winner['row_index']}") if p]
            sup_parts = []
            for e in superseded:
                e_meta = ", ".join(p for p in (e.get("row_date"), f"row #{e['row_index']}") if p)
                sup_parts.append(f"{e.get('quantity')} ({e_meta})")
            sup_desc = ", ".join(sup_parts)
            reason = f"Latest count: {winner.get('quantity')} ({', '.join(win_meta_parts)}) — replaced earlier: {sup_desc}"
            existing_note = (winner.get("notes") or "").strip()
            winner["notes"] = f"{reason} · {existing_note}" if existing_note else reason
            winner["has_duplicate"] = False
            deduped_rows.append(winner)

        matched_rows = deduped_rows

        matched_count = sum(1 for r in matched_rows if r["status"] == "MATCHED")
        unmatched_count = sum(1 for r in matched_rows if r["status"] == "UNMATCHED")
        invalid_qty_count = sum(1 for r in matched_rows if r["status"] == "INVALID_QTY")
        duplicate_count = sum(1 for r in matched_rows if r["has_duplicate"])

        return {
            "status": "preview",
            "filename": filename,
            "source_method": source_method,
            "document_meta": doc_meta,
            "summary": {
                "total_extracted": len(matched_rows),
                "matched_count": matched_count,
                "unmatched_count": unmatched_count,
                "invalid_qty_count": invalid_qty_count,
                "duplicate_count": duplicate_count,
                "superseded_count": superseded_count,
            },
            "items": matched_rows,
            "warehouses": wh_list,
            "products_catalog": catalog,
        }
