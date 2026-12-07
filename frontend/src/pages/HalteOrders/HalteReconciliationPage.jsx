import React, { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { FiRefreshCw, FiDownload, FiUploadCloud, FiAlertTriangle, FiCheckCircle } from 'react-icons/fi';
import api from '../../services/api';
import { useNotificationStore } from '../../stores/notificationStore';
import { formatDate } from '../../utils/dateUtils';

const todayIso = () => new Date().toISOString().slice(0, 10);
const daysAgoIso = (days) => {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
};

const ISSUE_LABELS = {
  MISSING_AMAZON: { text: 'Missing Amazon Order', bg: '#fef2f2', color: '#dc2626' },
  MISSING_WEBSITE: { text: 'Missing Website / Non-Amazon', bg: '#fffbeb', color: '#d97706' },
  STATUS_MISMATCH: { text: 'Status Mismatch', bg: '#eff6ff', color: '#2563eb' },
};

const HalteReconciliationPage = () => {
  const [activeTab, setActiveTab] = useState('sales');
  const [dateFrom, setDateFrom] = useState(daysAgoIso(30));
  const [dateTo, setDateTo] = useState(todayIso());
  const [channel, setChannel] = useState('ALL');
  const [issueFilter, setIssueFilter] = useState('ALL');
  const [search, setSearch] = useState('');

  const queryClient = useQueryClient();
  const addNotification = useNotificationStore((s) => s.addNotification);

  const { data, isLoading, isFetching, refetch, error } = useQuery({
    queryKey: ['halteReconciliationAudit', dateFrom, dateTo, channel],
    queryFn: async () => {
      const res = await api.get('/api/halte-reconciliation/audit', {
        params: { date_from: dateFrom, date_to: dateTo, channel },
      });
      return res.data;
    },
  });

  const importMutation = useMutation({
    mutationFn: async (orderIds = null) => {
      const res = await api.post('/api/halte-reconciliation/import-amazon', {
        order_ids: orderIds,
        date_from: dateFrom,
        date_to: dateTo,
      });
      return res.data;
    },
    onSuccess: (res) => {
      addNotification(
        `Synced ${res.imported_orders} missing Amazon orders (${res.imported_items} items) and updated ${res.updated_statuses} statuses.`,
        'success'
      );
      queryClient.invalidateQueries({ queryKey: ['halteReconciliationAudit'] });
    },
    onError: (err) => {
      addNotification(err.response?.data?.detail || 'Failed to import missing Amazon orders', 'error');
    },
  });

  const {
    data: stockData,
    isLoading: stockLoading,
    isFetching: stockFetching,
    refetch: refetchStock,
  } = useQuery({
    queryKey: ['halteStockAudit'],
    queryFn: async () => {
      const res = await api.get('/api/halte-reconciliation/stock-audit', { params: { cached: false } });
      return res.data;
    },
    enabled: activeTab === 'stock',
  });

  const alignStockMutation = useMutation({
    mutationFn: async () => {
      const res = await api.post('/api/halte-reconciliation/stock-align');
      return res.data;
    },
    onSuccess: (res) => {
      addNotification(
        `Aligned ${res.updated_count + res.inserted_count} JSPL warehouse stock records with HalteDB (Ref: ${res.reference_id}).`,
        'success'
      );
      queryClient.invalidateQueries({ queryKey: ['halteStockAudit'] });
      queryClient.invalidateQueries({ queryKey: ['inventory'] });
    },
    onError: (err) => {
      addNotification(err.response?.data?.detail || 'Failed to align stock with HalteDB', 'error');
    },
  });

  const handleExportCsv = async () => {
    try {
      const res = await api.get('/api/halte-reconciliation/export-csv', {
        params: { date_from: dateFrom, date_to: dateTo, channel },
        responseType: 'blob',
      });
      const url = window.URL.createObjectURL(new Blob([res.data]));
      const link = document.createElement('a');
      link.href = url;
      link.setAttribute('download', `HalteDB_Missing_Sales_${dateFrom}_to_${dateTo}.csv`);
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } catch (err) {
      addNotification(err.response?.data?.detail || 'Failed to export CSV', 'error');
    }
  };

  const summary = data?.summary || {};
  const syncMeta = data?.sync_meta || {};
  const rawDiscrepancies = data?.discrepancies || [];

  const filteredRows = rawDiscrepancies.filter((row) => {
    if (issueFilter !== 'ALL' && row.issue !== issueFilter) return false;
    if (search.trim()) {
      const q = search.trim().toLowerCase();
      return (
        (row.order_id || '').toLowerCase().includes(q) ||
        (row.sku_summary || '').toLowerCase().includes(q) ||
        (row.sales_channel || '').toLowerCase().includes(q) ||
        (row.ship_city || '').toLowerCase().includes(q)
      );
    }
    return true;
  });

  const missingAmazonCount = summary.missing_amazon || 0;
  const mismatchCount = summary.status_mismatch || 0;

  return (
    <div style={{ padding: '24px', maxWidth: '1400px', margin: '0 auto' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: '16px', marginBottom: '20px' }}>
        <div>
          <h1 style={{ fontSize: '22px', fontWeight: 700, margin: 0, color: '#0f172a' }}>
            HalteDB Daily Missing Sales Audit
          </h1>
          <p style={{ margin: '6px 0 0', color: '#475569', fontSize: '13px' }}>
            Compares Amazon.in, halte.in website, and Non-Amazon orders recorded in HalteDB against our ERP to catch unrecorded sales.
            {syncMeta.last_orders_sync && ` Last HalteDB Amazon sync: ${formatDate(syncMeta.last_orders_sync)}`}
          </p>
        </div>

        <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
          <button
            onClick={() => refetch()}
            disabled={isFetching}
            style={{
              display: 'inline-flex', alignItems: 'center', gap: '6px',
              padding: '9px 14px', borderRadius: '8px', border: '1px solid #cbd5e1',
              background: '#ffffff', color: '#1e293b', fontWeight: 600, cursor: 'pointer',
            }}
          >
            <FiRefreshCw /> {isFetching ? 'Checking...' : 'Run Check Now'}
          </button>

          <button
            onClick={handleExportCsv}
            style={{
              display: 'inline-flex', alignItems: 'center', gap: '6px',
              padding: '9px 14px', borderRadius: '8px', border: '1px solid #cbd5e1',
              background: '#ffffff', color: '#1e293b', fontWeight: 600, cursor: 'pointer',
            }}
          >
            <FiDownload /> Export Missing CSV
          </button>

          <button
            onClick={() => importMutation.mutate(null)}
            disabled={importMutation.isPending || (missingAmazonCount + mismatchCount) === 0}
            style={{
              display: 'inline-flex', alignItems: 'center', gap: '6px',
              padding: '9px 16px', borderRadius: '8px', border: 'none',
              background: (missingAmazonCount + mismatchCount) > 0 ? '#2563eb' : '#94a3b8',
              color: '#ffffff', fontWeight: 600,
              cursor: (missingAmazonCount + mismatchCount) > 0 ? 'pointer' : 'not-allowed',
            }}
          >
            <FiUploadCloud />
            {importMutation.isPending ? 'Importing...' : `Sync Missing Amazon (${missingAmazonCount + mismatchCount})`}
          </button>
        </div>
      </div>

      <div style={{ display: 'flex', gap: '8px', marginBottom: '16px', borderBottom: '1px solid #e2e8f0', paddingBottom: '10px' }}>
        <button
          onClick={() => setActiveTab('sales')}
          style={{
            padding: '8px 16px', borderRadius: '8px', border: 'none', cursor: 'pointer', fontWeight: 600,
            background: activeTab === 'sales' ? '#0f172a' : '#f1f5f9',
            color: activeTab === 'sales' ? '#ffffff' : '#334155',
          }}
        >
          Missing Sales Audit
        </button>
        <button
          onClick={() => setActiveTab('stock')}
          style={{
            padding: '8px 16px', borderRadius: '8px', border: 'none', cursor: 'pointer', fontWeight: 600,
            background: activeTab === 'stock' ? '#0f172a' : '#f1f5f9',
            color: activeTab === 'stock' ? '#ffffff' : '#334155',
          }}
        >
          Warehouse Stock Cross-Check (Evening 8 PM)
        </button>
      </div>

      {activeTab === 'stock' ? (
        <div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px', flexWrap: 'wrap', gap: '10px' }}>
            <div style={{ fontSize: '13px', color: '#475569' }}>
              Cross-checks all JSPL warehouses against HalteDB daily at 8:00 PM IST.
              {stockData?.checked_at && ` Last checked: ${formatDate(stockData.checked_at)}`}
            </div>
            <div style={{ display: 'flex', gap: '10px' }}>
              <button
                onClick={() => refetchStock()}
                disabled={stockFetching}
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: '6px',
                  padding: '8px 14px', borderRadius: '8px', border: '1px solid #cbd5e1',
                  background: '#ffffff', color: '#1e293b', fontWeight: 600, cursor: 'pointer',
                }}
              >
                <FiRefreshCw /> {stockFetching ? 'Checking...' : 'Cross-Check Stock Now'}
              </button>
              <button
                onClick={() => alignStockMutation.mutate()}
                disabled={alignStockMutation.isPending || !(stockData?.mismatch_count > 0)}
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: '6px',
                  padding: '8px 16px', borderRadius: '8px', border: 'none',
                  background: stockData?.mismatch_count > 0 ? '#2563eb' : '#94a3b8',
                  color: '#ffffff', fontWeight: 600,
                  cursor: stockData?.mismatch_count > 0 ? 'pointer' : 'not-allowed',
                }}
              >
                <FiUploadCloud />
                {alignStockMutation.isPending ? 'Aligning...' : `Align Stock with HalteDB (${stockData?.mismatch_count ?? 0})`}
              </button>
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: '12px', marginBottom: '20px' }}>
            <div style={{ background: '#fff', border: '1px solid #e2e8f0', borderRadius: '10px', padding: '14px' }}>
              <div style={{ fontSize: '12px', color: '#64748b' }}>Warehouses Checked</div>
              <div style={{ fontSize: '24px', fontWeight: 700, color: '#0f172a', marginTop: '4px' }}>{stockData?.warehouses_checked ?? '-'}</div>
            </div>
            <div style={{ background: '#fff', border: '1px solid #e2e8f0', borderRadius: '10px', padding: '14px' }}>
              <div style={{ fontSize: '12px', color: '#64748b' }}>Total ERP Stock</div>
              <div style={{ fontSize: '24px', fontWeight: 700, color: '#0f172a', marginTop: '4px' }}>{stockData?.total_erp_qty ?? '-'}</div>
            </div>
            <div style={{ background: '#fff', border: '1px solid #e2e8f0', borderRadius: '10px', padding: '14px' }}>
              <div style={{ fontSize: '12px', color: '#64748b' }}>Total HalteDB Stock</div>
              <div style={{ fontSize: '24px', fontWeight: 700, color: '#0f172a', marginTop: '4px' }}>{stockData?.total_halte_qty ?? '-'}</div>
            </div>
            <div style={{ background: (stockData?.mismatch_count || 0) > 0 ? '#fef2f2' : '#ecfdf5', border: `1px solid ${(stockData?.mismatch_count || 0) > 0 ? '#fecaca' : '#a7f3d0'}`, borderRadius: '10px', padding: '14px' }}>
              <div style={{ fontSize: '12px', color: (stockData?.mismatch_count || 0) > 0 ? '#b91c1c' : '#047857' }}>Mismatched SKU/WH Cells</div>
              <div style={{ fontSize: '24px', fontWeight: 700, color: (stockData?.mismatch_count || 0) > 0 ? '#dc2626' : '#059669', marginTop: '4px' }}>{stockData?.mismatch_count ?? '-'}</div>
            </div>
            <div style={{ background: '#fffbeb', border: '1px solid #fde68a', borderRadius: '10px', padding: '14px' }}>
              <div style={{ fontSize: '12px', color: '#b45309' }}>Unmatched HalteDB SKUs</div>
              <div style={{ fontSize: '24px', fontWeight: 700, color: '#d97706', marginTop: '4px' }}>{stockData?.unmatched_positive_skus_count ?? '-'}</div>
            </div>
          </div>

          <div style={{ background: '#fff', border: '1px solid #e2e8f0', borderRadius: '10px', overflowX: 'auto', marginBottom: '20px' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '13px' }}>
              <thead>
                <tr style={{ background: '#f8fafc', borderBottom: '1px solid #e2e8f0', textAlign: 'left', color: '#475569' }}>
                  <th style={{ padding: '12px' }}>Warehouse</th>
                  <th style={{ padding: '12px', textAlign: 'right' }}>Matched SKUs</th>
                  <th style={{ padding: '12px', textAlign: 'right' }}>ERP Qty</th>
                  <th style={{ padding: '12px', textAlign: 'right' }}>HalteDB Qty</th>
                  <th style={{ padding: '12px', textAlign: 'right' }}>Difference</th>
                  <th style={{ padding: '12px', textAlign: 'right' }}>Mismatched SKUs</th>
                </tr>
              </thead>
              <tbody>
                {stockLoading ? (
                  <tr><td colSpan={6} style={{ padding: '24px', textAlign: 'center', color: '#64748b' }}>Comparing warehouse stock with HalteDB...</td></tr>
                ) : (stockData?.warehouse_summary || []).map((w) => {
                  const diff = (w.halte_qty || 0) - (w.erp_qty || 0);
                  return (
                    <tr key={w.warehouse_id} style={{ borderBottom: '1px solid #f1f5f9' }}>
                      <td style={{ padding: '10px 12px', fontWeight: 600 }}>{w.warehouse_code} — {w.warehouse_name}</td>
                      <td style={{ padding: '10px 12px', textAlign: 'right' }}>{w.matched_skus}</td>
                      <td style={{ padding: '10px 12px', textAlign: 'right' }}>{w.erp_qty}</td>
                      <td style={{ padding: '10px 12px', textAlign: 'right' }}>{w.halte_qty}</td>
                      <td style={{ padding: '10px 12px', textAlign: 'right', color: diff === 0 ? '#059669' : '#dc2626', fontWeight: 600 }}>{diff > 0 ? `+${diff}` : diff}</td>
                      <td style={{ padding: '10px 12px', textAlign: 'right', fontWeight: 600, color: w.mismatched_skus > 0 ? '#dc2626' : '#059669' }}>{w.mismatched_skus}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        <>
      {/* KPI Summary Cards */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: '12px', marginBottom: '20px' }}>
        <div style={{ background: '#fff', border: '1px solid #e2e8f0', borderRadius: '10px', padding: '14px' }}>
          <div style={{ fontSize: '12px', color: '#64748b' }}>HalteDB Orders (Range)</div>
          <div style={{ fontSize: '24px', fontWeight: 700, color: '#0f172a', marginTop: '4px' }}>{summary.halte_total ?? '-'}</div>
        </div>
        <div style={{ background: '#fef2f2', border: '1px solid #fecaca', borderRadius: '10px', padding: '14px' }}>
          <div style={{ fontSize: '12px', color: '#b91c1c' }}>Missing Amazon Orders</div>
          <div style={{ fontSize: '24px', fontWeight: 700, color: '#dc2626', marginTop: '4px' }}>{summary.missing_amazon ?? '-'}</div>
        </div>
        <div style={{ background: '#fffbeb', border: '1px solid #fde68a', borderRadius: '10px', padding: '14px' }}>
          <div style={{ fontSize: '12px', color: '#b45309' }}>Missing Website / Non-Amazon</div>
          <div style={{ fontSize: '24px', fontWeight: 700, color: '#d97706', marginTop: '4px' }}>{summary.missing_website ?? '-'}</div>
        </div>
        <div style={{ background: '#eff6ff', border: '1px solid #bfdbfe', borderRadius: '10px', padding: '14px' }}>
          <div style={{ fontSize: '12px', color: '#1d4ed8' }}>Status Mismatches</div>
          <div style={{ fontSize: '24px', fontWeight: 700, color: '#2563eb', marginTop: '4px' }}>{summary.status_mismatch ?? '-'}</div>
        </div>
        <div style={{ background: '#ecfdf5', border: '1px solid #a7f3d0', borderRadius: '10px', padding: '14px' }}>
          <div style={{ fontSize: '12px', color: '#047857' }}>Matched in ERP</div>
          <div style={{ fontSize: '24px', fontWeight: 700, color: '#059669', marginTop: '4px' }}>{summary.matched ?? '-'}</div>
        </div>
      </div>

      {/* Filters */}
      <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap', marginBottom: '16px', alignItems: 'center' }}>
        <input
          type="date"
          value={dateFrom}
          onChange={(e) => setDateFrom(e.target.value)}
          style={{ padding: '8px 10px', borderRadius: '6px', border: '1px solid #cbd5e1' }}
        />
        <span style={{ color: '#64748b', fontSize: '13px' }}>to</span>
        <input
          type="date"
          value={dateTo}
          onChange={(e) => setDateTo(e.target.value)}
          style={{ padding: '8px 10px', borderRadius: '6px', border: '1px solid #cbd5e1' }}
        />
        <select
          value={channel}
          onChange={(e) => setChannel(e.target.value)}
          style={{ padding: '8px 10px', borderRadius: '6px', border: '1px solid #cbd5e1' }}
        >
          <option value="ALL">All Channels (Amazon + Website)</option>
          <option value="AMAZON">Amazon.in Only</option>
          <option value="WEBSITE">Website / Non-Amazon Only</option>
        </select>
        <select
          value={issueFilter}
          onChange={(e) => setIssueFilter(e.target.value)}
          style={{ padding: '8px 10px', borderRadius: '6px', border: '1px solid #cbd5e1' }}
        >
          <option value="ALL">All Discrepancies ({rawDiscrepancies.length})</option>
          <option value="MISSING_AMAZON">Missing Amazon ({summary.missing_amazon || 0})</option>
          <option value="MISSING_WEBSITE">Missing Website ({summary.missing_website || 0})</option>
          <option value="STATUS_MISMATCH">Status Mismatch ({summary.status_mismatch || 0})</option>
        </select>
        <input
          type="text"
          placeholder="Search Order ID, SKU, channel, or city..."
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          style={{ flex: 1, minWidth: '220px', padding: '8px 12px', borderRadius: '6px', border: '1px solid #cbd5e1' }}
        />
      </div>

      {error && (
        <div style={{ padding: '12px 16px', background: '#fef2f2', border: '1px solid #fecaca', borderRadius: '8px', color: '#b91c1c', marginBottom: '16px' }}>
          <FiAlertTriangle style={{ verticalAlign: 'middle', marginRight: '8px' }} />
          {error.response?.data?.detail || error.message}
        </div>
      )}

      {/* Table */}
      <div style={{ background: '#fff', border: '1px solid #e2e8f0', borderRadius: '10px', overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '13px' }}>
          <thead>
            <tr style={{ background: '#f8fafc', borderBottom: '1px solid #e2e8f0', textAlign: 'left', color: '#475569' }}>
              <th style={{ padding: '12px' }}>Order ID</th>
              <th style={{ padding: '12px' }}>Channel</th>
              <th style={{ padding: '12px' }}>Date</th>
              <th style={{ padding: '12px' }}>SKUs</th>
              <th style={{ padding: '12px', textAlign: 'right' }}>Qty</th>
              <th style={{ padding: '12px', textAlign: 'right' }}>Amount</th>
              <th style={{ padding: '12px' }}>HalteDB Status</th>
              <th style={{ padding: '12px' }}>ERP Status</th>
              <th style={{ padding: '12px' }}>Issue</th>
              <th style={{ padding: '12px' }}>Action</th>
            </tr>
          </thead>
          <tbody>
            {isLoading ? (
              <tr><td colSpan={10} style={{ padding: '28px', textAlign: 'center', color: '#64748b' }}>Checking HalteDB records...</td></tr>
            ) : filteredRows.length === 0 ? (
              <tr>
                <td colSpan={10} style={{ padding: '28px', textAlign: 'center', color: '#059669', fontWeight: 600 }}>
                  <FiCheckCircle style={{ verticalAlign: 'middle', marginRight: '6px' }} />
                  All HalteDB orders for this range are matched in the ERP.
                </td>
              </tr>
            ) : (
              filteredRows.map((row) => {
                const badge = ISSUE_LABELS[row.issue] || { text: row.issue, bg: '#f1f5f9', color: '#334155' };
                return (
                  <tr key={`${row.sales_channel}-${row.order_id}`} style={{ borderBottom: '1px solid #f1f5f9' }}>
                    <td style={{ padding: '10px 12px', fontWeight: 600, color: '#0f172a' }}>{row.order_id}</td>
                    <td style={{ padding: '10px 12px' }}>
                      <div>{row.sales_channel}</div>
                      {row.fulfillment_channel && <div style={{ fontSize: '11px', color: '#64748b' }}>{row.fulfillment_channel}</div>}
                    </td>
                    <td style={{ padding: '10px 12px' }}>{row.purchase_date ? formatDate(row.purchase_date) : '-'}</td>
                    <td style={{ padding: '10px 12px', maxWidth: '240px' }}>{row.sku_summary}</td>
                    <td style={{ padding: '10px 12px', textAlign: 'right' }}>{row.total_qty}</td>
                    <td style={{ padding: '10px 12px', textAlign: 'right' }}>Rs. {Number(row.total_amount || 0).toLocaleString('en-IN', { minimumFractionDigits: 2 })}</td>
                    <td style={{ padding: '10px 12px' }}>{row.halte_status || '-'}</td>
                    <td style={{ padding: '10px 12px' }}>{row.erp_status || '-'}</td>
                    <td style={{ padding: '10px 12px' }}>
                      <span style={{ padding: '3px 8px', borderRadius: '999px', fontSize: '11px', fontWeight: 600, background: badge.bg, color: badge.color }}>
                        {badge.text}
                      </span>
                    </td>
                    <td style={{ padding: '10px 12px' }}>
                      {row.is_amazon ? (
                        <button
                          onClick={() => importMutation.mutate([row.order_id])}
                          disabled={importMutation.isPending}
                          style={{
                            padding: '5px 10px', borderRadius: '6px', border: '1px solid #2563eb',
                            background: '#eff6ff', color: '#1d4ed8', fontSize: '12px', fontWeight: 600, cursor: 'pointer',
                          }}
                        >
                          Import
                        </button>
                      ) : (
                        <span style={{ fontSize: '11px', color: '#64748b' }}>Bill in POS</span>
                      )}
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
        </>
      )}
    </div>
  );
};

export default HalteReconciliationPage;
