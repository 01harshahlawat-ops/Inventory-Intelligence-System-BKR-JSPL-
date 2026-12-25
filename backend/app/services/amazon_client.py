import abc
import os
import logging
from typing import List, Dict, Any, Optional
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

class AmazonClient(abc.ABC):
    @abc.abstractmethod
    def fetch_orders(self, since: datetime = None) -> List[Dict[str, Any]]:
        """
        Fetch recent orders from Amazon.
        Each order should be a dict containing at least:
        - order_id: str
        - items: List[Dict] with 'sku' and 'quantity'
        """

class MockAmazonClient(AmazonClient):
    def fetch_orders(self, *args, **kwargs) -> List[Dict[str, Any]]:
        """
        Mock client disabled to prevent polluting the production database with fake orders.
        """
        return []

    def request_and_download_shipment_report(self, *args, **kwargs) -> str:
        return ""

class SPAPIAmazonClient(AmazonClient):
    def __init__(self, credentials_config: Optional[Dict[str, Any]] = None):
        try:
            from sp_api.api import Orders, Reports, Finances
            self.Orders = Orders
            self.Reports = Reports
            self.Finances = Finances
        except ImportError:
            logger.error("sp-api-python package is not installed. Run: pip install python-amazon-sp-api")
            self.Orders = None
            self.Reports = None
            self.Finances = None

        cfg = credentials_config or get_amazon_credentials()
        self.credentials = dict(
            refresh_token=cfg.get("refresh_token"),
            lwa_app_id=cfg.get("lwa_app_id"),
            lwa_client_secret=cfg.get("lwa_client_secret"),
        )
        if cfg.get("use_iam"):
            self.credentials.update(
                aws_secret_key=cfg.get("aws_secret_key"),
                aws_access_key=cfg.get("aws_access_key"),
                role_arn=cfg.get("role_arn"),
            )
        self.marketplace = cfg.get("marketplace_id") or "IN"
        self.seller_id = cfg.get("seller_id")
        
    def fetch_orders(
        self, 
        since: datetime = None, 
        existing_order_ids: set = None,
        on_page_callback = None,
        max_pages: int = None,
        refresh_order_ids: set = None
    ) -> List[Dict[str, Any]]:
        """
        Fetches orders from Amazon SP-API OrdersV0 with NextToken pagination support using LastUpdatedAfter
        so status transitions (Pending -> Shipped / Canceled) are always captured.
        Skips get_order_items calls for already-known finalized orders unless in refresh_order_ids.
        Calls on_page_callback(parsed_page) per page if provided for incremental processing.
        """
        if not self.Orders:
            logger.error("Cannot fetch orders. SP-API library missing.")
            return []
            
        try:
            import time
            from sp_api.base import Marketplaces
            marketplace = getattr(Marketplaces, self.marketplace, Marketplaces.IN)
            orders_api = self.Orders(credentials=self.credentials, marketplace=marketplace)
            
            safe_cutoff = datetime.utcnow() - timedelta(minutes=3)
            since_dt = since if since else (datetime.utcnow() - timedelta(days=7))
            if since_dt > safe_cutoff:
                since_dt = safe_cutoff
            last_updated_after = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            refresh_ids = refresh_order_ids or set()
            
            def fetch_with_backoff(call_fn, *args, **kwargs):
                retries = 4
                for attempt in range(retries):
                    try:
                        return call_fn(*args, **kwargs)
                    except Exception as e:
                        err_str = str(e)
                        err_low = err_str.lower()
                        is_retryable = (
                            "TooManyRequests" in err_str
                            or "QuotaExceeded" in err_str
                            or "429" in err_str
                            or "timed out" in err_low
                            or "timeout" in err_low
                            or "connection reset" in err_low
                            or "remotedisconnected" in err_low
                        )
                        if is_retryable:
                            wait_time = 2 ** (attempt + 1)
                            logger.warning(f"SP-API transient error/throttle (attempt {attempt + 1}/{retries}): {err_str}. Backing off for {wait_time}s...")
                            time.sleep(wait_time)
                            continue
                        raise e

            all_orders = []
            next_token = None
            page_num = 0
            existing_ids = existing_order_ids or set()

            while True:
                page_num += 1
                logger.info(f"Fetching Amazon orders page {page_num} (NextToken={'Yes' if next_token else 'Initial'})...")

                if next_token:
                    res = fetch_with_backoff(orders_api.get_orders, NextToken=next_token)
                else:
                    res = fetch_with_backoff(
                        orders_api.get_orders, 
                        LastUpdatedAfter=last_updated_after, 
                        OrderStatuses=["Pending", "Unshipped", "PartiallyShipped", "Shipped", "Canceled"]
                    )

                if not res or not hasattr(res, 'payload'):
                    break

                payload = res.payload or {}
                orders_data = payload.get("Orders", [])
                next_token = payload.get("NextToken")

                logger.info(f"Page {page_num} returned {len(orders_data)} orders. NextToken present: {bool(next_token)}")

                page_orders = []
                for amazon_order in orders_data:
                    order_id = amazon_order.get("AmazonOrderId")
                    status = amazon_order.get("OrderStatus")
                    fulfillment_channel = amazon_order.get("FulfillmentChannel", "MFN")
                    last_update_date = amazon_order.get("LastUpdateDate")
                    purchase_date = amazon_order.get("PurchaseDate")
                    order_total_dict = amazon_order.get("OrderTotal") or {}
                    total_amount = float(order_total_dict.get("Amount", 0.0) if order_total_dict else 0.0)
                    ship_addr = amazon_order.get("ShippingAddress") or {}
                    ship_state = ship_addr.get("StateOrRegion")
                    ship_city = ship_addr.get("City")

                    # Fetch items for new orders OR orders pending/unshipped transitioning state
                    parsed_items = []
                    should_fetch_items = (
                        (order_id not in existing_ids and status != "Canceled")
                        or (order_id in refresh_ids and status not in ("Pending", "Canceled"))
                    )
                    if should_fetch_items:
                        # Fetch order items for new/transitioning orders with rate limiting matching Amazon quota
                        time.sleep(1.0)
                        try:
                            items_res = fetch_with_backoff(orders_api.get_order_items, order_id)
                            items_data = (items_res.payload or {}).get("OrderItems", []) if items_res else []
                            for item in items_data:
                                item_price_dict = item.get("ItemPrice") or {}
                                item_tax_dict = item.get("ItemTax") or {}
                                parsed_items.append({
                                    "amazon_line_item_id": item.get("OrderItemId", "default"),
                                    "sku": item.get("SellerSKU"),
                                    "quantity": item.get("QuantityOrdered", 1),
                                    "quantity_shipped": item.get("QuantityShipped"),
                                    "price": float(item_price_dict.get("Amount", 0.0) if item_price_dict else 0.0),
                                    "item_tax": float(item_tax_dict.get("Amount", 0.0) if item_tax_dict else 0.0),
                                    "title": item.get("Title")
                                })
                        except Exception as item_err:
                            logger.error(f"Failed to fetch order items for {order_id}: {item_err}")

                    page_orders.append({
                        "order_id": order_id,
                        "status": status,
                        "fulfillment_channel": fulfillment_channel,
                        "items": parsed_items,
                        "purchase_date": purchase_date,
                        "total": total_amount,
                        "ship_state": ship_state,
                        "ship_city": ship_city,
                        "last_update_date": last_update_date,
                        "is_known_order": (order_id in existing_ids)
                    })

                all_orders.extend(page_orders)

                # Incremental commit callback
                if on_page_callback and callable(on_page_callback):
                    on_page_callback(page_orders)

                if not next_token:
                    logger.info("Reached last page of Amazon orders (no NextToken).")
                    break

                if max_pages and page_num >= max_pages:
                    logger.info(f"Reached max_pages limit ({max_pages}). Stopping pagination.")
                    break

                # Respect SP-API get_orders rate limit between pages
                time.sleep(1.5)

            return all_orders
        except Exception as e:
            logger.error(f"Failed to fetch orders from SP-API: {e}", exc_info=True)
            raise e

    def request_and_download_shipment_report(self, start_date: datetime, end_date: datetime = None) -> str:
        """
        Requests Amazon Fulfilled Shipments Report (GET_AMAZON_FULFILLED_SHIPMENTS_DATA_GENERAL),
        polls until processingStatus == 'DONE', and downloads the report document content (CSV/TSV string).
        """
        if not self.Reports:
            raise RuntimeError("SP-API Reports library not available")

        import time
        from sp_api.base import Marketplaces
        marketplace = getattr(Marketplaces, self.marketplace, Marketplaces.IN)
        reports_api = self.Reports(credentials=self.credentials, marketplace=marketplace)

        end_dt = end_date or (datetime.utcnow() - timedelta(minutes=2))
        logger.info(f"Requesting Amazon Fulfilled Shipments Report from {start_date} to {end_dt}...")

        # Reuse a recent DONE report covering the same window (created within 2 hours) to save quota
        try:
            existing = reports_api.get_reports(
                reportTypes=["GET_AMAZON_FULFILLED_SHIPMENTS_DATA_GENERAL"],
                processingStatuses=["DONE"],
                pageSize=5,
            )
            now_utc = datetime.utcnow()
            for r in (existing.payload or {}).get("reports", []):
                doc_id = r.get("reportDocumentId")
                ct_str = r.get("createdTime")
                ds_str = r.get("dataStartTime")
                if not (doc_id and ct_str and ds_str):
                    continue
                ct_dt = datetime.fromisoformat(ct_str.replace("Z", "+00:00")).replace(tzinfo=None)
                ds_dt = datetime.fromisoformat(ds_str.replace("Z", "+00:00")).replace(tzinfo=None)
                if (now_utc - ct_dt) <= timedelta(hours=2) and ds_dt <= start_date + timedelta(hours=6):
                    doc_res = reports_api.get_report_document(doc_id, download=True)
                    txt = (doc_res.payload or {}).get("document", "")
                    if txt and txt.strip():
                        return txt
        except Exception as e:
            logger.warning(f"Could not reuse existing shipment report: {e}")

        create_res = reports_api.create_report(
            reportType="GET_AMAZON_FULFILLED_SHIPMENTS_DATA_GENERAL",
            dataStartTime=start_date.strftime("%Y-%m-%dT%H:%M:%SZ"),
            dataEndTime=end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        report_id = (create_res.payload or {}).get("reportId")
        if not report_id:
            raise RuntimeError(f"Failed to create report: {create_res}")

        logger.info(f"Report created with ID: {report_id}. Waiting for Amazon processing...")
        max_attempts = 40
        for attempt in range(max_attempts):
            time.sleep(10)
            rep_res = reports_api.get_report(report_id)
            payload = rep_res.payload or {}
            status = payload.get("processingStatus")
            logger.info(f"Report {report_id} status: {status} (attempt {attempt + 1}/{max_attempts})")

            if status == "DONE":
                doc_id = payload.get("reportDocumentId")
                logger.info(f"Report ready! Downloading document {doc_id}...")
                doc_res = reports_api.get_report_document(doc_id, download=True)
                doc_payload = doc_res.payload or {}
                return doc_payload.get("document", "")
            elif status == "DONE_NO_DATA":
                return ""
            elif status in ("CANCELLED", "FATAL"):
                raise RuntimeError(f"Amazon report processing failed with status: {status}")

        raise TimeoutError("Timed out waiting for Amazon to generate shipment report.")

    def fetch_financial_events(self, start_date: datetime, end_date: Optional[datetime] = None) -> Dict[str, List[Dict[str, Any]]]:
        """
        Fetches ShipmentEventList and RefundEventList from SP-API FinancesV0 for [start_date, end_date].
        """
        if not self.Finances:
            raise RuntimeError("SP-API Finances library not available")

        import time
        from sp_api.base import Marketplaces

        marketplace = getattr(Marketplaces, self.marketplace, Marketplaces.IN)
        finances_api = self.Finances(credentials=self.credentials, marketplace=marketplace)

        safe_end = datetime.utcnow() - timedelta(minutes=3)
        end_dt = min(end_date, safe_end) if end_date else safe_end
        if start_date >= end_dt:
            start_date = end_dt - timedelta(days=1)

        def call_with_backoff(fn, **kwargs):
            for attempt in range(4):
                try:
                    return fn(**kwargs)
                except Exception as e:
                    err_str = str(e)
                    if "TooManyRequests" in err_str or "QuotaExceeded" in err_str or "429" in err_str:
                        wait_s = 2 ** (attempt + 1)
                        logger.warning(f"Finances API throttled, retrying in {wait_s}s...")
                        time.sleep(wait_s)
                        continue
                    raise

        def _parse_item_list(ev: Dict[str, Any], list_key: str, default_sign: float = 1.0) -> List[Dict[str, Any]]:
            order_id = ev.get("AmazonOrderId")
            posted_date = ev.get("PostedDate")
            marketplace_name = ev.get("MarketplaceName")
            parsed = []
            for item in (ev.get(list_key) or []):
                sku = (item.get("SellerSKU") or "").strip().upper()
                if not order_id or not sku:
                    continue
                qty = abs(int(item.get("QuantityShipped") or 1))
                principal = 0.0
                tax = 0.0
                for ch in (item.get("ItemChargeList") or item.get("ItemChargeAdjustmentList") or []):
                    ctype = (ch.get("ChargeType") or "").strip()
                    amt = float((ch.get("ChargeAmount") or {}).get("CurrencyAmount") or 0.0)
                    if ctype == "Principal":
                        principal += amt
                    elif ctype == "Tax":
                        tax += amt
                for tx in (item.get("ItemTaxWithheldList") or []):
                    for tc in (tx.get("TaxesWithheld") or []):
                        pass  # GST is in ItemChargeList Tax; TaxWithheld is TCS
                parsed.append({
                    "order_id": order_id.strip(),
                    "sku": sku,
                    "order_item_id": str(item.get("OrderItemId") or item.get("OrderAdjustmentItemId") or "default"),
                    "posted_date": posted_date,
                    "marketplace": marketplace_name,
                    "quantity": qty,
                    "principal": round(abs(principal) * default_sign, 2),
                    "tax": round(abs(tax) * default_sign, 2),
                })
            return parsed

        shipments: List[Dict[str, Any]] = []
        refunds: List[Dict[str, Any]] = []
        next_token = None

        while True:
            if next_token:
                res = call_with_backoff(finances_api.list_financial_events, NextToken=next_token)
            else:
                res = call_with_backoff(
                    finances_api.list_financial_events,
                    PostedAfter=start_date.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    PostedBefore=end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    MaxResultsPerPage=100,
                )
            payload = (res.payload or {}) if res else {}
            fe = payload.get("FinancialEvents") or {}
            for ev in (fe.get("ShipmentEventList") or []):
                shipments.extend(_parse_item_list(ev, "ShipmentItemList", 1.0))
            for ev in (fe.get("RefundEventList") or []):
                refunds.extend(_parse_item_list(ev, "ShipmentItemAdjustmentList", 1.0))

            next_token = payload.get("NextToken")
            if not next_token:
                break
            time.sleep(1.2)

        return {"shipments": shipments, "refunds": refunds}

    def fetch_mtr_report(self, report_type: str, start_date: datetime, end_date: Optional[datetime] = None) -> str:
        """Requests and downloads an Amazon GST MTR report (GET_GST_MTR_B2C_CUSTOM or GET_GST_MTR_B2B_CUSTOM)."""
        if not self.Reports:
            raise RuntimeError("SP-API Reports library not available")

        import time
        from sp_api.base import Marketplaces
        marketplace = getattr(Marketplaces, self.marketplace, Marketplaces.IN)
        reports_api = self.Reports(credentials=self.credentials, marketplace=marketplace)

        safe_end = datetime.utcnow() - timedelta(minutes=2)
        end_dt = min(end_date, safe_end) if end_date else safe_end
        if start_date >= end_dt:
            start_date = end_dt - timedelta(days=1)

        # Reuse an existing DONE MTR report covering [start_date, end_dt] generated in last 3 hours
        try:
            existing = reports_api.get_reports(
                reportTypes=[report_type],
                processingStatuses=["DONE"],
                pageSize=5,
            )
            now_utc = datetime.utcnow()
            for r in (existing.payload or {}).get("reports", []):
                doc_id = r.get("reportDocumentId")
                ct_str = r.get("createdTime")
                ds_str = r.get("dataStartTime")
                if not (doc_id and ct_str and ds_str):
                    continue
                ct_dt = datetime.fromisoformat(ct_str.replace("Z", "+00:00")).replace(tzinfo=None)
                ds_dt = datetime.fromisoformat(ds_str.replace("Z", "+00:00")).replace(tzinfo=None)
                if (now_utc - ct_dt) <= timedelta(hours=3) and ds_dt <= start_date + timedelta(hours=6):
                    doc_res = reports_api.get_report_document(doc_id, download=True)
                    txt = (doc_res.payload or {}).get("document", "")
                    if txt and txt.strip():
                        return txt
        except Exception as reuse_err:
            err_str = str(reuse_err)
            if "Unauthorized" in err_str or "forbidden" in err_str.lower() or "403" in err_str:
                raise PermissionError(
                    f"Amazon SP-API denied access to {report_type} (403 Unauthorized). "
                    "Enable the Tax Compliance / Finance & Accounting / Tax Invoicing role in Seller Central and re-authorize LWA_REFRESH_TOKEN."
                ) from reuse_err
            logger.warning(f"Could not reuse existing {report_type}: {reuse_err}")

        logger.info(f"Requesting Amazon MTR Report ({report_type}) from {start_date} to {end_dt}...")
        try:
            create_res = reports_api.create_report(
                reportType=report_type,
                dataStartTime=start_date.strftime("%Y-%m-%dT%H:%M:%SZ"),
                dataEndTime=end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
        except Exception as cr_err:
            err_str = str(cr_err)
            if "Unauthorized" in err_str or "forbidden" in err_str.lower() or "403" in err_str:
                raise PermissionError(
                    f"Amazon SP-API denied access to {report_type} (403 Unauthorized). "
                    "Enable the Tax Compliance / Finance & Accounting / Tax Invoicing role in Seller Central and re-authorize LWA_REFRESH_TOKEN."
                ) from cr_err
            raise

        report_id = (create_res.payload or {}).get("reportId")
        if not report_id:
            raise RuntimeError(f"Failed to create MTR report {report_type}: {create_res}")

        for _ in range(40):
            time.sleep(10)
            rep_res = reports_api.get_report(report_id)
            payload = rep_res.payload or {}
            status = payload.get("processingStatus")
            if status == "DONE":
                doc_id = payload.get("reportDocumentId")
                if not doc_id:
                    return ""
                doc_res = reports_api.get_report_document(doc_id, download=True)
                return (doc_res.payload or {}).get("document", "")
            if status == "DONE_NO_DATA":
                return ""
            if status in ("CANCELLED", "FATAL"):
                raise RuntimeError(f"MTR report {report_type} failed with status: {status}")

        raise TimeoutError(f"Timed out waiting for Amazon MTR report {report_type}.")

    def check_spapi_permissions(self) -> Dict[str, Any]:
        """
        Lightweight diagnostic checking which SP-API scopes/reports are authorized on current credentials.
        """
        from sp_api.base import Marketplaces
        marketplace = getattr(Marketplaces, self.marketplace, Marketplaces.IN)
        results: Dict[str, Any] = {}

        if self.Orders:
            try:
                oapi = self.Orders(credentials=self.credentials, marketplace=marketplace)
                oapi.get_orders(LastUpdatedAfter=(datetime.utcnow() - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ"))
                results["orders_api"] = {"authorized": True}
            except Exception as e:
                results["orders_api"] = {"authorized": False, "error": str(e)}

        if self.Finances:
            try:
                fapi = self.Finances(credentials=self.credentials, marketplace=marketplace)
                fapi.list_financial_events(
                    PostedAfter=(datetime.utcnow() - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    PostedBefore=(datetime.utcnow() - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    MaxResultsPerPage=1,
                )
                results["finances_api"] = {"authorized": True}
            except Exception as e:
                results["finances_api"] = {"authorized": False, "error": str(e)}

        if self.Reports:
            rapi = self.Reports(credentials=self.credentials, marketplace=marketplace)
            for key, rtype in [
                ("fulfilled_shipments", "GET_AMAZON_FULFILLED_SHIPMENTS_DATA_GENERAL"),
                ("fba_returns", "GET_FBA_FULFILLMENT_CUSTOMER_RETURNS_DATA"),
                ("mfn_returns", "GET_FLAT_FILE_RETURNS_DATA_BY_RETURN_DATE"),
                ("ledger_summary", "GET_LEDGER_SUMMARY_VIEW_DATA"),
                ("gst_mtr_b2c", "GET_GST_MTR_B2C_CUSTOM"),
                ("gst_mtr_b2b", "GET_GST_MTR_B2B_CUSTOM"),
            ]:
                try:
                    rapi.get_reports(reportTypes=[rtype], pageSize=1)
                    results[key] = {"authorized": True, "report_type": rtype}
                except Exception as e:
                    results[key] = {"authorized": False, "report_type": rtype, "error": str(e)}

        return results

    _DONE_REPORTS_CACHE: Dict[str, Any] = {}
    _LEDGER_DOC_CACHE: Dict[str, str] = {}

    def fetch_ledger_summary_report(
        self,
        target_date,
        max_wait_seconds: int = 35,
        allow_create: bool = True,
        prefetched_reports: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """
        Fetch Amazon FBA Ledger Summary View (GET_LEDGER_SUMMARY_VIEW_DATA) for target_date (IST).
        Reuses an existing DONE report covering target_date if available, otherwise requests and downloads one when allow_create is True.
        """
        if not self.Reports:
            raise RuntimeError("SP-API Reports library not available")

        import time
        from datetime import date as date_cls
        from sp_api.base import Marketplaces

        today_ist = (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()
        if isinstance(target_date, datetime):
            target_d = target_date.date()
        elif isinstance(target_date, str):
            target_d = datetime.strptime(target_date.strip()[:10], "%Y-%m-%d").date()
        elif isinstance(target_date, date_cls):
            target_d = target_date
        else:
            target_d = today_ist
        if target_d > today_ist:
            target_d = today_ist

        # IST day window in UTC: (target_d - 1 day) 18:30:00Z .. target_d 18:29:59Z
        ist_start_utc = datetime.combine(target_d - timedelta(days=1), datetime.min.time()) + timedelta(hours=18, minutes=30)
        ist_end_utc = datetime.combine(target_d, datetime.min.time()) + timedelta(hours=18, minutes=29, seconds=59)

        marketplace = getattr(Marketplaces, self.marketplace, Marketplaces.IN)
        reports_api = self.Reports(credentials=self.credentials, marketplace=marketplace)

        # 1. Check recent DONE ledger reports that cover target_d (using 1 cached get_reports call)
        try:
            reports_list = prefetched_reports
            if reports_list is None:
                cache_key = f"{getattr(self, 'marketplace', 'IN')}:{str(self.credentials.get('refresh_token', ''))[:16]}"
                now_ts = time.time()
                cached = SPAPIAmazonClient._DONE_REPORTS_CACHE.get(cache_key)
                if cached and (now_ts - cached["ts"]) < 300:
                    reports_list = cached["reports"]
                else:
                    existing = reports_api.get_reports(
                        reportTypes=["GET_LEDGER_SUMMARY_VIEW_DATA"],
                        processingStatuses=["DONE"],
                        pageSize=25,
                    )
                    reports_list = (existing.payload or {}).get("reports", [])
                    SPAPIAmazonClient._DONE_REPORTS_CACHE[cache_key] = {"ts": now_ts, "reports": reports_list}

            for r in reports_list:
                ds = r.get("dataStartTime")
                de = r.get("dataEndTime")
                doc_id = r.get("reportDocumentId")
                if not (ds and de and doc_id):
                    continue
                try:
                    ds_dt = datetime.fromisoformat(ds.replace("Z", "+00:00")).replace(tzinfo=None)
                    de_dt = datetime.fromisoformat(de.replace("Z", "+00:00")).replace(tzinfo=None)
                except Exception:
                    continue
                if ds_dt <= ist_start_utc + timedelta(hours=6) and de_dt >= ist_end_utc - timedelta(hours=6):
                    if doc_id in SPAPIAmazonClient._LEDGER_DOC_CACHE:
                        txt = SPAPIAmazonClient._LEDGER_DOC_CACHE[doc_id]
                    else:
                        doc_res = reports_api.get_report_document(doc_id, download=True)
                        txt = (doc_res.payload or {}).get("document", "")
                        if txt and txt.strip():
                            SPAPIAmazonClient._LEDGER_DOC_CACHE[doc_id] = txt
                    if txt and txt.strip():
                        return txt
        except Exception as e:
            logger.warning(f"Could not reuse existing Ledger report for {target_d}: {e}")

        # 2. Request a new daily FC-level ledger summary report
        if not allow_create:
            return ""
        create_res = reports_api.create_report(
            reportType="GET_LEDGER_SUMMARY_VIEW_DATA",
            dataStartTime=ist_start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            dataEndTime=ist_end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            reportOptions={"aggregatedByTimePeriod": "DAILY", "aggregateByLocation": "FC"},
        )
        report_id = (create_res.payload or {}).get("reportId")
        if not report_id:
            raise RuntimeError(f"Failed to create Ledger report: {create_res}")

        attempts = max(1, int(max_wait_seconds // 5))
        for _ in range(attempts):
            time.sleep(5)
            rep_res = reports_api.get_report(report_id)
            payload = rep_res.payload or {}
            status = payload.get("processingStatus")
            if status == "DONE":
                doc_id = payload.get("reportDocumentId")
                if not doc_id:
                    return ""
                doc_res = reports_api.get_report_document(doc_id, download=True)
                return (doc_res.payload or {}).get("document", "")
            if status in ("CANCELLED", "FATAL", "DONE_NO_DATA"):
                return ""

        logger.warning(f"Amazon Ledger report for {target_d} did not finish within {max_wait_seconds}s.")
        return ""


def _resolve_company_code(company_id: Optional[int] = None, company_code: Optional[str] = None, db=None) -> str:
    if company_code:
        return company_code.strip().upper()
    if company_id is not None and db is not None:
        try:
            from app.models.schema import Company
            comp = db.query(Company).filter(Company.id == company_id).first()
            if comp and comp.code:
                return comp.code.strip().upper()
        except Exception:
            pass
    if company_id == 2:
        return "BKR"
    if company_id == 3:
        return "JSPL"
    return "JSPL"


def get_amazon_credentials(company_id: Optional[int] = None, company_code: Optional[str] = None, db=None) -> Dict[str, Any]:
    """
    Resolve company-scoped Amazon SP-API credentials.
    - Prefers `{CODE}_*` env vars (e.g. `BKR_LWA_REFRESH_TOKEN`, `BKR_LWA_CLIENT_ID`, `BKR_LWA_CLIENT_SECRET`).
    - Only JSPL (`company_id == 3` / `JSPL`) falls back to legacy global unprefixed env vars (`LWA_*`),
      preventing BKR from accidentally pulling JSPL Amazon orders before BKR credentials are added.
    """
    code = _resolve_company_code(company_id=company_id, company_code=company_code, db=db)
    allow_global_fallback = (code == "JSPL")

    def _env(key: str, default: Optional[str] = None) -> Optional[str]:
        val = os.getenv(f"{code}_{key}")
        if val is not None and str(val).strip() != "":
            return str(val).strip()
        if allow_global_fallback:
            gval = os.getenv(key)
            if gval is not None and str(gval).strip() != "":
                return str(gval).strip()
        return default

    refresh_token = _env("LWA_REFRESH_TOKEN") or _env("SP_API_REFRESH_TOKEN")
    lwa_app_id = _env("LWA_CLIENT_ID") or _env("SP_API_LWA_APP_ID")
    lwa_client_secret = _env("LWA_CLIENT_SECRET") or _env("SP_API_LWA_CLIENT_SECRET")
    seller_id = _env("SELLER_ID")
    marketplace_id = _env("MARKETPLACE_ID", "IN")
    use_iam = (_env("SP_API_USE_IAM", "false") or "false").lower() in ("true", "1", "yes")
    aws_access_key = _env("AWS_ACCESS_KEY") or _env("SP_API_AWS_ACCESS_KEY")
    aws_secret_key = _env("AWS_SECRET_KEY") or _env("SP_API_AWS_SECRET_KEY")
    role_arn = _env("AWS_IAM_ROLE_ARN") or _env("SP_API_ROLE_ARN")

    explicit_client = (_env("AMAZON_CLIENT") or "").lower()
    has_lwa = bool(refresh_token and lwa_app_id and lwa_client_secret)
    if explicit_client in ("mock", "disabled", "false"):
        client_type = "mock"
    elif explicit_client == "spapi" or has_lwa:
        client_type = "spapi" if has_lwa else "mock"
    else:
        client_type = "mock"

    return {
        "company_code": code,
        "client_type": client_type,
        "configured": has_lwa and client_type == "spapi",
        "refresh_token": refresh_token,
        "lwa_app_id": lwa_app_id,
        "lwa_client_secret": lwa_client_secret,
        "seller_id": seller_id,
        "marketplace_id": marketplace_id,
        "use_iam": use_iam,
        "aws_access_key": aws_access_key,
        "aws_secret_key": aws_secret_key,
        "role_arn": role_arn,
    }


def get_amazon_connection_status(company_id: Optional[int] = None, company_code: Optional[str] = None, db=None) -> Dict[str, Any]:
    cfg = get_amazon_credentials(company_id=company_id, company_code=company_code, db=db)
    code = cfg["company_code"]
    prefix = f"{code}_" if code != "JSPL" else ""
    missing = []
    if not cfg.get("lwa_app_id"):
        missing.append(f"{prefix}LWA_CLIENT_ID")
    if not cfg.get("lwa_client_secret"):
        missing.append(f"{prefix}LWA_CLIENT_SECRET")
    if not cfg.get("refresh_token"):
        missing.append(f"{prefix}LWA_REFRESH_TOKEN")
    if not cfg.get("seller_id"):
        missing.append(f"{prefix}SELLER_ID")

    required_env_vars = [
        f"{code}_AMAZON_CLIENT=spapi",
        f"{code}_LWA_CLIENT_ID",
        f"{code}_LWA_CLIENT_SECRET",
        f"{code}_LWA_REFRESH_TOKEN",
        f"{code}_SELLER_ID",
        f"{code}_MARKETPLACE_ID=IN",
    ] if code != "JSPL" else [
        "AMAZON_CLIENT=spapi",
        "LWA_CLIENT_ID",
        "LWA_CLIENT_SECRET",
        "LWA_REFRESH_TOKEN",
        "SELLER_ID",
        "MARKETPLACE_ID=IN",
    ]

    return {
        "company_code": code,
        "configured": bool(cfg.get("configured")),
        "client_type": cfg.get("client_type"),
        "seller_id": cfg.get("seller_id"),
        "marketplace_id": cfg.get("marketplace_id"),
        "missing_fields": missing,
        "required_env_vars": required_env_vars,
    }


def get_amazon_client(company_id: Optional[int] = None, company_code: Optional[str] = None, db=None) -> AmazonClient:
    cfg = get_amazon_credentials(company_id=company_id, company_code=company_code, db=db)
    if cfg.get("configured"):
        return SPAPIAmazonClient(credentials_config=cfg)
    return MockAmazonClient()
