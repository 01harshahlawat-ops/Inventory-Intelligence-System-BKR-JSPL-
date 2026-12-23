import React, { forwardRef } from 'react';
import styles from './SalesChallanRenderer.module.css';
import { amountInWords } from '../../utils/amountInWords';
import { formatDate } from '../../utils/dateUtils';

const fmt2 = (val) => {
  const n = Number(val || 0);
  return Number.isFinite(n) ? n.toFixed(2) : '0.00';
};

const SalesChallanRenderer = forwardRef(({ challan }, ref) => {
  if (!challan) return null;

  const seller = challan.seller_snapshot || {};
  const buyer = challan.buyer_snapshot || {};
  const shipMeta = challan.shipping_snapshot || {};
  const extrasByIdx = {};
  (shipMeta.item_extras || []).forEach((ex) => {
    if (ex && ex.index !== undefined) extrasByIdx[ex.index] = ex;
  });

  const isBkr =
    seller.company_id === 2 ||
    (seller.code || '').toUpperCase() === 'BKR' ||
    (seller.name || '').toUpperCase().includes('RAMAN');

  const sellerGstin = seller.gstin || (isBkr ? '04AEFPS6301F1ZU' : '04AAFCJ8215N1ZC');
  const sellerName = seller.name || (isBkr ? 'B.K.RAMAN & CO' : 'JAGAN SHOPSMART PVT LTD');
  const formerly = seller.formerly !== undefined ? seller.formerly : (isBkr ? '(FORMERLY JAGAN HARDWARE)' : '');
  const sellerAddress = seller.address || 'PLOT NO 150, INDUSTRIAL & BUSINESS PARK, PHASE-2, CHANDIGARH-160002';
  const sellerGodown = seller.godown || shipMeta.warehouse_name || '';
  const sellerStateCode = seller.state_code || '04';
  const sellerPhones = seller.phone || '9914130130, 9872607929, 9501200185';

  const buyerName = buyer.name || 'Walk-in Customer';
  const buyerStateCode = buyer.state_code || sellerStateCode;
  const buyerGstin = (buyer.invoice_type || '').toUpperCase() === 'B2C' ? '' : (buyer.gstin || '');
  const buyerPhone = buyer.phone || buyer.mobile || '';
  const terms = buyer.payment_terms || challan.transport_mode || 'CREDIT';
  const salesman = buyer.salesman || 'NIL';
  const billDate = formatDate(challan.challan_date || challan.created_at, '');

  const isInterState =
    shipMeta.is_inter_state !== undefined
      ? Boolean(shipMeta.is_inter_state)
      : Boolean(buyerStateCode && sellerStateCode && buyerStateCode !== sellerStateCode);

  const items = Array.isArray(challan.items) ? challan.items : [];

  const slabs = {
    0: { taxable: 0, cgst: 0, sgst: 0, igst: 0 },
    5: { taxable: 0, cgst: 0, sgst: 0, igst: 0 },
    12: { taxable: 0, cgst: 0, sgst: 0, igst: 0 },
    18: { taxable: 0, cgst: 0, sgst: 0, igst: 0 },
    28: { taxable: 0, cgst: 0, sgst: 0, igst: 0 },
  };

  let totalQty = 0;
  let totalTaxable = 0;
  let totalCgst = 0;
  let totalSgst = 0;
  let totalIgst = 0;

  const computedRows = items.map((item, idx) => {
    const ext = extrasByIdx[idx] || {};
    const qty = Number(item.quantity || 0);
    const freeQty = Number(ext.free_qty || 0);
    const rate = Number(item.unit_price || 0);
    const cdPct = Number(ext.cd_percent || 0);
    const gstRate = Number(item.tax_rate || 0);
    const gross = qty * rate;
    const discAmt = gross * (cdPct / 100);
    const taxable = ext.taxable_amount !== undefined ? Number(ext.taxable_amount) : Math.max(0, gross - discAmt);

    let cgst = 0;
    let sgst = 0;
    let igst = 0;
    if (isInterState) {
      igst = ext.igst !== undefined ? Number(ext.igst) : taxable * (gstRate / 100);
    } else {
      cgst = ext.cgst !== undefined ? Number(ext.cgst) : taxable * (gstRate / 200);
      sgst = ext.sgst !== undefined ? Number(ext.sgst) : taxable * (gstRate / 200);
    }

    totalQty += qty;
    totalTaxable += taxable;
    totalCgst += cgst;
    totalSgst += sgst;
    totalIgst += igst;

    const roundedRate = Math.round(gstRate);
    const key = slabs[roundedRate] ? roundedRate : 18;
    slabs[key].taxable += taxable;
    slabs[key].cgst += cgst;
    slabs[key].sgst += sgst;
    slabs[key].igst += igst;

    const rawName = item.product_name_snapshot || '';
    const sku = item.sku_snapshot || '';
    const displayName =
      sku && rawName && !rawName.toUpperCase().includes(sku.toUpperCase())
        ? `${sku} ${rawName}`
        : rawName || sku;

    return {
      sn: idx + 1,
      itemName: displayName,
      pack: ext.pack_grade || '',
      hsn: item.hsn_snapshot || '',
      qty,
      freeQty,
      rate,
      cdPct,
      sch: ext.sch_value || '',
      gstRate,
      amount: taxable,
    };
  });

  const rawNet = totalTaxable + (isInterState ? totalIgst : totalCgst + totalSgst);
  const netAmount = shipMeta.net_amount !== undefined ? Math.round(Number(shipMeta.net_amount)) : Math.round(rawNet);
  const roundOff = shipMeta.round_off !== undefined ? Number(shipMeta.round_off) : Number((netAmount - rawNet).toFixed(2));

  let wordsText = amountInWords(netAmount);
  if (wordsText && !wordsText.endsWith('Only')) {
    wordsText = `${wordsText} Only`;
  }

  const fillerCount = Math.max(0, 12 - computedRows.length);
  const bankDetails = seller.bank_details || {};
  const bankLine = bankDetails.account_no
    ? `${bankDetails.bank_name || ''} A/C: ${bankDetails.account_no} IFSC: ${bankDetails.ifsc || ''}`
    : '';

  return (
    <div className={styles.sheet} ref={ref}>
      {/* Top Bar */}
      <div className={styles.topBar}>
        <div className={styles.topLeft}>GST NO.{sellerGstin}</div>
        <div className={styles.topCenterTitle}>SALE CHALLAN</div>
        <div className={styles.topRight}>PH: {sellerPhones}</div>
      </div>

      {/* Company Block */}
      <div className={styles.companyBlock}>
        <div>
          <span className={styles.companyTitle}>{sellerName}</span>
          {formerly && <span className={styles.formerlyText}>{formerly}</span>}
        </div>
        <div className={styles.companySubline}>{sellerAddress}</div>
        {sellerGodown && <div className={styles.companySubline}>{sellerGodown}</div>}
        <div className={styles.companySubline}>GST STATE CODE: {sellerStateCode}</div>
      </div>

      {/* Party & Challan Metadata */}
      <div className={styles.partyMetaGrid}>
        <div className={styles.partyLeft}>
          <div className={styles.partyName}>M/S :{buyerName}</div>
          {buyer.address ? <div style={{ fontSize: '11.5px' }}>{buyer.address}</div> : null}
          <div style={{ fontWeight: 700, fontSize: '12px' }}>GST STATE : {buyerStateCode}</div>
          <div className={styles.partySubRow}>
            <span>GST NO.: {buyerGstin}</span>
            <span>PHONE NO. : {buyerPhone}</span>
          </div>
        </div>
        <div>
          <table className={styles.metaRightTable}>
            <tbody>
              <tr>
                <td className={styles.metaKey}>BILL NO.</td>
                <td className={styles.metaSep}>:</td>
                <td style={{ fontWeight: 700 }}>{challan.challan_number}</td>
              </tr>
              <tr>
                <td className={styles.metaKey}>DATE</td>
                <td className={styles.metaSep}>:</td>
                <td>{billDate}</td>
              </tr>
              <tr>
                <td className={styles.metaKey}>TERMS</td>
                <td className={styles.metaSep}>:</td>
                <td>{terms}</td>
              </tr>
              <tr>
                <td className={styles.metaKey}>Salesman</td>
                <td className={styles.metaSep}>:</td>
                <td>{salesman}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      {/* Items Table */}
      <table className={styles.itemsTable}>
        <thead>
          <tr>
            <th style={{ width: '4%' }}>SN</th>
            <th style={{ width: '27%' }}>ITEM NAME</th>
            <th style={{ width: '9%' }}>PACK</th>
            <th style={{ width: '10%' }}>HSN CODE</th>
            <th style={{ width: '7%' }}>QTY.</th>
            <th style={{ width: '6%' }}>FREE</th>
            <th style={{ width: '9%' }}>RATE</th>
            <th style={{ width: '7%' }}>CD(%)</th>
            <th style={{ width: '5%' }}>SCH</th>
            <th style={{ width: '7%' }}>TAX(%)</th>
            <th style={{ width: '9%' }}>AMOUNT</th>
          </tr>
        </thead>
        <tbody>
          {computedRows.map((row) => (
            <tr key={row.sn}>
              <td className={styles.centerCell}>{row.sn}</td>
              <td className={styles.itemNameCell}>{row.itemName}</td>
              <td className={styles.centerCell}>{row.pack}</td>
              <td className={styles.centerCell}>{row.hsn}</td>
              <td className={styles.numCell}>{fmt2(row.qty)}</td>
              <td className={styles.numCell}>{row.freeQty > 0 ? fmt2(row.freeQty) : ''}</td>
              <td className={styles.numCell}>{fmt2(row.rate)}</td>
              <td className={styles.numCell}>{row.cdPct > 0 ? fmt2(row.cdPct) : ''}</td>
              <td className={styles.centerCell}>{row.sch}</td>
              <td className={styles.numCell}>{fmt2(row.gstRate)}</td>
              <td className={styles.numCell}>{fmt2(row.amount)}</td>
            </tr>
          ))}
          {Array.from({ length: fillerCount }).map((_, idx) => (
            <tr key={`filler-${idx}`} className={styles.spacerRow}>
              <td></td><td></td><td></td><td></td><td></td><td></td>
              <td></td><td></td><td></td><td></td><td></td>
            </tr>
          ))}
        </tbody>
      </table>

      {/* Totals & Tax Summary */}
      <div className={styles.totalsBlock}>
        <div className={styles.totalsLeft}>
          <div className={styles.amountWordsBar}>Rs.: {wordsText}</div>
          <table className={styles.slabTable}>
            <thead>
              <tr>
                <th style={{ width: '20%' }}>GST TAX %</th>
                <th style={{ width: '22%' }}>Taxable Amount</th>
                <th style={{ width: '19%' }}>CGST Tax</th>
                <th style={{ width: '19%' }}>SGST Tax</th>
                <th style={{ width: '20%' }}>IGST Tax</th>
              </tr>
            </thead>
            <tbody>
              {[
                { key: 0, label: 'Taxfree' },
                { key: 5, label: '5%' },
                { key: 12, label: '12%' },
                { key: 18, label: '18%' },
                { key: 28, label: '28%' },
              ].map((s) => {
                const row = slabs[s.key];
                const hasVal = row.taxable > 0;
                return (
                  <tr key={s.key}>
                    <td className={styles.slabLabel}>{s.label}</td>
                    <td className={styles.numCell}>{hasVal ? fmt2(row.taxable) : ''}</td>
                    <td className={styles.numCell}>{hasVal && row.cgst > 0 ? fmt2(row.cgst) : ''}</td>
                    <td className={styles.numCell}>{hasVal && row.sgst > 0 ? fmt2(row.sgst) : ''}</td>
                    <td className={styles.numCell}>{hasVal && row.igst > 0 ? fmt2(row.igst) : ''}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <table className={styles.totalsRightTable}>
          <tbody>
            <tr>
              <td style={{ fontWeight: 700 }}>TOTAL</td>
              <td className={styles.numCell} style={{ width: '25%' }}>{totalQty}</td>
              <td className={styles.numCell} style={{ width: '38%' }}>{fmt2(totalTaxable)}</td>
            </tr>
            {isInterState ? (
              <tr>
                <td colSpan="2" style={{ fontWeight: 700 }}>IGST</td>
                <td className={styles.numCell}>{fmt2(totalIgst)}</td>
              </tr>
            ) : (
              <>
                <tr>
                  <td colSpan="2" style={{ fontWeight: 700 }}>CGST</td>
                  <td className={styles.numCell}>{fmt2(totalCgst)}</td>
                </tr>
                <tr>
                  <td colSpan="2" style={{ fontWeight: 700 }}>SGST</td>
                  <td className={styles.numCell}>{fmt2(totalSgst)}</td>
                </tr>
              </>
            )}
            <tr>
              <td colSpan="2" style={{ fontWeight: 700 }}>Round Off</td>
              <td className={styles.numCell}>{roundOff.toFixed(2)}</td>
            </tr>
            <tr>
              <td colSpan="2" style={{ fontWeight: 700 }}>Net Amount</td>
              <td className={styles.numCell}>{Math.round(netAmount)}</td>
            </tr>
          </tbody>
        </table>
      </div>

      {/* Bank Details & Terms */}
      <div className={styles.footerBank}>
        Bank Details:{bankLine ? ` ${bankLine}` : ''}
      </div>
      <div className={styles.termsSection}>
        <div className={styles.termsHeaderRow}>
          <span>Terms &amp; Conditions:-</span>
          <span>E.&amp;.O.E</span>
        </div>
        <div>1. Please obtain proper receipt for the payment made or goods returned or short received if any firm will not be responsible.</div>
        <div>2. Interest at 24% p.a will be charged if payment is not made within 2 weeks from the date of invoice.</div>
        <div>3. All disputes subject to CHANDIGARH jurisdiction only.</div>
        <div>4. Please take note of expiry date &amp; report to us 1 month prior to the expiry date for needful action.</div>
      </div>

      <div className={styles.computerFooter}>
        THIS IS A COMPUTER GENERATED INVOICE HENCE NO SIGNATURE IS REQUIRED.
      </div>
    </div>
  );
});

SalesChallanRenderer.displayName = 'SalesChallanRenderer';

export default SalesChallanRenderer;
