import logging
from datetime import datetime
from typing import Tuple
from sqlalchemy.orm import Session
from dateutil import parser

from app.services.amazon_returns_client import get_amazon_returns_client
from app.models.schema import AmazonReturn

logger = logging.getLogger(__name__)

def safe_parse_dt(dt_str) -> datetime:
    if not dt_str:
        return None
    try:
        from datetime import timezone
        dt = parser.parse(str(dt_str))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        try:
            return parser.isoparse(str(dt_str)).replace(tzinfo=None)
        except Exception:
            return None

class AmazonReturnsService:
    @staticmethod
    def sync_returns(db: Session, company_id: int, since: datetime = None) -> Tuple[int, int]:
        """
        Polls Amazon for returns, processes them idempotently, and logs the result.
        Returns a tuple of (records_created, records_updated).
        NOTE: Returns synced from Amazon do NOT revert inventory automatically.
        They are stored with inspection_status=None and require explicit human verification
        before any inventory movements occur.
        """
        client = get_amazon_returns_client(company_id=company_id, db=db)
        returns_data = client.fetch_returns(since=since)
        
        records_created = 0
        records_updated = 0
        failed_records = []
        
        valid_items = [r for r in returns_data if r.get("amazon_return_id") and r.get("order_item_id")]
        ret_ids = list({r["amazon_return_id"] for r in valid_items})
        
        existing_map = {}
        existing_order_sku_map = {}
        if ret_ids:
            existing_records = db.query(AmazonReturn).filter(
                AmazonReturn.company_id == company_id,
                AmazonReturn.amazon_return_id.in_(ret_ids)
            ).all()
            existing_map = {(er.amazon_return_id, er.order_item_id): er for er in existing_records}

        for er in db.query(AmazonReturn).filter(AmazonReturn.company_id == company_id).all():
            ok = (er.amazon_order_id or "").strip()
            sk = (er.sku or "").strip().upper()
            if ok and sk and (ok, sk) not in existing_order_sku_map:
                existing_order_sku_map[(ok, sk)] = er

        # Count how many LPNs appear per (order_id, sku) in this batch so multi-unit LPNs stay consolidated as 1 row
        batch_lpn_counts = {}
        for r in valid_items:
            rid = str(r.get("amazon_return_id") or "")
            if rid.startswith("LPN"):
                bk = ((r.get("amazon_order_id") or "").strip(), (r.get("sku") or "").strip().upper())
                batch_lpn_counts[bk] = batch_lpn_counts.get(bk, 0) + 1

        for return_data in valid_items:
            amazon_return_id = return_data.get("amazon_return_id")
            order_item_id = return_data.get("order_item_id")
            ord_id_clean = (return_data.get("amazon_order_id") or "").strip()
            sku_clean = (return_data.get("sku") or "").strip().upper()

            existing_return = (
                existing_map.get((amazon_return_id, order_item_id))
                or existing_order_sku_map.get((ord_id_clean, sku_clean))
            )
            
            requested_str = return_data.get("requested_at")
            received_str = return_data.get("received_at")
            
            requested_dt = safe_parse_dt(requested_str)
            received_dt = safe_parse_dt(received_str)
            
            try:
                if existing_return:
                    # Update status and timestamps if changed
                    updated = False
                    if return_data.get("return_status") and return_data.get("return_status") != existing_return.return_status:
                        existing_return.return_status = return_data.get("return_status")
                        updated = True
                    if received_dt and existing_return.received_at != received_dt:
                        existing_return.received_at = received_dt
                        updated = True
                    lpn_cnt = batch_lpn_counts.get((ord_id_clean, sku_clean), 0)
                    if lpn_cnt > (existing_return.quantity or 1):
                        existing_return.quantity = lpn_cnt
                        updated = True
                        
                    if updated:
                        existing_return.last_synced_at = datetime.utcnow()
                        records_updated += 1
                else:
                    # Create new unverified return (inspection_status=None)
                    new_return = AmazonReturn(
                        company_id=company_id,
                        amazon_return_id=amazon_return_id,
                        amazon_order_id=return_data.get("amazon_order_id"),
                        order_item_id=order_item_id,
                        sku=return_data.get("sku"),
                        asin=return_data.get("asin"),
                        product_name=return_data.get("product_name"),
                        quantity=return_data.get("quantity") or 1,
                        return_reason=return_data.get("return_reason"),
                        return_status=return_data.get("return_status") or "Received",
                        inspection_status=None,  # Must be explicitly verified before restock
                        requested_at=requested_dt,
                        received_at=received_dt,
                        last_synced_at=datetime.utcnow()
                    )
                    db.add(new_return)
                    existing_map[(amazon_return_id, order_item_id)] = new_return
                    if ord_id_clean and sku_clean:
                        existing_order_sku_map[(ord_id_clean, sku_clean)] = new_return
                    records_created += 1
            except Exception as e:
                logger.error(
                    f"Amazon return failed for record_id={amazon_return_id}",
                    exc_info=True
                )
                failed_records.append({
                    "record_id": amazon_return_id,
                    "error": str(e)
                })
                continue

        if records_created > 0 or records_updated > 0:
            db.commit()

        if failed_records:
            raise Exception(f"PartialBatchFailureException: {failed_records}")

        # Also synchronize MFN and FC returns from amazon_live_allocations
        try:
            alloc_created, alloc_updated = AmazonReturnsService.sync_returns_from_allocations(db, company_id=company_id)
            records_created += alloc_created
            records_updated += alloc_updated
        except Exception as alloc_err:
            logger.error(f"Error syncing returns from allocations: {alloc_err}", exc_info=True)
            
        return records_created, records_updated

    @staticmethod
    def sync_returns_from_allocations(db: Session, company_id: int) -> Tuple[int, int]:
        """
        Synchronizes all return / refund records from amazon_live_allocations (both MFN and FC)
        into amazon_returns table so warehouse staff can verify, inspect, and restock them.
        """
        from app.models.schema import AmazonLiveAllocation, AllocationStatus, AmazonNetworkType, Product

        alloc_returns = (
            db.query(AmazonLiveAllocation)
            .filter(
                AmazonLiveAllocation.company_id == company_id,
                AmazonLiveAllocation.status == AllocationStatus.RETURNED
            )
            .all()
        )

        if not alloc_returns:
            return 0, 0

        # Prefetch existing return keys AND existing (order_id, sku) pairs so we never duplicate LPN/MTR rows
        existing_rows = (
            db.query(AmazonReturn.amazon_return_id, AmazonReturn.order_item_id, AmazonReturn.amazon_order_id, AmazonReturn.sku)
            .filter(AmazonReturn.company_id == company_id)
            .all()
        )
        existing_keys = {(r[0], r[1]) for r in existing_rows}
        existing_order_skus = {
            ((r[2] or "").strip(), (r[3] or "").strip().upper())
            for r in existing_rows
            if r[2] and r[3]
        }

        # Group RETURNED allocations by (order_id, upper(sku)) stripping _REF/_refund line-item suffixes
        import re as _re
        grouped_allocs = {}
        for a in alloc_returns:
            ok = (a.order_id or "").strip()
            sk = (a.sku or "").strip().upper()
            if not ok or not sk:
                continue
            base_lid = _re.sub(r"_(?:REF|refund)(?:_\d+)?$", "", str(a.amazon_line_item_id or "").strip(), flags=_re.IGNORECASE) or f"{ok}-{sk}"
            entry = grouped_allocs.setdefault((ok, sk), {"alloc": a, "base_qty": {}})
            entry["base_qty"][base_lid] = max(entry["base_qty"].get(base_lid, 0), abs(int(a.allocated_qty or a.reconciled_qty or 1)))

        # Prefetch product SKU to name map
        prod_map = {
            p[0]: p[1]
            for p in db.query(Product.sku, Product.name)
            .filter(Product.company_id == company_id)
            .all()
        }

        created = 0
        updated = 0

        for (ok, sk), info in grouped_allocs.items():
            if (ok, sk) in existing_order_skus:
                continue
            a = info["alloc"]
            is_mfn = (
                a.amazon_network_at_allocation == AmazonNetworkType.MFN or
                a.warehouse_id == 38 or
                (a.invoice_number and a.invoice_number.upper().startswith("IN-"))
            )
            channel = "MFN" if is_mfn else "AFN"
            ret_id = f"{channel}-{a.invoice_number or a.order_id}"
            item_id = a.amazon_line_item_id or f"{a.order_id}-{a.sku}"

            if (ret_id, item_id) in existing_keys:
                continue

            existing_keys.add((ret_id, item_id))
            existing_order_skus.add((ok, sk))
            prod_name = prod_map.get(a.sku) or a.sku
            qty_tot = max(1, sum(info["base_qty"].values()))

            new_ret = AmazonReturn(
                company_id=company_id,
                amazon_return_id=ret_id,
                amazon_order_id=a.order_id,
                order_item_id=item_id,
                sku=a.sku,
                asin=None,
                product_name=prod_name,
                quantity=qty_tot,
                return_reason=f"{channel} Customer Return ({a.invoice_number or 'Standard'})",
                return_status="Received",
                inspection_status=None,
                requested_at=a.order_date or a.shipment_date,
                received_at=a.shipment_date or a.order_date,
                last_synced_at=datetime.utcnow()
            )
            db.add(new_ret)
            created += 1

        if created > 0:
            db.commit()

        return created, updated
