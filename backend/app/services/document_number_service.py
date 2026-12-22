from sqlalchemy.orm import Session
from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError
from app.models.schema import DocumentSequence, DocumentTypeEnum, Company
import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

class DocumentNumberService:

    @staticmethod
    def get_last_sale_number(db: Session, company_id: int, prefix: str) -> tuple[int, int]:
        """
        Scan existing sales for this company and prefix, returning (max_numeric_val, digits_length).
        Supports formats like:
          - GST-253
          - JGST-17
          - BKR-GST-534
          - BKR/26-27/00012
          - GST/253
        """
        from app.models.schema import Sale
        prefix_clean = prefix.strip().upper()
        sales = db.query(Sale.bill_number, Sale.invoice_number).filter(
            Sale.company_id == company_id,
            Sale.status != "Cancelled"
        ).all()

        pattern_strict = re.compile(rf'^{re.escape(prefix_clean)}(?:/[0-9\-]+)?[-/]?(\d+)$', re.IGNORECASE)
        pattern_prefix = re.compile(rf'^(?:[A-Z0-9]+-)?{re.escape(prefix_clean)}(?:/[0-9\-]+)?[-/]?(\d+)$', re.IGNORECASE)

        max_num = 0
        found_len = 0
        for s in sales:
            for val in (s.invoice_number, s.bill_number):
                if not val:
                    continue
                val = val.strip()
                # Skip internal tracking timestamp strings (e.g. JSPL-20261008-110948698692-2DE3E0)
                if re.search(r'\d{8}-\d{6}', val):
                    continue
                m = pattern_strict.match(val) or pattern_prefix.match(val)
                if m:
                    num_str = m.group(1)
                    num = int(num_str)
                    if num > max_num:
                        max_num = num
                        found_len = len(num_str)
        return max_num, found_len

    @staticmethod
    def get_last_dispatch_number(db: Session, company_id: int, prefix: str, fiscal_year: str) -> int:
        """Scan existing FCDispatches for this prefix and fiscal year to find highest number."""
        from app.models.schema import FCDispatch
        pattern = f"{prefix}/{fiscal_year}/%"
        dispatches = db.query(FCDispatch.dispatch_number).filter(
            FCDispatch.dispatch_number.like(pattern)
        ).all()
        max_num = 0
        for (d_num,) in dispatches:
            if not d_num:
                continue
            m = re.search(r'(\d+)$', d_num.strip())
            if m:
                num = int(m.group(1))
                if num > max_num:
                    max_num = num
        return max_num

    @staticmethod
    def get_last_challan_number(db: Session, company_id: int, prefix: str, fiscal_year: str) -> int:
        """Scan existing DeliveryChallans for this prefix and fiscal year to find highest number."""
        from app.models.schema import DeliveryChallan
        pattern = f"{prefix}/{fiscal_year}/%"
        challans = db.query(DeliveryChallan.challan_number).filter(
            DeliveryChallan.challan_number.like(pattern)
        ).all()
        max_num = 0
        for (c_num,) in challans:
            if not c_num:
                continue
            m = re.search(r'(\d+)$', c_num.strip())
            if m:
                num = int(m.group(1))
                if num > max_num:
                    max_num = num
        return max_num

    @staticmethod
    def get_last_return_number(db: Session, company_id: int, prefix: str) -> tuple[int, int]:
        """
        Scan existing SalesReturns for this company and prefix, returning (max_numeric_val, digits_length).
        Supports formats like:
          - SR-001
          - SR-15
          - GGSR-001
          - GGSR-241
        """
        from app.models.schema import SalesReturn
        prefix_clean = prefix.strip().upper()
        returns = db.query(SalesReturn.return_number).filter(
            SalesReturn.company_id == company_id,
            SalesReturn.status != "Cancelled"
        ).all()

        pattern = re.compile(rf'^{re.escape(prefix_clean)}[-/]?(\d+)$', re.IGNORECASE)

        max_num = 0
        found_len = 0
        for (val,) in returns:
            if not val:
                continue
            val = val.strip()
            m = pattern.match(val)
            if m:
                num_str = m.group(1)
                num = int(num_str)
                if num > max_num:
                    max_num = num
                    found_len = len(num_str)
        return max_num, found_len

    @staticmethod
    def get_last_sales_challan_number(db: Session, company_id: int, prefix: str = "SCH") -> tuple[int, int]:
        """Scan DeliveryChallans for prefix (e.g., SCH-262) returning (max_num, digits_len)."""
        from app.models.schema import DeliveryChallan
        prefix_clean = (prefix or "SCH").strip().upper()
        rows = db.query(DeliveryChallan.challan_number).filter(
            DeliveryChallan.company_id == company_id,
            DeliveryChallan.status != "Cancelled",
        ).all()

        pattern = re.compile(rf"^{re.escape(prefix_clean)}[-/]?(\d+)$", re.IGNORECASE)
        max_num = 0
        found_len = 0
        for (val,) in rows:
            if not val:
                continue
            m = pattern.match(val.strip())
            if m:
                num_str = m.group(1)
                num = int(num_str)
                if num > max_num:
                    max_num = num
                    found_len = len(num_str)
        return max_num, found_len

    @staticmethod
    def sync_sales_challan_sequence(
        db: Session,
        company_id: int,
        prefix: str,
        fiscal_year: str,
        number_used: int,
    ):
        """Set CHALLAN DocumentSequence last_number so next Sales Challan continues from prev + 1."""
        pref = (prefix or "SCH").strip().upper()
        rows = db.query(DocumentSequence).filter(
            DocumentSequence.company_id == company_id,
            DocumentSequence.document_type == DocumentTypeEnum.CHALLAN,
            DocumentSequence.prefix == pref,
        ).with_for_update().all()

        if rows:
            for r in rows:
                r.last_number = number_used
        else:
            db.add(DocumentSequence(
                company_id=company_id,
                document_type=DocumentTypeEnum.CHALLAN,
                fiscal_year=fiscal_year,
                prefix=pref,
                last_number=number_used,
            ))
        db.flush()

    @staticmethod
    def _sales_challan_floor(company_id: int, prefix: str) -> int:
        pref = (prefix or "SCH").strip().upper()
        if company_id == 2 and pref == "SCH":
            return 261  # BKR starts at SCH-262
        if company_id == 3 and pref == "CH":
            return 21   # JSPL starts at CH-22
        return 0

    @staticmethod
    def get_sales_challan_preview(
        db: Session,
        company_id: int,
        fiscal_year: str,
        prefix: str = "SCH",
    ) -> dict:
        """Preview next auto-increment Sales Challan number without incrementing."""
        from app.models.schema import DeliveryChallan
        pref = (prefix or "SCH").strip().upper()
        last_num, _ = DocumentNumberService.get_last_sales_challan_number(db, company_id, pref)
        seq = db.query(DocumentSequence).filter(
            DocumentSequence.company_id == company_id,
            DocumentSequence.document_type == DocumentTypeEnum.CHALLAN,
            DocumentSequence.prefix == pref,
        ).order_by(DocumentSequence.id.desc()).first()

        floor_min = DocumentNumberService._sales_challan_floor(company_id, pref)
        base_num = seq.last_number if (seq is not None and seq.last_number is not None) else max(last_num, floor_min)
        next_num = max(base_num, floor_min) + 1
        formatted = f"{pref}-{next_num}"
        while db.query(DeliveryChallan.id).filter(DeliveryChallan.challan_number == formatted).first():
            next_num += 1
            formatted = f"{pref}-{next_num}"

        last_disp = next_num - 1
        return {
            "company_id": company_id,
            "prefix": pref,
            "last_number": last_disp,
            "formatted_last_number": f"{pref}-{last_disp}" if last_disp > 0 else None,
            "next_number": next_num,
            "formatted_next_number": formatted,
        }

    @staticmethod
    def resolve_and_sync_sales_challan_number(
        db: Session,
        company_id: int,
        prefix: str,
        fiscal_year: str,
        custom_number: Optional[str] = None,
        auto_increment: bool = True,
    ) -> str:
        """
        Validate a user-entered Sales Challan number (or auto-increment prev + 1)
        and synchronize DocumentSequence so subsequent challans auto-increment cleanly.
        """
        from app.models.schema import DeliveryChallan
        pref = (prefix or "SCH").strip().upper()

        if custom_number is not None and str(custom_number).strip():
            raw = str(custom_number).strip().upper()
            if re.fullmatch(r"\d+", raw):
                num_val = int(raw)
                formatted = f"{pref}-{num_val}"
            else:
                m_pref = re.fullmatch(rf"{re.escape(pref)}[-\s/]*0*(\d+)", raw)
                if m_pref:
                    num_val = int(m_pref.group(1))
                    formatted = f"{pref}-{num_val}"
                else:
                    formatted = raw
                    m_tail = re.search(r"(\d+)$", raw)
                    num_val = int(m_tail.group(1)) if m_tail else None

            if db.query(DeliveryChallan.id).filter(DeliveryChallan.challan_number == formatted).first():
                raise ValueError(f"Sales Challan number '{formatted}' already exists. Please use a different number.")

            if auto_increment and num_val is not None:
                DocumentNumberService.sync_sales_challan_sequence(db, company_id, pref, fiscal_year, num_val)
            return formatted

        last_num, _ = DocumentNumberService.get_last_sales_challan_number(db, company_id, pref)
        floor_min = DocumentNumberService._sales_challan_floor(company_id, pref)
        seq_rows = db.query(DocumentSequence).filter(
            DocumentSequence.company_id == company_id,
            DocumentSequence.document_type == DocumentTypeEnum.CHALLAN,
            DocumentSequence.prefix == pref,
        ).order_by(DocumentSequence.id.desc()).with_for_update().all()
        seq = seq_rows[0] if seq_rows else None

        if seq is not None and seq.last_number is not None:
            next_num = max(seq.last_number, floor_min) + 1
            seq.last_number = next_num
        else:
            next_num = max(last_num, floor_min) + 1
            seq = DocumentSequence(
                company_id=company_id,
                document_type=DocumentTypeEnum.CHALLAN,
                fiscal_year=fiscal_year,
                prefix=pref,
                last_number=next_num,
            )
            db.add(seq)
            seq_rows = [seq]
            db.flush()

        formatted = f"{pref}-{next_num}"
        while db.query(DeliveryChallan.id).filter(DeliveryChallan.challan_number == formatted).first():
            next_num += 1
            formatted = f"{pref}-{next_num}"
        for r in seq_rows:
            r.last_number = next_num
        db.flush()
        return formatted

    @staticmethod
    def _format_sale_number(prefix: str, num: int, digits_len: int = 0) -> str:
        pref = prefix.strip().upper()
        if pref == 'SR':
            return f"SR-{num}"
        if pref in ['SERVICE', 'SERV', 'BKR', 'JSPL', 'GST', 'JGST', 'GGSR']:
            pad = max(3, digits_len)
            return f"{pref}-{num:0{pad}d}" if num < (10 ** pad) else f"{pref}-{num}"
        elif digits_len >= 3:
            return f"{pref}-{num:0{digits_len}d}" if num < (10 ** digits_len) else f"{pref}-{num}"
        elif digits_len > 0:
            return f"{pref}-{num:0{digits_len}d}" if num < (10 ** digits_len) else f"{pref}-{num}"
        else:
            return f"{pref}-{num}"

    @staticmethod
    def get_next_number_preview(
        db: Session,
        company_id: int,
        document_type: DocumentTypeEnum,
        fiscal_year: str,
        prefix_override: str = None
    ) -> dict:
        """
        Preview what the next auto-generated document number will be without incrementing.
        """
        company = db.query(Company).filter(Company.id == company_id).first()
        company_prefix = company.code if company and company.code else f"COMP{company_id}"
        prefix = (prefix_override or company_prefix).strip().upper()

        if document_type == DocumentTypeEnum.SALE:
            last_sale_num, digits_len = DocumentNumberService.get_last_sale_number(db, company_id, prefix)

            seq = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.fiscal_year == fiscal_year,
                DocumentSequence.prefix == prefix
            ).first()

            current_max = max(seq.last_number if seq else 0, last_sale_num)
            next_num = current_max + 1
            formatted = DocumentNumberService._format_sale_number(prefix, next_num, digits_len)
            formatted_last = (
                DocumentNumberService._format_sale_number(prefix, current_max, digits_len)
                if current_max > 0
                else None
            )

            return {
                "company_id": company_id,
                "company_code": company_prefix,
                "prefix": prefix,
                "last_number": current_max,
                "formatted_last_number": formatted_last,
                "next_number": next_num,
                "formatted_next_number": formatted
            }
        elif document_type == DocumentTypeEnum.DISPATCH:
            last_dispatch_num = DocumentNumberService.get_last_dispatch_number(db, company_id, prefix, fiscal_year)
            seq = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.fiscal_year == fiscal_year,
                DocumentSequence.prefix == prefix
            ).first()
            current_max = max(seq.last_number if seq else 0, last_dispatch_num)
            next_num = current_max + 1
            formatted = f"{prefix}/{fiscal_year}/{next_num:05d}"
            return {
                "prefix": prefix,
                "last_number": current_max,
                "next_number": next_num,
                "formatted_next_number": formatted
            }
        elif document_type == DocumentTypeEnum.CHALLAN:
            last_challan_num = DocumentNumberService.get_last_challan_number(db, company_id, prefix, fiscal_year)
            seq = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.fiscal_year == fiscal_year,
                DocumentSequence.prefix == prefix
            ).first()
            current_max = max(seq.last_number if seq else 0, last_challan_num)
            next_num = current_max + 1
            formatted = f"{prefix}/{fiscal_year}/{next_num:05d}"
            return {
                "prefix": prefix,
                "last_number": current_max,
                "next_number": next_num,
                "formatted_next_number": formatted
            }
        elif document_type == DocumentTypeEnum.RETURN:
            from app.models.schema import SalesReturn
            prefix = (prefix_override or "SR").strip().upper()
            last_return_num, digits_len = DocumentNumberService.get_last_return_number(db, company_id, prefix)
            seq = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.prefix == prefix
            ).order_by(DocumentSequence.id.desc()).first()
            floor_min = 19 if prefix == "SR" else (260 if prefix == "GGSR" else 0)
            if seq is not None and seq.last_number is not None:
                base_num = seq.last_number
            else:
                base_num = max(last_return_num, floor_min)
            next_num = base_num + 1
            pad_len = 0 if prefix == "SR" else max(3, digits_len)
            formatted = DocumentNumberService._format_sale_number(prefix, next_num, pad_len)
            while db.query(SalesReturn.id).filter(SalesReturn.return_number == formatted).first():
                next_num += 1
                formatted = DocumentNumberService._format_sale_number(prefix, next_num, pad_len)
            return {
                "prefix": prefix,
                "last_number": next_num - 1,
                "next_number": next_num,
                "formatted_next_number": formatted
            }
        else:
            seq = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.fiscal_year == fiscal_year,
                DocumentSequence.prefix == prefix
            ).first()
            current_max = seq.last_number if seq else 0
            next_num = current_max + 1
            formatted = f"{prefix}/{fiscal_year}/{next_num:05d}"
            return {
                "prefix": prefix,
                "last_number": current_max,
                "next_number": next_num,
                "formatted_next_number": formatted
            }

    @staticmethod
    def sync_sequence_with_number(
        db: Session,
        company_id: int,
        prefix: str,
        fiscal_year: str,
        number_used: int
    ):
        """
        Synchronize DocumentSequence when a custom number is used so auto-generation continues from last + 1.
        """
        prefix = prefix.strip().upper()
        seq = db.query(DocumentSequence).filter(
            DocumentSequence.company_id == company_id,
            DocumentSequence.document_type == DocumentTypeEnum.SALE,
            DocumentSequence.fiscal_year == fiscal_year,
            DocumentSequence.prefix == prefix
        ).with_for_update().first()

        if seq:
            if number_used > seq.last_number:
                seq.last_number = number_used
        else:
            seq = DocumentSequence(
                company_id=company_id,
                document_type=DocumentTypeEnum.SALE,
                fiscal_year=fiscal_year,
                prefix=prefix,
                last_number=number_used
            )
            db.add(seq)
        db.flush()

    @staticmethod
    def normalize_custom_return_number(prefix: str, custom_number: str) -> tuple[str, Optional[int]]:
        """
        Normalize user-entered return number (e.g., '265' -> 'GGSR-265', '25' -> 'SR-25')
        and extract its trailing integer for prev+1 sequencing.
        """
        pref = (prefix or "SR").strip().upper()
        raw = (custom_number or "").strip().upper()
        if not raw:
            return ("", None)

        pad_len = 0 if pref == "SR" else 3
        if re.fullmatch(r"\d+", raw):
            num_val = int(raw)
            return (DocumentNumberService._format_sale_number(pref, num_val, pad_len), num_val)

        m_pref = re.fullmatch(rf"{re.escape(pref)}[-\s/]*0*(\d+)", raw)
        if m_pref:
            num_val = int(m_pref.group(1))
            return (DocumentNumberService._format_sale_number(pref, num_val, pad_len), num_val)

        m_tail = re.search(r"(\d+)$", raw)
        num_val = int(m_tail.group(1)) if m_tail else None
        return (raw, num_val)

    @staticmethod
    def sync_return_sequence(
        db: Session,
        company_id: int,
        prefix: str,
        fiscal_year: str,
        number_used: int
    ):
        """
        Set RETURN DocumentSequence last_number to number_used so next return is prev + 1.
        """
        pref = (prefix or "SR").strip().upper()
        rows = db.query(DocumentSequence).filter(
            DocumentSequence.company_id == company_id,
            DocumentSequence.document_type == DocumentTypeEnum.RETURN,
            DocumentSequence.prefix == pref
        ).with_for_update().all()

        if rows:
            for r in rows:
                r.last_number = number_used
        else:
            db.add(DocumentSequence(
                company_id=company_id,
                document_type=DocumentTypeEnum.RETURN,
                fiscal_year=fiscal_year,
                prefix=pref,
                last_number=number_used
            ))
        db.flush()

    @staticmethod
    def resolve_and_sync_return_number(
        db: Session,
        company_id: int,
        prefix: str,
        fiscal_year: str,
        custom_number: Optional[str] = None,
        exclude_return_id: Optional[int] = None
    ) -> str:
        """
        Validate a user-entered return number (or auto-generate prev + 1 if omitted)
        and synchronize DocumentSequence so the subsequent bill takes prev + 1.
        """
        from app.models.schema import SalesReturn
        pref = (prefix or "SR").strip().upper()
        if custom_number is not None and str(custom_number).strip():
            formatted, num_val = DocumentNumberService.normalize_custom_return_number(pref, str(custom_number))
            if not formatted:
                raise ValueError("Return number cannot be empty.")

            dup_q = db.query(SalesReturn.id).filter(SalesReturn.return_number == formatted)
            if exclude_return_id:
                dup_q = dup_q.filter(SalesReturn.id != exclude_return_id)
            if dup_q.first():
                raise ValueError(f"Return number '{formatted}' already exists. Please use a different number.")

            if num_val is not None:
                DocumentNumberService.sync_return_sequence(db, company_id, pref, fiscal_year, num_val)
            return formatted

        return DocumentNumberService.generate_number(
            db=db,
            company_id=company_id,
            document_type=DocumentTypeEnum.RETURN,
            fiscal_year=fiscal_year,
            prefix_override=pref
        )

    @staticmethod
    def generate_number(
        db: Session,
        company_id: int,
        document_type: DocumentTypeEnum,
        fiscal_year: str,
        prefix_override: str = None
    ) -> str:
        company = db.query(Company).filter(Company.id == company_id).first()
        company_prefix = company.code if company and company.code else f"COMP{company_id}"
        
        if prefix_override:
            prefix = prefix_override.strip().upper()
        else:
            if document_type == DocumentTypeEnum.RETURN:
                prefix = "SR"
            elif document_type != DocumentTypeEnum.SALE:
                prefix = f"{company_prefix}/{document_type.value}"
            else:
                prefix = company_prefix

        # Special handling for SALE: always base on MAX(existing sales, seq.last_number) + 1
        if document_type == DocumentTypeEnum.SALE:
            last_sale_num, digits_len = DocumentNumberService.get_last_sale_number(db, company_id, prefix)

            seq = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.fiscal_year == fiscal_year,
                DocumentSequence.prefix == prefix
            ).with_for_update().first()

            if seq:
                current_max = max(seq.last_number, last_sale_num)
                seq.last_number = current_max + 1
                next_num = seq.last_number
            else:
                next_num = last_sale_num + 1
                seq = DocumentSequence(
                    company_id=company_id,
                    document_type=document_type,
                    fiscal_year=fiscal_year,
                    prefix=prefix,
                    last_number=next_num
                )
                db.add(seq)
                try:
                    db.flush()
                except IntegrityError:
                    db.rollback()
                    seq = db.query(DocumentSequence).filter(
                        DocumentSequence.company_id == company_id,
                        DocumentSequence.document_type == document_type,
                        DocumentSequence.fiscal_year == fiscal_year,
                        DocumentSequence.prefix == prefix
                    ).with_for_update().first()
                    current_max = max(seq.last_number, last_sale_num)
                    seq.last_number = current_max + 1
                    next_num = seq.last_number

            from app.models.schema import Sale
            from sqlalchemy import or_
            db.flush()
            candidate = DocumentNumberService._format_sale_number(prefix, next_num, digits_len)
            while db.query(Sale.id).filter(
                Sale.company_id == company_id,
                Sale.status != "Cancelled",
                or_(Sale.invoice_number == candidate, Sale.bill_number == candidate)
            ).first():
                next_num += 1
                seq.last_number = next_num
                candidate = DocumentNumberService._format_sale_number(prefix, next_num, digits_len)
                db.flush()
            return candidate

        # Handling for DISPATCH: always base on MAX(existing dispatches, seq.last_number) + 1
        if document_type == DocumentTypeEnum.DISPATCH:
            from app.models.schema import FCDispatch
            last_dispatch_num = DocumentNumberService.get_last_dispatch_number(db, company_id, prefix, fiscal_year)

            seq = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.fiscal_year == fiscal_year,
                DocumentSequence.prefix == prefix
            ).with_for_update().first()

            if seq:
                current_max = max(seq.last_number, last_dispatch_num)
                seq.last_number = current_max + 1
                next_num = seq.last_number
            else:
                next_num = last_dispatch_num + 1
                seq = DocumentSequence(
                    company_id=company_id,
                    document_type=document_type,
                    fiscal_year=fiscal_year,
                    prefix=prefix,
                    last_number=next_num
                )
                db.add(seq)
                try:
                    db.flush()
                except IntegrityError:
                    db.rollback()
                    seq = db.query(DocumentSequence).filter(
                        DocumentSequence.company_id == company_id,
                        DocumentSequence.document_type == document_type,
                        DocumentSequence.fiscal_year == fiscal_year,
                        DocumentSequence.prefix == prefix
                    ).with_for_update().first()
                    current_max = max(seq.last_number, last_dispatch_num)
                    seq.last_number = current_max + 1
                    next_num = seq.last_number

            db.flush()
            # Double safety check: loop until candidate does not exist in DB
            candidate = f"{prefix}/{fiscal_year}/{next_num:05d}"
            while db.query(FCDispatch.id).filter(FCDispatch.dispatch_number == candidate).first():
                next_num += 1
                seq.last_number = next_num
                candidate = f"{prefix}/{fiscal_year}/{next_num:05d}"
                db.flush()

            return candidate

        # Handling for CHALLAN: always base on MAX(existing challans, seq.last_number) + 1
        if document_type == DocumentTypeEnum.CHALLAN:
            from app.models.schema import DeliveryChallan
            last_challan_num = DocumentNumberService.get_last_challan_number(db, company_id, prefix, fiscal_year)

            seq = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.fiscal_year == fiscal_year,
                DocumentSequence.prefix == prefix
            ).with_for_update().first()

            if seq:
                current_max = max(seq.last_number, last_challan_num)
                seq.last_number = current_max + 1
                next_num = seq.last_number
            else:
                next_num = last_challan_num + 1
                seq = DocumentSequence(
                    company_id=company_id,
                    document_type=document_type,
                    fiscal_year=fiscal_year,
                    prefix=prefix,
                    last_number=next_num
                )
                db.add(seq)
                try:
                    db.flush()
                except IntegrityError:
                    db.rollback()
                    seq = db.query(DocumentSequence).filter(
                        DocumentSequence.company_id == company_id,
                        DocumentSequence.document_type == document_type,
                        DocumentSequence.fiscal_year == fiscal_year,
                        DocumentSequence.prefix == prefix
                    ).with_for_update().first()
                    current_max = max(seq.last_number, last_challan_num)
                    seq.last_number = current_max + 1
                    next_num = seq.last_number

            db.flush()
            candidate = f"{prefix}/{fiscal_year}/{next_num:05d}"
            while db.query(DeliveryChallan.id).filter(DeliveryChallan.challan_number == candidate).first():
                next_num += 1
                seq.last_number = next_num
                candidate = f"{prefix}/{fiscal_year}/{next_num:05d}"
                db.flush()

            return candidate

        # Handling for RETURN: base on DocumentSequence.last_number + 1 (or MAX(existing returns, floor) if no seq)
        if document_type == DocumentTypeEnum.RETURN:
            from app.models.schema import SalesReturn
            prefix = (prefix_override or "SR").strip().upper()
            last_return_num, digits_len = DocumentNumberService.get_last_return_number(db, company_id, prefix)
            floor_min = 19 if prefix == "SR" else (260 if prefix == "GGSR" else 0)

            seq_rows = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.prefix == prefix
            ).order_by(DocumentSequence.id.desc()).with_for_update().all()
            seq = seq_rows[0] if seq_rows else None

            if seq is not None and seq.last_number is not None:
                next_num = seq.last_number + 1
                seq.last_number = next_num
            else:
                next_num = max(last_return_num, floor_min) + 1
                seq = DocumentSequence(
                    company_id=company_id,
                    document_type=document_type,
                    fiscal_year=fiscal_year,
                    prefix=prefix,
                    last_number=next_num
                )
                db.add(seq)
                seq_rows = [seq]
                try:
                    db.flush()
                except IntegrityError:
                    db.rollback()
                    seq_rows = db.query(DocumentSequence).filter(
                        DocumentSequence.company_id == company_id,
                        DocumentSequence.document_type == document_type,
                        DocumentSequence.prefix == prefix
                    ).order_by(DocumentSequence.id.desc()).with_for_update().all()
                    seq = seq_rows[0]
                    base = seq.last_number if seq.last_number is not None else max(last_return_num, floor_min)
                    next_num = base + 1
                    seq.last_number = next_num

            db.flush()
            pad_len = 0 if prefix == "SR" else max(3, digits_len)
            candidate = DocumentNumberService._format_sale_number(prefix, next_num, pad_len)
            while db.query(SalesReturn.id).filter(SalesReturn.return_number == candidate).first():
                next_num += 1
                seq.last_number = next_num
                candidate = DocumentNumberService._format_sale_number(prefix, next_num, pad_len)
                db.flush()

            for r in seq_rows:
                r.last_number = next_num
            db.flush()

            return candidate

        # Standard handling for other document types
        result = db.execute(
            update(DocumentSequence)
            .where(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.fiscal_year == fiscal_year,
                DocumentSequence.prefix == prefix
            )
            .values(last_number=DocumentSequence.last_number + 1)
        )

        if result.rowcount > 0:
            seq = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.fiscal_year == fiscal_year,
                DocumentSequence.prefix == prefix
            ).first()
            return f"{prefix}/{fiscal_year}/{seq.last_number:05d}"

        try:
            seq = DocumentSequence(
                company_id=company_id,
                document_type=document_type,
                fiscal_year=fiscal_year,
                prefix=prefix,
                last_number=1
            )
            db.add(seq)
            db.flush()
            return f"{prefix}/{fiscal_year}/00001"
        except IntegrityError:
            db.rollback()
            result = db.execute(
                update(DocumentSequence)
                .where(
                    DocumentSequence.company_id == company_id,
                    DocumentSequence.document_type == document_type,
                    DocumentSequence.fiscal_year == fiscal_year,
                    DocumentSequence.prefix == prefix
                )
                .values(last_number=DocumentSequence.last_number + 1)
            )

            seq = db.query(DocumentSequence).filter(
                DocumentSequence.company_id == company_id,
                DocumentSequence.document_type == document_type,
                DocumentSequence.fiscal_year == fiscal_year,
                DocumentSequence.prefix == prefix
            ).first()
            return f"{prefix}/{fiscal_year}/{seq.last_number:05d}"
