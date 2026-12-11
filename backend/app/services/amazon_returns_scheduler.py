import logging
import os
import time
from datetime import datetime

from app.models.db import SessionLocal
from app.models.schema import Company, CompanySettings, AmazonReturnSyncLog
from app.services.amazon_returns_service import AmazonReturnsService
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)

def run_amazon_returns_sync_job(company_id: int):
    """
    Executes the Amazon Returns Sync for a specific company, logs the execution,
    and handles failures gracefully.
    """
    db = SessionLocal()
    start_time = datetime.utcnow()
    start_time_ts = time.time()
    
    # Create the running log
    log_entry = AmazonReturnSyncLog(
        company_id=company_id,
        started_at=start_time,
        status="Running"
    )
    db.add(log_entry)
    db.commit()
    db.refresh(log_entry)
    
    status = "Failed"
    error_msg = None
    records_created = 0
    records_updated = 0
    
    try:
        # Perform the physical FBA/MFN returns sync
        records_created, records_updated = AmazonReturnsService.sync_returns(db, company_id=company_id)
        try:
            from app.services.amazon_reconciliation_service import AmazonReconciliationService
            fin_res = AmazonReconciliationService.reconcile_financial_events(db, company_id=company_id, days_back=14)
            records_created += int(fin_res.get("amazon_returns_created") or 0)
            records_updated += int(fin_res.get("amazon_returns_updated") or 0)
        except Exception as fin_err:
            logger.warning(f"Non-fatal Finances refund sync error for company {company_id}: {fin_err}")
        status = "Success"
    except Exception as e:
        logger.error(f"Amazon Returns Sync failed for company {company_id}: {e}", exc_info=True)
        error_msg = str(e)
        raise
    finally:
        end_time_ts = time.time()
        
        # Update the log
        log_entry.completed_at = datetime.utcnow()
        log_entry.duration = end_time_ts - start_time_ts
        log_entry.status = status
        log_entry.error_message = error_msg
        log_entry.records_created = records_created
        log_entry.records_updated = records_updated
        
        try:
            db.commit()
        except Exception as e:
            logger.error(f"Failed to update AmazonReturnSyncLog for company {company_id}: {e}", exc_info=True)
            raise
        db.close()

def _orchestrate_amazon_returns_sync():
    """
    Orchestrator: fetches all active companies that have amazon returns sync enabled
    OR SP-API credentials configured, and runs the sync job for each one.
    """
    from app.services.amazon_client import get_amazon_connection_status
    db = SessionLocal()
    try:
        companies = db.query(Company).outerjoin(
            CompanySettings, Company.id == CompanySettings.company_id
        ).filter(
            Company.status.in_(["ACTIVE", "Active"])
        ).all()

        for company in companies:
            conn = get_amazon_connection_status(company_id=company.id, company_code=company.code)
            if not conn["configured"]:
                continue
            logger.info(f"Triggering Amazon Returns Sync for company {company.code} (ID: {company.id})")
            run_amazon_returns_sync_job(company_id=company.id)
    finally:
        db.close()

def register_amazon_returns_jobs(scheduler):
    """
    Registers the Amazon Returns Sync orchestrator in the main APScheduler instance.
    Configurable via AMAZON_RETURNS_POLL_INTERVAL_MINUTES, defaulting to 60 minutes.
    """
    returns_interval = int(os.getenv("AMAZON_RETURNS_POLL_INTERVAL_MINUTES", "60"))
    scheduler.add_job(
        _orchestrate_amazon_returns_sync,
        IntervalTrigger(minutes=returns_interval),
        id="amazon_returns_sync",
        replace_existing=True
    )
    logger.info(f"Registered Amazon Returns Sync job (Interval: {returns_interval}m)")
