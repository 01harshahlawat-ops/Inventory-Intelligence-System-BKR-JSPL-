import React, { useState, useEffect } from 'react';
import { einvoiceService } from '../../services/einvoice';
import { handleApiError } from '../../utils/errorHandler';

const toDateInput = (raw) => {
  if (!raw) return '';
  const str = String(raw).trim();
  if (/^\d{4}-\d{2}-\d{2}/.test(str)) return str.slice(0, 10);
  return '';
};

const ManualIRNModal = ({ sale, onClose, onSaved }) => {
  const initialIrn = sale?.einvoice?.irn || sale?.einvoice_irn || '';
  const initialAckNo = sale?.einvoice?.ack_no || sale?.einvoice_ack_no || '';
  const initialAckDate = toDateInput(sale?.einvoice?.ack_date || sale?.einvoice_ack_date);
  const initialQr = sale?.einvoice?.qr_code_data || sale?.einvoice_qr_code_data || '';
  const initialEwb = sale?.eway_bill_number || '';
  const hasExistingIrn = Boolean(initialIrn) || (sale?.einvoice?.status || sale?.einvoice_status) === 'GENERATED';

  const [irn, setIrn] = useState(initialIrn);
  const [ackNo, setAckNo] = useState(initialAckNo);
  const [ackDate, setAckDate] = useState(initialAckDate);
  const [signedQr, setSignedQr] = useState(initialQr);
  const [ewayBillNumber, setEwayBillNumber] = useState(initialEwb);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setIrn(sale?.einvoice?.irn || sale?.einvoice_irn || '');
    setAckNo(sale?.einvoice?.ack_no || sale?.einvoice_ack_no || '');
    setAckDate(toDateInput(sale?.einvoice?.ack_date || sale?.einvoice_ack_date));
    setSignedQr(sale?.einvoice?.qr_code_data || sale?.einvoice_qr_code_data || '');
    setEwayBillNumber(sale?.eway_bill_number || '');
  }, [sale]);

  if (!sale) return null;

  const billLabel = sale.invoice_number || sale.bill_number || `#${sale.id}`;

  const handleSave = async (e) => {
    e.preventDefault();
    const cleanedIrn = irn.trim();
    if (!cleanedIrn) {
      alert('Please enter the IRN Number.');
      return;
    }
    try {
      setSaving(true);
      const res = await einvoiceService.updateManualIRN(sale.id, {
        irn: cleanedIrn,
        ack_no: ackNo.trim(),
        ack_date: ackDate || '',
        signed_qr: signedQr.trim() || undefined,
        eway_bill_number: ewayBillNumber.trim(),
        clear_irn: false,
      });
      if (onSaved) await onSaved(res);
      onClose();
    } catch (err) {
      handleApiError(err, `Failed to update IRN for ${billLabel}`);
    } finally {
      setSaving(false);
    }
  };

  const handleClear = async () => {
    if (!window.confirm(`Clear IRN data from ${billLabel}?`)) return;
    try {
      setSaving(true);
      const res = await einvoiceService.updateManualIRN(sale.id, { clear_irn: true });
      if (onSaved) await onSaved(res);
      onClose();
    } catch (err) {
      handleApiError(err, `Failed to clear IRN for ${billLabel}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(15, 23, 42, 0.55)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 1050,
        padding: '16px',
      }}
      onClick={() => !saving && onClose()}
    >
      <div
        style={{
          background: '#ffffff',
          borderRadius: '10px',
          width: '100%',
          maxWidth: '520px',
          boxShadow: '0 20px 35px rgba(15, 23, 42, 0.25)',
          overflow: 'hidden',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div
          style={{
            padding: '14px 18px',
            borderBottom: '1px solid #e2e8f0',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            background: '#f8fafc',
          }}
        >
          <div>
            <h3 style={{ margin: 0, fontSize: '16px', color: '#0f172a' }}>
              {hasExistingIrn ? 'Edit E-Invoice IRN' : 'Update E-Invoice IRN'} — {billLabel}
            </h3>
            <div style={{ fontSize: '12px', color: '#64748b', marginTop: '2px' }}>
              {sale.customer_name || 'B2B Customer'} {sale.customer_gstin ? `• ${sale.customer_gstin}` : ''}
            </div>
          </div>
          <button
            type="button"
            onClick={() => !saving && onClose()}
            style={{
              border: 'none',
              background: 'transparent',
              fontSize: '20px',
              cursor: 'pointer',
              color: '#64748b',
              lineHeight: 1,
            }}
          >
            &times;
          </button>
        </div>

        <form onSubmit={handleSave} style={{ padding: '16px 18px', display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div>
            <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, color: '#334155', marginBottom: '4px' }}>
              IRN Number *
            </label>
            <input
              type="text"
              value={irn}
              onChange={(e) => setIrn(e.target.value)}
              placeholder="Paste 64-character NIC IRN number"
              autoFocus
              required
              style={{
                width: '100%',
                boxSizing: 'border-box',
                padding: '8px 10px',
                border: '1px solid #cbd5e1',
                borderRadius: '6px',
                fontSize: '13px',
                fontFamily: 'monospace',
              }}
            />
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px' }}>
            <div>
              <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, color: '#334155', marginBottom: '4px' }}>
                Ack No. (Optional)
              </label>
              <input
                type="text"
                value={ackNo}
                onChange={(e) => setAckNo(e.target.value)}
                placeholder="e.g. 112610012345678"
                style={{
                  width: '100%',
                  boxSizing: 'border-box',
                  padding: '8px 10px',
                  border: '1px solid #cbd5e1',
                  borderRadius: '6px',
                  fontSize: '13px',
                }}
              />
            </div>
            <div>
              <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, color: '#334155', marginBottom: '4px' }}>
                Ack Date (Optional)
              </label>
              <input
                type="date"
                value={ackDate}
                onChange={(e) => setAckDate(e.target.value)}
                style={{
                  width: '100%',
                  boxSizing: 'border-box',
                  padding: '8px 10px',
                  border: '1px solid #cbd5e1',
                  borderRadius: '6px',
                  fontSize: '13px',
                }}
              />
            </div>
          </div>

          <div>
            <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, color: '#334155', marginBottom: '4px' }}>
              E-Way Bill No. (Optional)
            </label>
            <input
              type="text"
              value={ewayBillNumber}
              onChange={(e) => setEwayBillNumber(e.target.value)}
              placeholder="e.g. 181000123456"
              style={{
                width: '100%',
                boxSizing: 'border-box',
                padding: '8px 10px',
                border: '1px solid #cbd5e1',
                borderRadius: '6px',
                fontSize: '13px',
              }}
            />
          </div>

          <div>
            <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, color: '#334155', marginBottom: '4px' }}>
              Signed QR Code String (Optional)
            </label>
            <textarea
              rows={2}
              value={signedQr}
              onChange={(e) => setSignedQr(e.target.value)}
              placeholder="Paste SignedQRCode string from NIC portal if available (renders QR on invoice)"
              style={{
                width: '100%',
                boxSizing: 'border-box',
                padding: '8px 10px',
                border: '1px solid #cbd5e1',
                borderRadius: '6px',
                fontSize: '12px',
                fontFamily: 'monospace',
                resize: 'vertical',
              }}
            />
          </div>

          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              marginTop: '6px',
              paddingTop: '12px',
              borderTop: '1px solid #e2e8f0',
            }}
          >
            <div>
              {hasExistingIrn && (
                <button
                  type="button"
                  onClick={handleClear}
                  disabled={saving}
                  style={{
                    padding: '7px 12px',
                    borderRadius: '6px',
                    border: '1px solid #fca5a5',
                    background: '#fef2f2',
                    color: '#dc2626',
                    fontSize: '13px',
                    fontWeight: 600,
                    cursor: 'pointer',
                  }}
                >
                  Clear IRN
                </button>
              )}
            </div>
            <div style={{ display: 'flex', gap: '8px' }}>
              <button
                type="button"
                onClick={onClose}
                disabled={saving}
                style={{
                  padding: '7px 14px',
                  borderRadius: '6px',
                  border: '1px solid #cbd5e1',
                  background: '#ffffff',
                  color: '#334155',
                  fontSize: '13px',
                  fontWeight: 600,
                  cursor: 'pointer',
                }}
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={saving}
                style={{
                  padding: '7px 16px',
                  borderRadius: '6px',
                  border: 'none',
                  background: '#0f172a',
                  color: '#ffffff',
                  fontSize: '13px',
                  fontWeight: 600,
                  cursor: 'pointer',
                }}
              >
                {saving ? 'Saving...' : 'Save IRN'}
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
};

export default ManualIRNModal;
