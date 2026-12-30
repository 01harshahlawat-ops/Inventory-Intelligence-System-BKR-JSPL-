import uuid
import re
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Any, Optional, List
from sqlalchemy.orm import Session
from sqlalchemy import func
from app.models.schema import (
    DeliveryChallan,
    DeliveryChallanItem,
    SaleItem,
    Sale,
    Customer,
    Company,
    CompanySettings,
    Warehouse,
    Product,
    InventoryMovement,
    User,
)
from app.services.document_number_service import DocumentNumberService
from app.services.invoice_number_service import _get_fiscal_year_string
from app.services.inventory_event_engine import InventoryEventEngine
from app.services.audit_log_service import AuditLogService


def _round_half_up_int(val: float) -> float:
    return float(int(Decimal(str(float(val))).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))

class DeliveryChallanService:

    @staticmethod
    def create_challan(db: Session, company_id: int, challan_data: dict, user_id: int = None) -> DeliveryChallan:
        challan_number = challan_data.get("challan_number")
        if not challan_number:
            challan_number = f"DC-{uuid.uuid4().hex[:8].upper()}"

        sale_id = challan_data.get("sale_id")
        
        seller_snapshot = challan_data.get("seller_snapshot")
        buyer_snapshot = challan_data.get("buyer_snapshot")
        
        if sale_id and (not seller_snapshot or not buyer_snapshot):
            sale = db.query(Sale).filter(Sale.id == sale_id).first()
            if sale:
                if not seller_snapshot:
                    seller_snapshot = {
                        "name": sale.company_name_snapshot,
                        "gstin": sale.company_gstin_snapshot,
                        "address": sale.company_address_snapshot
                    }
                if not buyer_snapshot:
                    buyer_snapshot = {
                        "name": sale.customer_name,
                        "gstin": sale.customer_gstin,
                        "address": sale.customer_address,
                        "state": sale.customer_state
                    }

        challan_date_val = challan_data.get("challan_date")
        parsed_challan_date = None
        if challan_date_val:
            if isinstance(challan_date_val, datetime):
                parsed_challan_date = challan_date_val
            elif isinstance(challan_date_val, str) and challan_date_val.strip():
                try:
                    parsed_challan_date = datetime.fromisoformat(challan_date_val.strip().replace("Z", "+00:00"))
                    if parsed_challan_date.tzinfo is not None:
                        parsed_challan_date = parsed_challan_date.replace(tzinfo=None)
                except Exception:
                    parsed_challan_date = None

        challan = DeliveryChallan(
            company_id=company_id,
            challan_number=challan_number,
            challan_date=parsed_challan_date or datetime.utcnow(),
            sale_id=sale_id,
            seller_snapshot=seller_snapshot,
            buyer_snapshot=buyer_snapshot,
            shipping_snapshot=challan_data.get("shipping_snapshot"),
            vehicle_number=challan_data.get("vehicle_number"),
            transport_mode=challan_data.get("transport_mode"),
            eway_bill=challan_data.get("eway_bill"),
            remarks=challan_data.get("remarks"),
            status="Draft",
            created_by=user_id
        )
        db.add(challan)
        db.flush()

        items_to_add = challan_data.get("items", [])
        if not items_to_add and challan.sale_id:
            sale_items = db.query(SaleItem).filter(SaleItem.sale_id == challan.sale_id).all()
            items_to_add = [
                {
                    "product_id": si.product_id,
                    "sku_snapshot": si.sku,
                    "product_name_snapshot": si.product_name,
                    "hsn_snapshot": si.hsn_sac,
                    "unit_snapshot": si.unit,
                    "quantity": si.quantity,
                    "unit_price": si.selling_price,
                    "tax_rate": si.gst_rate,
                    "tax_amount": si.cgst + si.sgst + si.igst,
                    "total_price": si.line_total
                }
                for si in sale_items
            ]

        for item in items_to_add:
            dc_item = DeliveryChallanItem(
                challan_id=challan.id,
                product_id=item.get("product_id"),
                sku_snapshot=item.get("sku_snapshot"),
                product_name_snapshot=item.get("product_name_snapshot"),
                hsn_snapshot=item.get("hsn_snapshot"),
                unit_snapshot=item.get("unit_snapshot"),
                quantity=item.get("quantity", 0),
                unit_price=item.get("unit_price", 0.0),
                tax_rate=item.get("tax_rate", 0.0),
                tax_amount=item.get("tax_amount", 0.0),
                total_price=item.get("total_price", 0.0)
            )
            db.add(dc_item)
        
        db.flush()
        return challan

    @staticmethod
    def print_challan(db: Session, company_id: int, challan_id: int):
        challan = db.query(DeliveryChallan).filter(DeliveryChallan.id == challan_id, DeliveryChallan.company_id == company_id).first()
        if not challan:
            raise ValueError("DeliveryChallan not found")
        
        challan.status = "Printed"
        challan.print_count = (challan.print_count or 0) + 1
        challan.last_printed_at = datetime.utcnow()
        db.flush()
        return challan
    
    @staticmethod
    def cancel_challan(db: Session, company_id: int, challan_id: int, user_id: int = None):
        challan = db.query(DeliveryChallan).filter(DeliveryChallan.id == challan_id, DeliveryChallan.company_id == company_id).first()
        if not challan:
            raise ValueError("DeliveryChallan not found")
        if challan.status == "Cancelled":
            raise ValueError("Challan is already cancelled")
        if challan.sale_id:
            raise ValueError("Cannot cancel a Sales Challan already converted to a Bill. Cancel the bill instead.")

        ship_meta = challan.shipping_snapshot or {}
        if isinstance(ship_meta, dict) and ship_meta.get("deducted_inventory"):
            wh_id = ship_meta.get("warehouse_id")
            movements = db.query(InventoryMovement).filter(
                InventoryMovement.company_id == company_id,
                InventoryMovement.reference_id == challan.challan_number,
                InventoryMovement.source == "SALES_CHALLAN",
            ).all()
            net_deductions = {}
            for mov in movements:
                key = (mov.product_id, mov.warehouse_id)
                net_deductions[key] = net_deductions.get(key, 0) + mov.qty_changed

            for (prod_id, m_wh_id), delta in net_deductions.items():
                if delta < 0:
                    prod = db.query(Product).filter(Product.id == prod_id).first()
                    if prod:
                        InventoryEventEngine.process_event(
                            db=db,
                            company_id=company_id,
                            product_sku=prod.sku,
                            warehouse_id=m_wh_id or wh_id,
                            quantity=abs(delta),
                            event_type="ADD",
                            source="SALES_CHALLAN_CANCELLED",
                            reference_id=f"CANCEL_{challan.challan_number}",
                            user_id=user_id,
                            metadata_payload={"challan_id": challan.id, "line_id": f"{prod_id}_{m_wh_id}"},
                        )

        challan.status = "Cancelled"
        db.flush()
        return challan

    @staticmethod
    def _upsert_customer(db: Session, company_id: int, buyer: Dict[str, Any]) -> Optional[Customer]:
        name = (buyer.get("name") or "").strip()
        if not name:
            return None

        mobile = (buyer.get("mobile") or buyer.get("phone") or "").strip() or None
        phone = (buyer.get("phone") or mobile or "").strip() or None
        email = (buyer.get("email") or "").strip() or None
        gstin = (buyer.get("gstin") or "").strip().upper() or None
        address = (buyer.get("address") or "").strip() or None
        state = (buyer.get("state") or "").strip() or None
        state_code = (buyer.get("state_code") or "").strip() or None
        place_of_supply = (buyer.get("place_of_supply") or state or "").strip() or None

        existing = None
        if mobile:
            existing = db.query(Customer).filter(
                Customer.company_id == company_id,
                Customer.mobile == mobile,
            ).first()
        if not existing:
            existing = db.query(Customer).filter(
                Customer.company_id == company_id,
                func.lower(Customer.name) == name.lower(),
            ).first()

        if existing:
            for attr, val in (
                ("name", name),
                ("mobile", mobile),
                ("phone", phone),
                ("email", email),
                ("gstin", gstin),
                ("address", address),
                ("state", state),
                ("state_code", state_code),
                ("place_of_supply", place_of_supply),
            ):
                if val is not None:
                    setattr(existing, attr, val)
            db.flush()
            return existing

        cust = Customer(
            company_id=company_id,
            name=name,
            mobile=mobile,
            phone=phone,
            email=email,
            gstin=gstin,
            address=address,
            state=state,
            state_code=state_code,
            place_of_supply=place_of_supply,
        )
        db.add(cust)
        db.flush()
        return cust

    @staticmethod
    def _parse_challan_date(raw_dt: Any) -> datetime:
        challan_dt = raw_dt or datetime.utcnow()
        if isinstance(challan_dt, str):
            try:
                challan_dt = datetime.fromisoformat(challan_dt.replace("Z", "+00:00")).replace(tzinfo=None)
            except Exception:
                challan_dt = datetime.utcnow()
        return challan_dt

    @staticmethod
    def _resolve_challan_warehouse(db: Session, company_id: int, warehouse_id: Optional[int]) -> Optional[Warehouse]:
        wh = None
        if warehouse_id:
            wh = db.query(Warehouse).filter(Warehouse.id == warehouse_id, Warehouse.company_id == company_id).first()
        if not wh:
            active = db.query(Warehouse).filter(Warehouse.company_id == company_id, Warehouse.status == "ACTIVE").order_by(Warehouse.id.asc()).all()
            wh = next(
                (w for w in active if (w.code or "").strip().upper() == "CHD-24/9" or "24/9" in (w.code or "").upper() or "24/9" in (w.name or "").upper()),
                None,
            )
            if not wh and company_id == 3:
                wh = next((w for w in active if (w.code or "").strip().upper() == "VSHB"), None)
            elif not wh and company_id == 2:
                wh = next((w for w in active if (w.code or "").strip().upper() == "BKR_CENTRAL"), None)
            if not wh and active:
                wh = active[0]
        return wh

    @staticmethod
    def _build_snapshots(db: Session, company_id: int, data: Dict[str, Any], wh: Optional[Warehouse]):
        company = db.query(Company).filter(Company.id == company_id).first()
        settings = db.query(CompanySettings).filter(CompanySettings.company_id == company_id).first()
        is_bkr = company_id == 2 or (company and (company.code or "").upper() == "BKR")
        seller_snapshot = {
            "company_id": company_id,
            "code": company.code if company else ("BKR" if is_bkr else "JSPL"),
            "name": (settings.legal_name if settings and settings.legal_name else (company.name if company else "B.K.RAMAN & CO")),
            "formerly": "(FORMERLY JAGAN HARDWARE)" if is_bkr else "",
            "gstin": (settings.gstin if settings and settings.gstin else ("04AEFPS6301F1ZU" if is_bkr else "04AAFCJ8215N1ZC")),
            "address": (settings.address if settings and settings.address else ("PLOT NO 150, INDUSTRIAL & BUSINESS PARK, PHASE-2, CHANDIGARH-160002" if is_bkr else "Plot no: 150, Industrial & Business Park-2, Chandigarh-160002")),
            "state": (settings.state if settings and settings.state else "Chandigarh"),
            "state_code": (settings.state_code if settings and settings.state_code else "04"),
            "phone": (settings.phone if settings and settings.phone else ("9914130130, 9872607929, 9501200185" if is_bkr else "9914130130, 9216407929")),
            "email": settings.email if settings else None,
            "bank_details": settings.bank_details if settings else None,
            "godown": (data.get("godown") or (f"{wh.name} ({wh.address})" if wh and wh.address else (wh.name if wh else ""))).strip(),
        }

        inv_type = (data.get("invoice_type") or ("B2B" if data.get("customer_gstin") else "B2C")).strip().upper()
        cust_gstin = (data.get("customer_gstin") or "").strip().upper() if inv_type == "B2B" else ""
        seller_sc = (seller_snapshot.get("state_code") or "04").strip()
        buyer_sc = (data.get("customer_state_code") or (cust_gstin[:2] if len(cust_gstin) >= 2 else "") or seller_sc).strip()
        is_inter_state = bool(buyer_sc and seller_sc and buyer_sc != seller_sc)

        buyer_snapshot = {
            "name": (data.get("customer_name") or "").strip() or "Walk-in Customer",
            "mobile": (data.get("customer_mobile") or data.get("customer_phone") or "").strip(),
            "phone": (data.get("customer_phone") or data.get("customer_mobile") or "").strip(),
            "email": (data.get("customer_email") or "").strip(),
            "gstin": cust_gstin,
            "address": (data.get("customer_address") or "").strip(),
            "state": (data.get("customer_state") or "Chandigarh").strip(),
            "state_code": buyer_sc,
            "place_of_supply": (data.get("place_of_supply") or data.get("customer_state") or "Chandigarh").strip(),
            "invoice_type": inv_type,
            "payment_terms": (data.get("payment_terms") or "CREDIT").strip().upper(),
            "salesman": (data.get("salesman") or "NIL").strip() or "NIL",
        }
        return seller_snapshot, buyer_snapshot, is_inter_state

    @staticmethod
    def _populate_sales_challan_lines(
        db: Session,
        challan: DeliveryChallan,
        raw_items: List[Dict[str, Any]],
        is_inter_state: bool,
        prefix: str,
        wh: Optional[Warehouse],
        deduct_inventory: bool,
    ) -> Dict[str, Any]:
        item_extras = []
        total_taxable = 0.0
        total_cgst = 0.0
        total_sgst = 0.0
        total_igst = 0.0

        for idx, item in enumerate(raw_items):
            qty = int(item.get("quantity") or 0)
            free_qty = int(item.get("free_qty") or 0)
            rate = round(float(item.get("selling_price") or 0.0), 2)
            cd_pct = round(float(item.get("cd_percent") or 0.0), 2)
            sch_val = str(item.get("sch_value") or "").strip()
            gst_rate = round(float(item.get("gst_rate") or 0.0), 2)
            sku = (item.get("sku") or "").strip()
            prod_name = (item.get("product_name") or item.get("name") or sku).strip()
            hsn_sac = (item.get("hsn_sac") or item.get("hsn") or "").strip()
            pack_grade = (item.get("pack_grade") or item.get("pack") or "").strip()
            unit_str = (item.get("unit") or "PCS").strip()

            gross = qty * rate
            discount_amt = round(gross * (cd_pct / 100.0), 2)
            taxable = round(max(0.0, gross - discount_amt), 2)
            if is_inter_state:
                igst = round(taxable * (gst_rate / 100.0), 2)
                cgst = 0.0
                sgst = 0.0
            else:
                half = round(taxable * (gst_rate / 200.0), 2)
                cgst = half
                sgst = half
                igst = 0.0
            tax_amt = round(cgst + sgst + igst, 2)
            line_total = round(taxable + tax_amt, 2)

            total_taxable += taxable
            total_cgst += cgst
            total_sgst += sgst
            total_igst += igst

            dc_item = DeliveryChallanItem(
                challan_id=challan.id,
                product_id=item.get("product_id"),
                sku_snapshot=sku,
                product_name_snapshot=prod_name,
                hsn_snapshot=hsn_sac,
                unit_snapshot=unit_str,
                quantity=qty,
                unit_price=rate,
                tax_rate=gst_rate,
                tax_amount=tax_amt,
                total_price=line_total,
            )
            db.add(dc_item)
            item_extras.append({
                "index": idx,
                "sku": sku,
                "pack_grade": pack_grade,
                "free_qty": free_qty,
                "cd_percent": cd_pct,
                "discount_amount": discount_amt,
                "sch_value": sch_val,
                "taxable_amount": taxable,
                "cgst": cgst,
                "sgst": sgst,
                "igst": igst,
            })

        raw_net = total_taxable + total_cgst + total_sgst + total_igst
        net_amount = _round_half_up_int(raw_net)
        round_off = round(net_amount - raw_net, 2)

        challan.shipping_snapshot = {
            "challan_type": "SALES_CHALLAN",
            "series_prefix": prefix,
            "warehouse_id": wh.id if wh else None,
            "warehouse_code": wh.code if wh else None,
            "warehouse_name": wh.name if wh else None,
            "deducted_inventory": deduct_inventory,
            "is_inter_state": is_inter_state,
            "total_taxable": round(total_taxable, 2),
            "cgst": round(total_cgst, 2),
            "sgst": round(total_sgst, 2),
            "igst": round(total_igst, 2),
            "round_off": round_off,
            "net_amount": net_amount,
            "item_extras": item_extras,
        }
        return {"net_amount": net_amount}

    @staticmethod
    def create_sales_challan(db: Session, company_id: int, data: Dict[str, Any], user_id: int = None) -> DeliveryChallan:
        prefix = (data.get("challan_prefix") or "SCH").strip().upper()
        auto_inc = bool(data.get("auto_increment", True))
        custom_no = data.get("custom_challan_number")

        challan_dt = DeliveryChallanService._parse_challan_date(data.get("challan_date"))
        fy = _get_fiscal_year_string(challan_dt.date() if isinstance(challan_dt, datetime) else challan_dt)

        challan_number = DocumentNumberService.resolve_and_sync_sales_challan_number(
            db=db,
            company_id=company_id,
            prefix=prefix,
            fiscal_year=fy,
            custom_number=custom_no,
            auto_increment=auto_inc,
        )

        wh = DeliveryChallanService._resolve_challan_warehouse(db, company_id, data.get("warehouse_id"))
        seller_snapshot, buyer_snapshot, is_inter_state = DeliveryChallanService._build_snapshots(db, company_id, data, wh)

        if data.get("save_customer", True):
            DeliveryChallanService._upsert_customer(db, company_id, buyer_snapshot)

        raw_items = data.get("items") or []
        if not raw_items:
            raise ValueError("Please add at least one item to create a Sales Challan.")

        deduct_inventory = bool(data.get("deduct_inventory", True)) and bool(wh)

        challan = DeliveryChallan(
            company_id=company_id,
            challan_number=challan_number,
            challan_date=challan_dt,
            sale_id=None,
            seller_snapshot=seller_snapshot,
            buyer_snapshot=buyer_snapshot,
            shipping_snapshot={},
            vehicle_number=data.get("vehicle_number"),
            transport_mode=data.get("transport_mode") or buyer_snapshot["payment_terms"],
            eway_bill=data.get("eway_bill"),
            remarks=data.get("remarks"),
            status="Generated",
            created_by=user_id,
        )
        db.add(challan)
        db.flush()

        summary = DeliveryChallanService._populate_sales_challan_lines(
            db, challan, raw_items, is_inter_state, prefix, wh, deduct_inventory
        )
        net_amount = summary["net_amount"]

        if deduct_inventory:
            for idx, item in enumerate(raw_items):
                qty = int(item.get("quantity") or 0)
                free_qty = int(item.get("free_qty") or 0)
                sku = (item.get("sku") or "").strip()
                hsn_sac = (item.get("hsn_sac") or item.get("hsn") or "").strip()
                if sku and (qty + free_qty) > 0 and not (sku.upper() == "SERVICE CHARGE" or hsn_sac == "9987"):
                    InventoryEventEngine.process_event(
                        db=db,
                        company_id=company_id,
                        product_sku=sku,
                        warehouse_id=wh.id,
                        quantity=(qty + free_qty),
                        event_type="DEDUCT",
                        source="SALES_CHALLAN",
                        reference_id=challan_number,
                        user_id=user_id,
                        allow_negative=True,
                        metadata_payload={"challan_id": challan.id, "challan_number": challan_number, "line_id": str(idx)},
                    )
        db.flush()

        AuditLogService.log(
            db,
            company_id=company_id,
            entity_type="DeliveryChallan",
            entity_id=challan.id,
            event_type="SALES_CHALLAN_CREATED",
            message=f"Created Sales Challan {challan_number} for {buyer_snapshot['name']} (Net Rs. {net_amount:.0f})",
            metadata={"challan_number": challan_number, "deducted_inventory": deduct_inventory, "warehouse_id": wh.id if wh else None},
        )
        return challan

    @staticmethod
    def update_sales_challan(
        db: Session,
        company_id: int,
        challan_id: int,
        data: Dict[str, Any],
        user_id: int = None,
    ) -> DeliveryChallan:
        challan = db.query(DeliveryChallan).filter(
            DeliveryChallan.id == challan_id,
            DeliveryChallan.company_id == company_id,
        ).with_for_update().first()
        if not challan:
            raise ValueError("Sales Challan not found")
        if challan.status == "Cancelled":
            raise ValueError("Cannot edit a cancelled Sales Challan")
        if challan.sale_id:
            raise ValueError("Cannot edit a Sales Challan that has already been converted to a Bill")

        raw_items = data.get("items") or []
        if not raw_items:
            raise ValueError("Please add at least one item to save the Sales Challan.")

        old_ship = challan.shipping_snapshot if isinstance(challan.shipping_snapshot, dict) else {}
        old_prefix = (old_ship.get("series_prefix") or (challan.challan_number.split("-")[0] if "-" in (challan.challan_number or "") else "SCH")).upper()
        prefix = (data.get("challan_prefix") or old_prefix or "SCH").strip().upper()
        old_number = challan.challan_number

        new_number = old_number
        custom_no = (data.get("custom_challan_number") or "").strip().upper()
        if custom_no:
            if re.fullmatch(r"\d+", custom_no):
                cand = f"{prefix}-{int(custom_no)}"
            else:
                m_pref = re.fullmatch(rf"{re.escape(prefix)}[-\s/]*0*(\d+)", custom_no)
                cand = f"{prefix}-{int(m_pref.group(1))}" if m_pref else custom_no
            if cand != old_number:
                clash = db.query(DeliveryChallan.id).filter(
                    DeliveryChallan.challan_number == cand,
                    DeliveryChallan.id != challan.id,
                ).first()
                if clash:
                    raise ValueError(f"Sales Challan number '{cand}' already exists. Please use a different number.")
                new_number = cand
                challan.challan_number = new_number

        challan_dt = DeliveryChallanService._parse_challan_date(data.get("challan_date") or challan.challan_date)
        wh = DeliveryChallanService._resolve_challan_warehouse(db, company_id, data.get("warehouse_id") or old_ship.get("warehouse_id"))
        seller_snapshot, buyer_snapshot, is_inter_state = DeliveryChallanService._build_snapshots(db, company_id, data, wh)

        if data.get("save_customer", True):
            DeliveryChallanService._upsert_customer(db, company_id, buyer_snapshot)

        old_deducted = bool(old_ship.get("deducted_inventory"))
        old_wh_id = old_ship.get("warehouse_id")
        old_extras_by_idx = {e.get("index"): e for e in (old_ship.get("item_extras") or []) if isinstance(e, dict)}
        old_qty_by_sku: Dict[str, int] = {}
        for idx, old_it in enumerate(list(challan.items or [])):
            sku = (old_it.sku_snapshot or "").strip()
            hsn = (old_it.hsn_snapshot or "").strip()
            if not sku or sku.upper() == "SERVICE CHARGE" or hsn == "9987":
                continue
            ext = old_extras_by_idx.get(idx, {})
            tot_q = int(old_it.quantity or 0) + int(ext.get("free_qty") or 0)
            if tot_q > 0:
                old_qty_by_sku[sku] = old_qty_by_sku.get(sku, 0) + tot_q

        if new_number != old_number:
            db.query(InventoryMovement).filter(
                InventoryMovement.company_id == company_id,
                InventoryMovement.source == "SALES_CHALLAN",
                InventoryMovement.reference_id == old_number,
            ).update({"reference_id": new_number}, synchronize_session=False)

        db.query(DeliveryChallanItem).filter(DeliveryChallanItem.challan_id == challan.id).delete(synchronize_session=False)
        db.flush()

        deduct_inventory = bool(data.get("deduct_inventory", True)) and bool(wh)
        challan.challan_date = challan_dt
        challan.seller_snapshot = seller_snapshot
        challan.buyer_snapshot = buyer_snapshot
        challan.vehicle_number = data.get("vehicle_number")
        challan.transport_mode = data.get("transport_mode") or buyer_snapshot["payment_terms"]
        challan.eway_bill = data.get("eway_bill")
        challan.remarks = data.get("remarks")

        summary = DeliveryChallanService._populate_sales_challan_lines(
            db, challan, raw_items, is_inter_state, prefix, wh, deduct_inventory
        )
        net_amount = summary["net_amount"]

        new_qty_by_sku: Dict[str, int] = {}
        if deduct_inventory:
            for item in raw_items:
                sku = (item.get("sku") or "").strip()
                hsn = (item.get("hsn_sac") or item.get("hsn") or "").strip()
                if not sku or sku.upper() == "SERVICE CHARGE" or hsn == "9987":
                    continue
                tot_q = int(item.get("quantity") or 0) + int(item.get("free_qty") or 0)
                if tot_q > 0:
                    new_qty_by_sku[sku] = new_qty_by_sku.get(sku, 0) + tot_q

        if old_deducted and old_wh_id and deduct_inventory and wh and old_wh_id == wh.id:
            for sku in sorted(set(old_qty_by_sku.keys()) | set(new_qty_by_sku.keys())):
                diff = new_qty_by_sku.get(sku, 0) - old_qty_by_sku.get(sku, 0)
                if diff > 0:
                    InventoryEventEngine.process_event(
                        db=db, company_id=company_id, product_sku=sku, warehouse_id=wh.id,
                        quantity=diff, event_type="DEDUCT", source="SALES_CHALLAN",
                        reference_id=new_number, user_id=user_id, allow_negative=True,
                        metadata_payload={"challan_id": challan.id, "line_id": f"edit_add_{sku}"},
                    )
                elif diff < 0:
                    InventoryEventEngine.process_event(
                        db=db, company_id=company_id, product_sku=sku, warehouse_id=wh.id,
                        quantity=abs(diff), event_type="ADD", source="SALES_CHALLAN",
                        reference_id=new_number, user_id=user_id, allow_negative=True,
                        metadata_payload={"challan_id": challan.id, "line_id": f"edit_rev_{sku}"},
                    )
        else:
            if old_deducted and old_wh_id:
                for sku, q in old_qty_by_sku.items():
                    InventoryEventEngine.process_event(
                        db=db, company_id=company_id, product_sku=sku, warehouse_id=old_wh_id,
                        quantity=q, event_type="ADD", source="SALES_CHALLAN",
                        reference_id=new_number, user_id=user_id, allow_negative=True,
                        metadata_payload={"challan_id": challan.id, "line_id": f"edit_rev_wh_{sku}"},
                    )
            if deduct_inventory and wh:
                for sku, q in new_qty_by_sku.items():
                    InventoryEventEngine.process_event(
                        db=db, company_id=company_id, product_sku=sku, warehouse_id=wh.id,
                        quantity=q, event_type="DEDUCT", source="SALES_CHALLAN",
                        reference_id=new_number, user_id=user_id, allow_negative=True,
                        metadata_payload={"challan_id": challan.id, "line_id": f"edit_ded_wh_{sku}"},
                    )

        db.flush()

        AuditLogService.log(
            db,
            company_id=company_id,
            entity_type="DeliveryChallan",
            entity_id=challan.id,
            event_type="SALES_CHALLAN_UPDATED",
            message=f"Updated Sales Challan {new_number} for {buyer_snapshot['name']} (Net Rs. {net_amount:.0f})",
            metadata={"challan_number": new_number, "deducted_inventory": deduct_inventory, "warehouse_id": wh.id if wh else None},
        )
        return challan

    @staticmethod
    def convert_challan_to_bill(
        db: Session,
        company_id: int,
        challan_id: int,
        payload: Dict[str, Any],
        user: User,
    ) -> Dict[str, Any]:
        from app.api.routers.pos import PosCheckoutRequest, PosCartItem, complete_sale

        challan = db.query(DeliveryChallan).filter(
            DeliveryChallan.id == challan_id,
            DeliveryChallan.company_id == company_id,
        ).with_for_update().first()
        if not challan:
            raise ValueError("Sales Challan not found")
        if challan.status == "Cancelled":
            raise ValueError("Cannot convert a cancelled Sales Challan")
        if challan.sale_id:
            existing_sale = db.query(Sale).filter(Sale.id == challan.sale_id).first()
            inv_label = existing_sale.invoice_number if existing_sale else challan.sale_id
            raise ValueError(f"Sales Challan is already converted to Bill ({inv_label})")

        buyer = challan.buyer_snapshot or {}
        ship_meta = challan.shipping_snapshot or {}
        extras_by_idx = {e.get("index"): e for e in (ship_meta.get("item_extras") or []) if isinstance(e, dict)}

        inv_type = (payload.get("invoice_type") or buyer.get("invoice_type") or ("B2B" if buyer.get("gstin") else "B2C")).strip().upper()
        inv_prefix = (payload.get("invoice_prefix") or "GST").strip().upper()
        custom_inv_no = (payload.get("custom_invoice_number") or "").strip() or None
        pay_method = (payload.get("payment_method") or "Credit").strip()
        price_inc_pct = float(payload.get("price_increase_percent") or 0.0)
        override_items = payload.get("items")

        seller_sc = str((challan.seller_snapshot or {}).get("state_code") or "04").strip()
        buyer_sc = str(buyer.get("state_code") or seller_sc).strip()
        is_inter_state = bool(buyer_sc and seller_sc and buyer_sc != seller_sc)

        pos_items = []
        total_taxable = 0.0
        total_tax = 0.0
        grand_total = 0.0

        source_list = override_items if (isinstance(override_items, list) and len(override_items) > 0) else None
        if source_list is not None:
            for row in source_list:
                qty = int(row.get("quantity") or 0)
                if qty <= 0:
                    continue
                rate = float(row.get("selling_price") or 0.0)
                disc_pct = float(row.get("discount_percent") or 0.0)
                gst_rate = float(row.get("gst_rate") or 0.0)
                gross = qty * rate
                disc_amt = round(gross * (disc_pct / 100.0), 2)
                taxable = round(max(0.0, gross - disc_amt), 2)
                if is_inter_state:
                    igst = round(taxable * (gst_rate / 100.0), 2)
                    cgst = 0.0
                    sgst = 0.0
                else:
                    half = round(taxable * (gst_rate / 200.0), 2)
                    cgst = half
                    sgst = half
                    igst = 0.0
                ltotal = round(taxable + cgst + sgst + igst, 2)
                total_taxable += taxable
                total_tax += (cgst + sgst + igst)
                grand_total += ltotal
                pos_items.append(PosCartItem(
                    product_id=row.get("product_id"),
                    sku=row.get("sku") or "",
                    product_name=row.get("product_name") or row.get("sku") or "",
                    hsn_sac=row.get("hsn_sac"),
                    unit=row.get("unit") or "PCS",
                    pack_grade=row.get("pack_grade"),
                    quantity=qty,
                    selling_price=rate,
                    discount_percent=disc_pct,
                    discount=disc_amt,
                    gst_rate=gst_rate,
                    taxable_amount=taxable,
                    cgst=cgst,
                    sgst=sgst,
                    igst=igst,
                    line_total=ltotal,
                ))
        else:
            factor = 1.0 + (price_inc_pct / 100.0)
            for idx, ci in enumerate(challan.items):
                qty = int(ci.quantity or 0)
                if qty <= 0:
                    continue
                ext = extras_by_idx.get(idx, {})
                rate = round(float(ci.unit_price or 0.0) * factor, 2)
                disc_pct = float(ext.get("cd_percent") or 0.0)
                gst_rate = float(ci.tax_rate or 0.0)
                gross = qty * rate
                disc_amt = round(gross * (disc_pct / 100.0), 2)
                taxable = round(max(0.0, gross - disc_amt), 2)
                if is_inter_state:
                    igst = round(taxable * (gst_rate / 100.0), 2)
                    cgst = 0.0
                    sgst = 0.0
                else:
                    half = round(taxable * (gst_rate / 200.0), 2)
                    cgst = half
                    sgst = half
                    igst = 0.0
                ltotal = round(taxable + cgst + sgst + igst, 2)
                total_taxable += taxable
                total_tax += (cgst + sgst + igst)
                grand_total += ltotal
                pos_items.append(PosCartItem(
                    product_id=ci.product_id,
                    sku=ci.sku_snapshot or "",
                    product_name=ci.product_name_snapshot or ci.sku_snapshot or "",
                    hsn_sac=ci.hsn_snapshot,
                    unit=ci.unit_snapshot or "PCS",
                    pack_grade=ext.get("pack_grade"),
                    quantity=qty,
                    selling_price=rate,
                    discount_percent=disc_pct,
                    discount=disc_amt,
                    gst_rate=gst_rate,
                    taxable_amount=taxable,
                    cgst=cgst,
                    sgst=sgst,
                    igst=igst,
                    line_total=ltotal,
                ))

        if not pos_items:
            raise ValueError("No valid items with quantity > 0 to bill.")

        already_deducted = bool(ship_meta.get("deducted_inventory"))
        pos_req = PosCheckoutRequest(
            customer_name=buyer.get("name"),
            customer_mobile=buyer.get("mobile"),
            customer_phone=buyer.get("phone"),
            customer_email=buyer.get("email"),
            customer_gstin=buyer.get("gstin") if inv_type == "B2B" else None,
            customer_address=buyer.get("address"),
            customer_state=buyer.get("state"),
            customer_state_code=buyer_sc,
            place_of_supply=buyer.get("place_of_supply") or buyer.get("state"),
            invoice_type=inv_type,
            invoice_prefix=inv_prefix,
            custom_invoice_number=custom_inv_no,
            payment_method=pay_method,
            payment_terms=buyer.get("payment_terms") or pay_method,
            delivery_note=f"Converted from Sales Challan {challan.challan_number}",
            dispatch_document_number=challan.challan_number,
            vehicle_number=challan.vehicle_number,
            origin_warehouse_id=ship_meta.get("warehouse_id"),
            skip_inventory_update=already_deducted,
            transaction_origin="SALES_CHALLAN_CONVERSION",
            total_taxable_amount=round(total_taxable, 2),
            total_tax=round(total_tax, 2),
            grand_total=_round_half_up_int(grand_total),
            items=pos_items,
        )

        sale_dto = complete_sale(
            request=None,
            payload=pos_req,
            company_id=company_id,
            db=db,
            user=user,
            commit=False,
        )
        sale_id = sale_dto["receipt"]["id"]
        inv_num = sale_dto["receipt"].get("invoice_number") or sale_dto["receipt"].get("bill_number")

        challan.sale_id = sale_id
        challan.status = "Converted"
        db.flush()

        AuditLogService.log(
            db,
            company_id=company_id,
            entity_type="DeliveryChallan",
            entity_id=challan.id,
            event_type="SALES_CHALLAN_CONVERTED",
            message=f"Converted Sales Challan {challan.challan_number} to Bill {inv_num}",
            metadata={"challan_id": challan.id, "sale_id": sale_id, "invoice_number": inv_num},
        )
        return {
            "challan_id": challan.id,
            "challan_number": challan.challan_number,
            "sale_id": sale_id,
            "invoice_number": inv_num,
            "receipt": sale_dto["receipt"],
        }
