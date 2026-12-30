import React, { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  FiUploadCloud,
  FiCheckCircle,
  FiAlertCircle,
  FiDownload,
  FiPackage,
  FiFileText,
  FiRotateCcw,
  FiClock,
  FiPlus,
  FiSearch,
} from 'react-icons/fi';
import Button from '../../../components/forms/Button';
import { Modal } from '../../../components/Modal/Modal';
import { reportsService } from '../../../services/reports';
import { ROUTES } from '../../../constants/routes';
import useCompanyStore from '../../../stores/useCompanyStore';
import { useNotificationStore } from '../../../stores/notificationStore';
import api from '../../../services/api';
import styles from './UploadModal.module.css';

const triggerBlobDownload = (blobData, fallbackName, headers = {}) => {
  const cd = headers['content-disposition'] || '';
  const m = cd.match(/filename="?([^"]+)"?/);
  const filename = (m && m[1]) || fallbackName;
  const url = window.URL.createObjectURL(new Blob([blobData]));
  const a = document.createElement('a');
  a.href = url;
  a.setAttribute('download', filename);
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(url);
};

export const MtrBotUploader = ({ inputId = 'mtr-bot-file-upload' }) => {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const companyId = useCompanyStore((s) => s.companyId);
  const { addNotification } = useNotificationStore.getState();

  const [file, setFile] = useState(null);
  const [scanning, setScanning] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [downloadingKey, setDownloadingKey] = useState(null);
  const [preview, setPreview] = useState(null);
  const [result, setResult] = useState(null);
  const [syncInventory, setSyncInventory] = useState(true);
  const [skuOverrides, setSkuOverrides] = useState({});
  const [skuQueries, setSkuQueries] = useState({});
  const [createSkuTarget, setCreateSkuTarget] = useState(null);
  const [newProdForm, setNewProdForm] = useState({
    sku: '',
    name: '',
    brand: '',
    hsn: '',
    item_rate: '0',
    default_gst_rate: '18',
    unit: 'PIECE',
  });
  const [creatingProduct, setCreatingProduct] = useState(false);

  const catalog = useMemo(() => preview?.products_catalog || [], [preview]);

  const handleFileChange = (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    setFile(f);
    setPreview(null);
    setResult(null);
    setSkuOverrides({});
    setSkuQueries({});
  };

  const runPreview = async (overrideMap = skuOverrides) => {
    if (!file) return;
    setScanning(true);
    try {
      const res = await reportsService.botPreviewAmazonMtr(file, overrideMap);
      setPreview(res?.data || res);
    } catch (err) {
      addNotification({
        type: 'error',
        title: 'MTR Scan Failed',
        message: err?.response?.data?.detail || err.message || 'Could not parse MTR file.',
      });
    } finally {
      setScanning(false);
    }
  };

  const handleConfirmBot = async () => {
    if (!file) return;
    setConfirming(true);
    try {
      const res = await reportsService.botConfirmAmazonMtr(file, syncInventory, skuOverrides);
      const data = res?.data || res;
      setResult(data);
      queryClient.invalidateQueries({ queryKey: ['inventory'] });
      queryClient.invalidateQueries({ queryKey: ['warehouses'] });
      queryClient.invalidateQueries({ queryKey: ['amazon'] });
      queryClient.invalidateQueries({ queryKey: ['products'] });
      queryClient.invalidateQueries({ queryKey: ['reports'] });
      addNotification({
        type: 'success',
        title: 'MTR Bot Completed',
        message: `Synced ${data.total_rows_parsed || 0} rows and deducted ${data.inventory_sync?.units_deducted || 0} pending units.`,
      });
    } catch (err) {
      addNotification({
        type: 'error',
        title: 'MTR Bot Failed',
        message: err?.response?.data?.detail || err.message || 'Failed to execute MTR Bot.',
      });
    } finally {
      setConfirming(false);
    }
  };

  const handleCreateMissingSku = async (e) => {
    e.preventDefault();
    if (!newProdForm.sku.trim() || !newProdForm.name.trim()) return;
    setCreatingProduct(true);
    try {
      const createdRes = await api.post('/api/products/', {
        sku: newProdForm.sku.trim().toUpperCase(),
        name: newProdForm.name.trim(),
        brand: newProdForm.brand.trim() || 'Generic',
        hsn: newProdForm.hsn.trim() || undefined,
        item_rate: parseFloat(newProdForm.item_rate) || 0,
        default_gst_rate: parseFloat(newProdForm.default_gst_rate) || 18,
        unit: newProdForm.unit || 'PIECE',
      });
      const createdSku = (createdRes.data?.sku || newProdForm.sku).trim().toUpperCase();
      const nextOverrides = {
        ...skuOverrides,
        ...(createSkuTarget ? { [createSkuTarget]: createdSku } : {}),
      };
      setSkuOverrides(nextOverrides);
      setCreateSkuTarget(null);
      queryClient.invalidateQueries({ queryKey: ['products', companyId] });
      addNotification({
        type: 'success',
        title: 'SKU Created',
        message: `Added ${createdSku} to catalog and re-scanning MTR...`,
      });
      await runPreview(nextOverrides);
    } catch (err) {
      addNotification({
        type: 'error',
        title: 'Create Product Failed',
        message: err?.response?.data?.detail || err.message,
      });
    } finally {
      setCreatingProduct(false);
    }
  };

  const handleInstantReport = async (key, fn) => {
    setDownloadingKey(key);
    try {
      const resp = await fn();
      triggerBlobDownload(resp.data, `${key}.xlsx`, resp.headers || {});
    } catch (err) {
      addNotification({
        type: 'error',
        title: 'Download Failed',
        message: err?.response?.data?.detail || err.message || 'Could not export report.',
      });
    } finally {
      setDownloadingKey(null);
    }
  };

  const resetAll = () => {
    setFile(null);
    setPreview(null);
    setResult(null);
    setSkuOverrides({});
    setSkuQueries({});
    setSyncInventory(true);
  };

  const plan = preview?.inventory_plan || {};
  const dFrom = result?.date_from || preview?.date_from || undefined;
  const dTo = result?.date_to || preview?.date_to || undefined;

  return (
    <div className={styles.body}>
      {result ? (
        <div className={styles.successState}>
          <FiCheckCircle className={styles.successIcon} />
          <h4>MTR Bot Completed — Inventory &amp; Reports Updated!</h4>
          <p>
            Processed <strong>{result.total_rows_parsed || 0}</strong> MTR rows
            {dFrom && dTo ? ` (${dFrom} to ${dTo})` : ''}:{' '}
            <strong>{result.records_updated || 0}</strong> updated, <strong>{result.records_inserted || 0}</strong> inserted.
          </p>

          <div className={styles.previewStats} style={{ width: '100%', maxWidth: '760px', marginTop: '0.5rem' }}>
            <div className={styles.statBox}>
              <span className={styles.statLabel}>Shipments Synced</span>
              <span className={styles.statValue}>{result.shipments?.count || 0} ({result.shipments?.quantity || 0} qty)</span>
            </div>
            <div className={styles.statBox}>
              <span className={styles.statLabel}>Stock Deducted by Bot</span>
              <span className={`${styles.statValue} ${styles.success}`}>{result.inventory_sync?.units_deducted || 0} units</span>
            </div>
            <div className={styles.statBox}>
              <span className={styles.statLabel}>Already Deducted (Skipped)</span>
              <span className={styles.statValue}>{result.inventory_sync?.already_reconciled_skipped || 0}</span>
            </div>
            <div className={styles.statBox}>
              <span className={styles.statLabel}>Returns Queued (Inspection)</span>
              <span className={styles.statValue}>{result.refunds?.count || 0}</span>
            </div>
          </div>

          <div style={{ marginTop: '1rem', padding: '0.9rem 1rem', background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: '8px', width: '100%', maxWidth: '760px' }}>
            <div style={{ fontWeight: 600, fontSize: '0.88rem', marginBottom: '0.6rem', color: '#0f172a' }}>
              Instant Updated Reports {dFrom && dTo ? `(${dFrom} → ${dTo})` : ''}
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem', justifyContent: 'center' }}>
              <Button
                variant="primary"
                size="sm"
                isLoading={downloadingKey === 'mtr'}
                onClick={() =>
                  handleInstantReport('Amazon_MTR_86Col', () =>
                    reportsService.downloadAmazonMtrReport({ warehouseCode: 'ALL', dateFrom: dFrom, dateTo: dTo, format: 'excel' })
                  )
                }
              >
                <FiDownload style={{ marginRight: 5 }} /> Amazon MTR (86-Col)
              </Button>
              <Button
                variant="secondary"
                size="sm"
                isLoading={downloadingKey === 'amz_sales'}
                onClick={() =>
                  handleInstantReport('Accountant_Sales_AMAZON', () =>
                    reportsService.downloadSeriesReport({ reportType: 'sales', series: 'AMAZON', dateFrom: dFrom, dateTo: dTo, format: 'excel' })
                  )
                }
              >
                <FiFileText style={{ marginRight: 5 }} /> Accountant Sales (Amazon)
              </Button>
              <Button
                variant="secondary"
                size="sm"
                isLoading={downloadingKey === 'vshb_sales'}
                onClick={() =>
                  handleInstantReport('Accountant_Sales_VSHB', () =>
                    reportsService.downloadSeriesReport({ reportType: 'sales', series: 'VSHB', dateFrom: dFrom, dateTo: dTo, format: 'excel' })
                  )
                }
              >
                <FiFileText style={{ marginRight: 5 }} /> VSHB Sales
              </Button>
              <Button
                variant="secondary"
                size="sm"
                isLoading={downloadingKey === 'amz_returns'}
                onClick={() =>
                  handleInstantReport('Accountant_Amazon_Returns_GGSR', () =>
                    reportsService.downloadSeriesReport({ reportType: 'amazon_returns', series: 'AMAZON', dateFrom: dFrom, dateTo: dTo, format: 'excel' })
                  )
                }
              >
                <FiRotateCcw style={{ marginRight: 5 }} /> Amazon Returns (GGSR)
              </Button>
            </div>
          </div>

          <div className={styles.successActions} style={{ marginTop: '0.75rem' }}>
            <Button variant="secondary" onClick={() => navigate(ROUTES.INVENTORY_HISTORY)}>
              <FiClock style={{ marginRight: 5 }} /> Inventory History
            </Button>
            <Button variant="secondary" onClick={() => navigate(ROUTES.AMAZON_RETURNS)}>
              Review Amazon Returns
            </Button>
            <Button variant="secondary" onClick={() => navigate(ROUTES.DOWNLOAD_CENTRE)}>
              Open Download Centre
            </Button>
            <Button variant="primary" onClick={resetAll}>
              Upload Another MTR
            </Button>
          </div>
        </div>
      ) : !preview ? (
        <>
          <div className={styles.dropzoneContainer}>
            <input
              type="file"
              id={inputId}
              accept=".csv,.xlsx,.xls,.tsv,.txt,.zip,application/zip,text/csv,text/tab-separated-values,text/plain,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.ms-excel"
              onChange={handleFileChange}
              className={styles.hiddenInput}
            />
            <label htmlFor={inputId} className={styles.dropzone}>
              <FiUploadCloud className={styles.uploadIcon} />
              <span className={styles.uploadText}>
                {file ? file.name : 'Drop or select Amazon MTR or Order Report / Excel (.csv, .xlsx, .tsv, .txt)'}
              </span>
              <span className={styles.subtext}>
                Works for both JSPL &amp; BKR (even before SP-API is connected): upload Amazon GST MTR or Seller Central All Orders / Order Report Excel. Bot completes Shipped/Cancelled orders, deducts warehouse/FC stock without double-deduction, and populates Sales, MTR &amp; Return reports.
              </span>
            </label>
          </div>

          <div className={styles.actions}>
            <Button variant="primary" onClick={() => runPreview()} disabled={!file} isLoading={scanning}>
              {scanning ? 'Scanning File & Checking Inventory...' : 'Scan & Preview Bot Plan'}
            </Button>
          </div>
        </>
      ) : (
        <>
          <div className={styles.metaBanner}>
            <span><strong>File:</strong> {preview.filename}</span>
            <span><strong>Detected Mode:</strong> {preview.file_mode === 'orders_report' ? 'Amazon Orders Excel / Report' : 'Amazon GST MTR'}</span>
            <span><strong>Total Rows:</strong> {preview.total_rows_parsed}</span>
            {dFrom && dTo && (
              <span><strong>Period:</strong> {dFrom} to {dTo}</span>
            )}
          </div>

          <div className={styles.previewStats}>
            <div className={styles.statBox}>
              <span className={styles.statLabel}>Shipments</span>
              <span className={styles.statValue}>
                {preview.shipments?.count || 0} (₹{Number(preview.shipments?.net_amount || 0).toLocaleString('en-IN')})
              </span>
            </div>
            <div className={styles.statBox}>
              <span className={styles.statLabel}>Pending Stock Deductions</span>
              <span className={`${styles.statValue} ${styles.success}`}>
                {plan.pending_deduction_units || 0} units ({plan.pending_deductions_count || 0} orders)
              </span>
            </div>
            <div className={styles.statBox}>
              <span className={styles.statLabel}>Already Reconciled (Skipped)</span>
              <span className={styles.statValue}>
                {plan.already_reconciled_units || 0} units ({plan.already_reconciled_count || 0} orders)
              </span>
            </div>
            <div className={styles.statBox}>
              <span className={styles.statLabel}>Refunds → Inspection Queue</span>
              <span className={styles.statValue}>{preview.refunds?.count || 0}</span>
            </div>
          </div>

          <div style={{ padding: '0.85rem 1rem', background: '#f0fdf4', border: '1px solid #bbf7d0', borderRadius: '8px', marginBottom: '0.85rem' }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', cursor: 'pointer', fontWeight: 600, color: '#166534', fontSize: '0.9rem' }}>
              <input
                type="checkbox"
                checked={syncInventory}
                onChange={(e) => setSyncInventory(e.target.checked)}
                style={{ width: 17, height: 17 }}
              />
              <span>
                <FiPackage style={{ verticalAlign: 'middle', marginRight: 5 }} />
                Auto-manage Warehouse &amp; FC Inventory (deduct {plan.pending_deduction_units || 0} un-reconciled units; skip {plan.already_reconciled_units || 0} already deducted; keep refunds pending inspection)
              </span>
            </label>
          </div>

          {Array.isArray(plan.by_warehouse) && plan.by_warehouse.length > 0 && (
            <div style={{ marginBottom: '1rem', overflowX: 'auto' }}>
              <div style={{ fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.4rem', color: '#334155' }}>
                Warehouse / FC Breakdown
              </div>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.82rem' }}>
                <thead>
                  <tr style={{ background: '#f8fafc', borderBottom: '1px solid #e2e8f0', textAlign: 'left' }}>
                    <th style={{ padding: '6px 10px' }}>Warehouse / FC</th>
                    <th style={{ padding: '6px 10px' }}>Shipments</th>
                    <th style={{ padding: '6px 10px' }}>Total Qty</th>
                    <th style={{ padding: '6px 10px' }}>Pending Deduct</th>
                    <th style={{ padding: '6px 10px' }}>Already Deducted</th>
                    <th style={{ padding: '6px 10px', textAlign: 'right' }}>Net Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {plan.by_warehouse.map((w) => (
                    <tr key={w.warehouse_id} style={{ borderBottom: '1px solid #f1f5f9' }}>
                      <td style={{ padding: '6px 10px', fontWeight: 600 }}>{w.warehouse_code} ({w.warehouse_name})</td>
                      <td style={{ padding: '6px 10px' }}>{w.shipments_count}</td>
                      <td style={{ padding: '6px 10px' }}>{w.shipments_qty}</td>
                      <td style={{ padding: '6px 10px', color: '#15803d', fontWeight: 600 }}>{w.pending_deduct_qty}</td>
                      <td style={{ padding: '6px 10px', color: '#64748b' }}>{w.already_deducted_qty}</td>
                      <td style={{ padding: '6px 10px', textAlign: 'right' }}>₹{Number(w.net_amount || 0).toLocaleString('en-IN')}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {Array.isArray(preview.unmapped_skus) && preview.unmapped_skus.length > 0 && (
            <div style={{ marginBottom: '1rem', padding: '0.9rem', background: '#fffbeb', border: '1px solid #fde68a', borderRadius: '8px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontWeight: 600, color: '#92400e', fontSize: '0.88rem', marginBottom: '0.5rem' }}>
                <FiAlertCircle />
                <span>{preview.unmapped_skus.length} Variant / Missing SKU(s) Need Mapping (Strict Variant Isolation)</span>
              </div>
              <p style={{ margin: '0 0 0.65rem 0', fontSize: '0.8rem', color: '#78350f' }}>
                Map these SKUs to an exact catalog SKU or click <strong>+ Create</strong> to add the variant before confirming so inventory &amp; reports stay 100% accurate (or leave unmapped to sync invoice report rows only).
              </p>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
                {preview.unmapped_skus.map((u) => {
                  const q = (skuQueries[u.raw_sku] || '').trim().toLowerCase();
                  const filtered = q
                    ? catalog.filter((p) => `${p.sku} ${p.name}`.toLowerCase().includes(q)).slice(0, 20)
                    : [];
                  const mappedVal = skuOverrides[u.raw_sku] || '';
                  return (
                    <div key={u.raw_sku} style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem', alignItems: 'center', background: '#fff', padding: '0.5rem 0.7rem', borderRadius: '6px', border: '1px solid #f3e8c8' }}>
                      <div style={{ minWidth: '180px', flex: '1 1 200px' }}>
                        <strong style={{ fontSize: '0.84rem' }}>{u.raw_sku}</strong>
                        <div style={{ fontSize: '0.75rem', color: '#64748b' }}>
                          {u.rows_count} row(s), {u.total_qty} qty · Sample Order: {u.sample_order_id}
                        </div>
                      </div>
                      <div style={{ position: 'relative', flex: '1 1 220px' }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                          <FiSearch style={{ color: '#64748b' }} />
                          <input
                            type="text"
                            placeholder={mappedVal ? `Mapped → ${mappedVal}` : 'Type SKU or product name...'}
                            value={skuQueries[u.raw_sku] ?? mappedVal}
                            onChange={(e) => setSkuQueries((prev) => ({ ...prev, [u.raw_sku]: e.target.value }))}
                            className={styles.input}
                            style={{ padding: '4px 8px', fontSize: '0.8rem' }}
                          />
                        </div>
                        {q && filtered.length > 0 && (
                          <div style={{ position: 'absolute', zIndex: 20, top: '100%', left: 0, right: 0, maxHeight: 160, overflowY: 'auto', background: '#fff', border: '1px solid #cbd5e1', borderRadius: '6px', boxShadow: '0 4px 12px rgba(0,0,0,0.08)' }}>
                            {filtered.map((p) => (
                              <div
                                key={p.sku}
                                onClick={() => {
                                  const next = { ...skuOverrides, [u.raw_sku]: p.sku };
                                  setSkuOverrides(next);
                                  setSkuQueries((prev) => ({ ...prev, [u.raw_sku]: '' }));
                                  runPreview(next);
                                }}
                                style={{ padding: '6px 8px', fontSize: '0.8rem', cursor: 'pointer', borderBottom: '1px solid #f1f5f9' }}
                              >
                                <strong>{p.sku}</strong> — {p.name}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => {
                          setCreateSkuTarget(u.raw_sku);
                          setNewProdForm({
                            sku: u.raw_sku,
                            name: u.description || u.raw_sku,
                            brand: 'Generic',
                            hsn: '',
                            item_rate: '0',
                            default_gst_rate: '18',
                            unit: 'PIECE',
                          });
                        }}
                      >
                        <FiPlus style={{ marginRight: 3 }} /> Create
                      </Button>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          <div className={styles.actions}>
            <Button variant="secondary" onClick={resetAll} disabled={confirming}>
              Choose Different File
            </Button>
            <Button variant="primary" onClick={handleConfirmBot} isLoading={confirming}>
              {confirming ? 'Operating Bot (Updating Inventory & Reports)...' : 'Confirm & Run MTR Bot'}
            </Button>
          </div>
        </>
      )}

      {createSkuTarget && (
        <Modal
          isOpen={true}
          onClose={() => setCreateSkuTarget(null)}
          title={`Create Variant SKU (${createSkuTarget})`}
        >
          <form onSubmit={handleCreateMissingSku} style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
            <div>
              <label style={{ fontSize: '0.82rem', fontWeight: 600 }}>Exact SKU *</label>
              <input
                type="text"
                required
                className={styles.input}
                value={newProdForm.sku}
                onChange={(e) => setNewProdForm({ ...newProdForm, sku: e.target.value })}
              />
            </div>
            <div>
              <label style={{ fontSize: '0.82rem', fontWeight: 600 }}>Product Name *</label>
              <input
                type="text"
                required
                className={styles.input}
                value={newProdForm.name}
                onChange={(e) => setNewProdForm({ ...newProdForm, name: e.target.value })}
              />
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
              <div>
                <label style={{ fontSize: '0.82rem', fontWeight: 600 }}>Brand</label>
                <input
                  type="text"
                  className={styles.input}
                  value={newProdForm.brand}
                  onChange={(e) => setNewProdForm({ ...newProdForm, brand: e.target.value })}
                />
              </div>
              <div>
                <label style={{ fontSize: '0.82rem', fontWeight: 600 }}>HSN</label>
                <input
                  type="text"
                  className={styles.input}
                  value={newProdForm.hsn}
                  onChange={(e) => setNewProdForm({ ...newProdForm, hsn: e.target.value })}
                />
              </div>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.75rem' }}>
              <div>
                <label style={{ fontSize: '0.82rem', fontWeight: 600 }}>Rate (Rs.)</label>
                <input
                  type="number"
                  step="0.01"
                  className={styles.input}
                  value={newProdForm.item_rate}
                  onChange={(e) => setNewProdForm({ ...newProdForm, item_rate: e.target.value })}
                />
              </div>
              <div>
                <label style={{ fontSize: '0.82rem', fontWeight: 600 }}>GST %</label>
                <input
                  type="number"
                  step="0.01"
                  className={styles.input}
                  value={newProdForm.default_gst_rate}
                  onChange={(e) => setNewProdForm({ ...newProdForm, default_gst_rate: e.target.value })}
                />
              </div>
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.5rem', marginTop: '0.5rem' }}>
              <Button type="button" variant="secondary" onClick={() => setCreateSkuTarget(null)}>Cancel</Button>
              <Button type="submit" variant="primary" isLoading={creatingProduct}>Save &amp; Link SKU</Button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
};
