import io
import logging
from typing import Dict, Any, List, Optional
from datetime import datetime
import pandas as pd
from sqlalchemy.orm import Session

from app.models.schema import (
    AmazonLiveAllocation, AmazonDLQ, DLQType, AllocationStatus, AmazonNetworkType,
    Warehouse, Product, WarehouseType, AmazonOrderEventLog
)
from app.services.inventory_event_engine import InventoryEventEngine

logger = logging.getLogger(__name__)

class AmazonReconciliationService:
    @staticmethod
    def process_report_item(db: Session, company_id: int, report_item: dict) -> bool:
        """
        Process a single item from an Amazon Settlement/Fulfillment Report.
        Requires strict matching on (order_id, sku, amazon_line_item_id).
        """
        order_id = report_item.get("order_id")
        raw_sku = str(report_item.get("sku", "")).strip().upper()
        
        # Normalize SKU by keeping first 6 characters
        from app.services.amazon_service import AmazonService
        products = db.query(Product.sku, Product.name).filter(Product.company_id == company_id).all()
        known_skus = {p.sku.strip().upper(): p.sku for p in products if p.sku}
        name_to_sku = {p.name.strip().upper(): p.sku for p in products if p.name and p.sku}
        sku = AmazonService.normalize_amazon_sku(raw_sku, known_skus, name_to_sku=name_to_sku) or raw_sku

        line_item_id = report_item.get("amazon_line_item_id")
        shipped_qty = int(report_item.get("shipped_quantity", 0))
        is_return = report_item.get("is_return", False)
        fc_code = report_item.get("fc", report_item.get("fulfillment_center_id", "")).strip().upper()
        
        try:
            with db.begin_nested():
                # Resolve warehouse if FC code is given
                target_wh_id = None
                if fc_code:
                    wh = db.query(Warehouse).filter(Warehouse.company_id == company_id, Warehouse.code == fc_code).first()
                    if wh:
                        target_wh_id = wh.id

                # 1. Lock the allocation row
                alloc_query = db.query(AmazonLiveAllocation).filter(
                    AmazonLiveAllocation.order_id == order_id,
                    AmazonLiveAllocation.sku == sku,
                    AmazonLiveAllocation.company_id == company_id
                )
                if line_item_id and line_item_id != "default":
                    alloc_query = alloc_query.filter(AmazonLiveAllocation.amazon_line_item_id == line_item_id)
                
                allocation = alloc_query.with_for_update().first()
                
                wh_id = target_wh_id or (allocation.warehouse_id if allocation else None)
                if not wh_id:
                    central_wh = db.query(Warehouse).filter(
                        Warehouse.company_id == company_id, 
                        Warehouse.warehouse_type == WarehouseType.CENTRAL
                    ).first()
                    wh_id = central_wh.id if central_wh else None

                if is_return:
                    # Return Restitution
                    if wh_id:
                        InventoryEventEngine.process_event(
                            db=db,
                            company_id=company_id,
                            product_sku=sku,
                            warehouse_id=wh_id,
                            quantity=shipped_qty,
                            event_type="ADD",
                            source="Amazon_Return",
                            reference_id=f"{order_id}_{sku}_{line_item_id}_ADD",
                            metadata_payload={"report_item": report_item}
                        )
                    if allocation:
                        allocation.status = AllocationStatus.RETURNED
                        allocation.closed = True
                        allocation.allocated_qty = allocation.reconciled_qty
                        allocation.updated_at = datetime.utcnow()
                    return True
                    
                # Forward Reconciliation (Shipment)
                if shipped_qty <= 0:
                    return True # Nothing to deduct
                    
                delta_to_deduct = shipped_qty
                if allocation:
                    new_reconciled = max(allocation.reconciled_qty, allocation.reconciled_qty + shipped_qty)
                    delta_to_deduct = new_reconciled - allocation.reconciled_qty
                    allocation.reconciled_qty = new_reconciled
                    allocation.updated_at = datetime.utcnow()
                    if target_wh_id:
                        allocation.warehouse_id = target_wh_id
                    if allocation.reconciled_qty >= allocation.allocated_qty:
                        allocation.closed = True
                        allocation.status = AllocationStatus.SHIPPED

                if delta_to_deduct > 0 and wh_id:
                    # Hard Deduction via Event Engine
                    op_id = f"FBA_DEDUCT_{order_id}_{sku}_{fc_code}_{line_item_id}".strip("_")
                    InventoryEventEngine.process_event(
                        db=db,
                        company_id=company_id,
                        product_sku=sku,
                        warehouse_id=wh_id,
                        quantity=delta_to_deduct,
                        event_type="DEDUCT",
                        source="Amazon_FBA_Shipment",
                        reference_id=f"{order_id}_{fc_code}",
                        metadata_payload={"report_item": report_item, "operation_id": op_id},
                        allow_negative_stock=True
                    )
                        
            return True
        except Exception as e:
            logger.error(f"Failed to reconcile item {sku} for order {order_id}: {e}")
            dlq = AmazonDLQ(
                company_id=company_id,
                dlq_type=DLQType.DATA_MISMATCH,
                reference_id=order_id,
                error_message=str(e),
                payload=report_item
            )
            db.add(dlq)
            return False

    @staticmethod
    def reconcile_fc_shipment_report(
        db: Session, 
        company_id: int, 
        report_data: Any,
        allow_negative_stock: bool = True
    ) -> Dict[str, Any]:
        """
        Parses an Amazon Fulfilled Shipments Report / All Orders Report (DataFrame, TSV/CSV text, or bytes),
        matches the physical Fulfillment Center (FC column, e.g. BLR8, BOM7, MAA4) to our warehouses,
        permanently deducts physical inventory from that specific FC warehouse, and reconciles soft allocations.
        """
        # 1. Parse report input into pandas DataFrame
        df = None
        if isinstance(report_data, pd.DataFrame):
            df = report_data
        elif isinstance(report_data, (str, bytes)):
            text_data = report_data.decode("utf-8", errors="replace") if isinstance(report_data, bytes) else report_data
            try:
                # First try comma separated
                df = pd.read_csv(io.StringIO(text_data))
                if len(df.columns) <= 1:
                    # Try tab separated
                    df = pd.read_csv(io.StringIO(text_data), sep="\t")
            except Exception:
                df = pd.read_csv(io.StringIO(text_data), sep=None, engine="python")

        if df is None or df.empty:
            return {
                "status": "FAILED",
                "message": "Empty or unparseable shipment report",
                "rows_processed": 0,
                "deductions_applied": 0,
                "fc_breakdown": {}
            }

        # 2. Normalize column headers (strip UTF-8 BOM & quotes)
        col_map = {}
        for c in df.columns:
            clean = str(c).lstrip("\ufeff").strip().replace('"', '').replace("'", "")
            lower_clean = clean.lower().replace("-", " ").replace("_", " ")
            if "order id" in lower_clean and "item" not in lower_clean and "merchant" not in lower_clean:
                col_map["order_id"] = c
            elif "order item id" in lower_clean and "merchant" not in lower_clean:
                col_map["line_item_id"] = c
            elif lower_clean == "shipment item id":
                col_map["shipment_item_id"] = c
            elif lower_clean in ("merchant sku", "sku", "seller sku"):
                col_map["sku"] = c
            elif "shipped quantity" in lower_clean or lower_clean in ("quantity", "qty", "shipped qty"):
                col_map["quantity"] = c
            elif lower_clean in ("fc", "fulfillment center id", "fulfillment center"):
                col_map["fc"] = c
            elif lower_clean == "shipment date" or lower_clean == "date":
                col_map["shipment_date"] = c
            elif lower_clean == "purchase date":
                col_map["purchase_date"] = c
            elif lower_clean == "item price":
                col_map["item_price"] = c
            elif lower_clean == "item tax":
                col_map["item_tax"] = c
            elif lower_clean in ("shipping state", "ship state"):
                col_map["ship_state"] = c
            elif lower_clean in ("billing state", "bill state"):
                col_map["bill_state"] = c
            elif lower_clean in ("buyer name", "recipient name"):
                col_map["buyer_name"] = c
            elif lower_clean == "fulfillment channel":
                col_map["fulfillment_channel"] = c

        if "order_id" not in col_map or "sku" not in col_map:
            return {
                "status": "FAILED",
                "message": f"Missing required columns in report. Found: {list(df.columns)}",
                "rows_processed": 0
            }

        # 3. Cache warehouses and products for quick resolution
        warehouses = db.query(Warehouse).filter(Warehouse.company_id == company_id).all()
        wh_code_map = {w.code.strip().upper(): w.id for w in warehouses if w.code}
        central_wh = next((w for w in warehouses if w.warehouse_type == WarehouseType.CENTRAL), warehouses[0] if warehouses else None)

        products = db.query(Product.id, Product.sku, Product.name).filter(Product.company_id == company_id).all()
        known_skus = {p.sku.strip().upper(): p.sku for p in products if p.sku}
        sku_to_id = {p.sku.strip().upper(): p.id for p in products if p.sku}
        name_to_sku = {p.name.strip().upper(): p.sku for p in products if p.name and p.sku}

        counters = {
            "rows_processed": 0,
            "deductions_applied": 0,
            "units_deducted": 0,
            "allocations_reconciled": 0,
            "fc_breakdown": {},
            "unknown_skus": set(),
            "unmapped_fcs": set()
        }

        # 4. Iterate and deduct per FC
        for _, row in df.iterrows():
            counters["rows_processed"] += 1
            order_id = str(row[col_map["order_id"]]).strip()
            raw_sku = str(row[col_map["sku"]]).strip()
            
            qty_col = col_map.get("quantity")
            try:
                shipped_qty = int(float(row[qty_col])) if qty_col and pd.notna(row[qty_col]) else 1
            except Exception:
                shipped_qty = 1

            if shipped_qty <= 0:
                continue

            fc_col = col_map.get("fc")
            fc_code = str(row[fc_col]).strip().upper() if fc_col and pd.notna(row[fc_col]) else ""
            line_item_id = str(row[col_map["line_item_id"]]).strip() if "line_item_id" in col_map and pd.notna(row[col_map["line_item_id"]]) else "default"

            # Check SKU validity with 6-char normalization
            from app.services.amazon_service import AmazonService
            normalized_sku = AmazonService.normalize_amazon_sku(
                raw_sku, known_skus, name_to_sku=name_to_sku
            )

            if not normalized_sku:
                counters["unknown_skus"].add(raw_sku)
                dlq = AmazonDLQ(
                    company_id=company_id,
                    dlq_type=DLQType.DATA_MISMATCH,
                    reference_id=order_id,
                    error_message=f"Unknown SKU in shipment report: {raw_sku}",
                    payload={"order_id": order_id, "sku": raw_sku, "fc": fc_code, "quantity": shipped_qty}
                )
                db.add(dlq)
                continue

            sku = normalized_sku
            product_id = sku_to_id.get(sku.upper())

            # Resolve target FC warehouse
            target_wh_id = None
            if fc_code and fc_code in wh_code_map:
                target_wh_id = wh_code_map[fc_code]
            elif fc_code == "VSHB" or not fc_code:
                target_wh_id = central_wh.id if central_wh else None
            else:
                counters["unmapped_fcs"].add(fc_code)
                dlq = AmazonDLQ(
                    company_id=company_id,
                    dlq_type=DLQType.MATCH_FAILED,
                    reference_id=order_id,
                    error_message=f"Unmapped Amazon FC code: {fc_code}",
                    payload={"order_id": order_id, "sku": sku, "fc": fc_code, "quantity": shipped_qty}
                )
                db.add(dlq)
                continue

            try:
                # Deduct stock specifically from this FC warehouse
                op_id = f"FBA_DEDUCT_{order_id}_{sku}_{fc_code}_{line_item_id}".strip("_")
                movement = InventoryEventEngine.process_event(
                    db=db,
                    company_id=company_id,
                    product_sku=sku,
                    warehouse_id=target_wh_id,
                    quantity=shipped_qty,
                    event_type="DEDUCT",
                    source="Amazon_FBA_Shipment",
                    reference_id=f"{order_id}_{fc_code}",
                    metadata_payload={
                        "order_id": order_id,
                        "fc": fc_code,
                        "line_item_id": line_item_id,
                        "operation_id": op_id
                    },
                    allow_negative_stock=allow_negative_stock
                )

                # Parse shipment metadata & financials
                def _parse_dt(col_key: str) -> Optional[datetime]:
                    c = col_map.get(col_key)
                    if not c or pd.isna(row[c]):
                        return None
                    try:
                        dt_val = pd.to_datetime(str(row[c]).strip())
                        if pd.isna(dt_val):
                            return None
                        if getattr(dt_val, "tzinfo", None) is not None:
                            dt_val = dt_val.tz_convert("UTC").tz_localize(None)
                        return dt_val.to_pydatetime().replace(microsecond=0)
                    except Exception:
                        return None

                def _parse_num(col_key: str) -> Optional[float]:
                    c = col_map.get(col_key)
                    if not c or pd.isna(row[c]):
                        return None
                    try:
                        return float(row[c])
                    except Exception:
                        return None

                ship_dt = _parse_dt("shipment_date")
                purch_dt = _parse_dt("purchase_date") or ship_dt
                item_price = _parse_num("item_price")
                item_tax = _parse_num("item_tax")
                ship_state = str(row[col_map["ship_state"]]).strip() if col_map.get("ship_state") and pd.notna(row[col_map["ship_state"]]) else None
                bill_state = str(row[col_map["bill_state"]]).strip() if col_map.get("bill_state") and pd.notna(row[col_map["bill_state"]]) else None
                buyer_name = str(row[col_map["buyer_name"]]).strip() if col_map.get("buyer_name") and pd.notna(row[col_map["buyer_name"]]) else None
                f_ch = str(row[col_map["fulfillment_channel"]]).strip().upper() if col_map.get("fulfillment_channel") and pd.notna(row[col_map["fulfillment_channel"]]) else "AFN"
                net_type = AmazonNetworkType.MFN if f_ch == "MFN" else AmazonNetworkType.AFN

                # Update / insert corresponding live allocation (idempotent; never overwrite real MTR invoice_number)
                alloc = db.query(AmazonLiveAllocation).filter(
                    AmazonLiveAllocation.company_id == company_id,
                    AmazonLiveAllocation.order_id == order_id,
                    AmazonLiveAllocation.sku == sku,
                    AmazonLiveAllocation.status.notin_([AllocationStatus.RETURNED, AllocationStatus.REFUNDED])
                ).first()

                if alloc:
                    alloc.warehouse_id = target_wh_id
                    alloc.amazon_network_at_allocation = net_type
                    alloc.allocated_qty = max(alloc.allocated_qty or 0, shipped_qty)
                    alloc.reconciled_qty = max(alloc.reconciled_qty or 0, shipped_qty)
                    alloc.closed = True
                    alloc.status = AllocationStatus.SHIPPED
                    if ship_dt:
                        alloc.shipment_date = ship_dt
                        if not alloc.invoice_date:
                            alloc.invoice_date = ship_dt
                    if purch_dt and not alloc.order_date:
                        alloc.order_date = purch_dt
                    if ship_state or bill_state:
                        alloc.state_name = ship_state or bill_state
                    if buyer_name and not alloc.party_name:
                        alloc.party_name = buyer_name
                    if item_price is not None:
                        alloc.gross_amount = round(item_price, 2)
                        tax_v = round(item_tax or 0.0, 2)
                        alloc.tax_amount = tax_v
                        alloc.net_amount = round(item_price + tax_v, 2)
                    alloc.updated_at = datetime.utcnow()
                    counters["allocations_reconciled"] += 1
                else:
                    gross_v = round(item_price, 2) if item_price is not None else None
                    tax_v = round(item_tax or 0.0, 2) if item_price is not None else None
                    net_v = round(gross_v + tax_v, 2) if gross_v is not None else None
                    db.add(AmazonLiveAllocation(
                        company_id=company_id,
                        order_id=order_id,
                        amazon_line_item_id=line_item_id,
                        sku=sku,
                        warehouse_id=target_wh_id,
                        amazon_network_at_allocation=net_type,
                        allocated_qty=shipped_qty,
                        reconciled_qty=shipped_qty,
                        status=AllocationStatus.SHIPPED,
                        closed=True,
                        order_date=purch_dt,
                        invoice_date=ship_dt or purch_dt,
                        shipment_date=ship_dt,
                        gross_amount=gross_v,
                        tax_amount=tax_v,
                        net_amount=net_v,
                        party_name=buyer_name,
                        state_name=ship_state or bill_state,
                        created_at=purch_dt or datetime.utcnow(),
                        updated_at=datetime.utcnow(),
                    ))
                    db.flush()
                    counters["allocations_reconciled"] += 1

                counters["deductions_applied"] += 1
                counters["units_deducted"] += shipped_qty
                counters["fc_breakdown"][fc_code or "CENTRAL"] = counters["fc_breakdown"].get(fc_code or "CENTRAL", 0) + shipped_qty

                # Commit batch every 25 rows to release locks
                if counters["rows_processed"] % 25 == 0:
                    db.commit()
            except Exception as item_err:
                logger.error(f"Error deducting FC inventory for order {order_id}, sku {sku}, fc {fc_code}: {item_err}")
                dlq = AmazonDLQ(
                    company_id=company_id,
                    dlq_type=DLQType.DATA_MISMATCH,
                    reference_id=order_id,
                    error_message=str(item_err),
                    payload={"order_id": order_id, "sku": sku, "fc": fc_code}
                )
                db.add(dlq)
                db.commit()

        db.commit()

        return {
            "status": "SUCCESS",
            "rows_processed": counters["rows_processed"],
            "deductions_applied": counters["deductions_applied"],
            "units_deducted": counters["units_deducted"],
            "allocations_reconciled": counters["allocations_reconciled"],
            "fc_breakdown": counters["fc_breakdown"],
            "unknown_skus": list(counters["unknown_skus"]),
            "unmapped_fcs": list(counters["unmapped_fcs"])
        }

    @staticmethod
    def reconcile_financial_events(
        db: Session,
        company_id: int,
        days_back: int = 14,
    ) -> Dict[str, Any]:
        """
        Pulls SP-API Finances ShipmentEventList & RefundEventList:
        - Updates shipped allocations with exact Principal + Tax amounts and shipment_date.
        - Upserts RETURNED allocations for every RefundEvent and syncs into amazon_returns
          so instant/non-physical refunds are never missed.
        """
        from datetime import timedelta
        from app.services.amazon_client import get_amazon_client, SPAPIAmazonClient
        from app.services.amazon_service import AmazonService
        from app.services.amazon_returns_service import AmazonReturnsService

        client = get_amazon_client(company_id=company_id, db=db)
        if not isinstance(client, SPAPIAmazonClient):
            return {"skipped": True, "reason": "SP-API client not enabled"}

        end_dt = datetime.utcnow() - timedelta(minutes=3)
        start_dt = end_dt - timedelta(days=days_back)
        events = client.fetch_financial_events(start_date=start_dt, end_date=end_dt)

        products = db.query(Product.sku, Product.name).filter(Product.company_id == company_id).all()
        known_skus = {p.sku.strip().upper(): p.sku for p in products if p.sku}
        name_to_sku = {p.name.strip().upper(): p.sku for p in products if p.name and p.sku}

        shipments_updated = 0
        refunds_synced = 0

        def _parse_posted(val) -> Optional[datetime]:
            if not val:
                return None
            try:
                return datetime.fromisoformat(str(val).replace("Z", "+00:00")).replace(tzinfo=None)
            except Exception:
                return None

        for sh in (events.get("shipments") or []):
            sku = AmazonService.normalize_amazon_sku(sh["sku"], known_skus, name_to_sku=name_to_sku) or sh["sku"]
            alloc = db.query(AmazonLiveAllocation).filter(
                AmazonLiveAllocation.company_id == company_id,
                AmazonLiveAllocation.order_id == sh["order_id"],
                AmazonLiveAllocation.sku == sku,
                AmazonLiveAllocation.status.notin_([AllocationStatus.RETURNED, AllocationStatus.REFUNDED]),
            ).first()
            if not alloc:
                continue

            posted_dt = _parse_posted(sh.get("posted_date"))
            if alloc.status in (AllocationStatus.PENDING, AllocationStatus.UNSHIPPED):
                alloc.status = AllocationStatus.SHIPPED
                alloc.closed = True
            if posted_dt and not alloc.shipment_date:
                alloc.shipment_date = posted_dt
            if (sh.get("principal") or 0) > 0:
                gross_v = round(float(sh["principal"]), 2)
                tax_v = round(float(sh["tax"] or 0.0), 2)
                net_v = round(gross_v + tax_v, 2)
                if not alloc.net_amount or alloc.net_amount == 0:
                    alloc.gross_amount = gross_v
                    alloc.tax_amount = tax_v
                    alloc.net_amount = net_v
            alloc.updated_at = datetime.utcnow()
            shipments_updated += 1

        seen_refund_keys = set()
        for rf in (events.get("refunds") or []):
            sku = AmazonService.normalize_amazon_sku(rf["sku"], known_skus, name_to_sku=name_to_sku) or rf["sku"]
            oid = rf["order_id"]
            posted_dt = _parse_posted(rf.get("posted_date")) or datetime.utcnow()
            item_id = f"{rf['order_item_id']}_REF"

            # Avoid duplicate inserts within the same Finances batch
            if (oid, sku, item_id) in seen_refund_keys:
                continue

            orig_ship = db.query(AmazonLiveAllocation).filter(
                AmazonLiveAllocation.company_id == company_id,
                AmazonLiveAllocation.order_id == oid,
                AmazonLiveAllocation.sku == sku,
                AmazonLiveAllocation.status != AllocationStatus.RETURNED,
            ).first()

            existing_ref = db.query(AmazonLiveAllocation).filter(
                AmazonLiveAllocation.order_id == oid,
                AmazonLiveAllocation.sku == sku,
                AmazonLiveAllocation.amazon_line_item_id == item_id,
            ).first()
            if not existing_ref:
                existing_ref = db.query(AmazonLiveAllocation).filter(
                    AmazonLiveAllocation.company_id == company_id,
                    AmazonLiveAllocation.order_id == oid,
                    AmazonLiveAllocation.sku == sku,
                    AmazonLiveAllocation.status == AllocationStatus.RETURNED,
                ).first()

            gross_v = round(float(rf.get("principal") or 0.0), 2)
            tax_v = round(float(rf.get("tax") or 0.0), 2)
            net_v = round(gross_v + tax_v, 2)
            qty = max(1, int(rf.get("quantity") or 1))
            seen_refund_keys.add((oid, sku, item_id))

            if existing_ref:
                existing_ref.status = AllocationStatus.RETURNED
                existing_ref.closed = True
                if posted_dt and not existing_ref.shipment_date:
                    existing_ref.shipment_date = posted_dt
                if net_v > 0 and not existing_ref.net_amount:
                    existing_ref.gross_amount = gross_v
                    existing_ref.tax_amount = tax_v
                    existing_ref.net_amount = net_v
                existing_ref.updated_at = datetime.utcnow()
            else:
                db.add(AmazonLiveAllocation(
                    company_id=company_id,
                    order_id=oid,
                    amazon_line_item_id=item_id,
                    sku=sku,
                    warehouse_id=orig_ship.warehouse_id if orig_ship else None,
                    amazon_network_at_allocation=(
                        orig_ship.amazon_network_at_allocation if orig_ship else AmazonNetworkType.AFN
                    ),
                    allocated_qty=qty,
                    reconciled_qty=qty,
                    status=AllocationStatus.RETURNED,
                    closed=True,
                    order_date=orig_ship.order_date if orig_ship else posted_dt,
                    invoice_number=orig_ship.invoice_number if orig_ship else None,
                    invoice_date=orig_ship.invoice_date if orig_ship else posted_dt,
                    shipment_date=posted_dt,
                    gross_amount=gross_v if net_v > 0 else (orig_ship.gross_amount if orig_ship else 0.0),
                    tax_amount=tax_v if net_v > 0 else (orig_ship.tax_amount if orig_ship else 0.0),
                    net_amount=net_v if net_v > 0 else (orig_ship.net_amount if orig_ship else 0.0),
                    party_name=orig_ship.party_name if orig_ship else None,
                    state_name=orig_ship.state_name if orig_ship else None,
                    created_at=posted_dt,
                    updated_at=datetime.utcnow(),
                ))
                db.flush()
                refunds_synced += 1

        db.commit()
        ret_created, ret_updated = AmazonReturnsService.sync_returns_from_allocations(db, company_id=company_id)

        return {
            "status": "SUCCESS",
            "shipments_events": len(events.get("shipments") or []),
            "shipments_updated": shipments_updated,
            "refund_events": len(events.get("refunds") or []),
            "refund_allocations_created": refunds_synced,
            "amazon_returns_created": ret_created,
            "amazon_returns_updated": ret_updated,
        }
