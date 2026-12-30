import React, { useState, useEffect, useCallback, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import halteOrdersService from '../../services/halteOrdersService';
import { useNotificationStore } from '../../stores/notificationStore';
import {
  FiRefreshCw, FiGlobe, FiSearch, FiCheckCircle, FiAlertCircle,
  FiX, FiEye, FiCheck, FiRotateCcw, FiFileText, FiPlus, FiTrash2, FiGift
} from 'react-icons/fi';
import styles from './HalteOrdersSync.module.css';

const toISODateLocal = (d) => {
  const yr = d.getFullYear();
  const mo = String(d.getMonth() + 1).padStart(2, '0');
  const dy = String(d.getDate()).padStart(2, '0');
  return `${yr}-${mo}-${dy}`;
};

const getPresetDates = (preset) => {
  const today = new Date();
  const to = toISODateLocal(today);
  if (preset === '1d') return { from: to, to };
  if (preset === '3d') {
    const start = new Date(today);
    start.setDate(start.getDate() - 2);
    return { from: toISODateLocal(start), to };
  }
  if (preset === '7d') {
    const start = new Date(today);
    start.setDate(start.getDate() - 6);
    return { from: toISODateLocal(start), to };
  }
  if (preset === '30d') {
    const start = new Date(today);
    start.setDate(start.getDate() - 29);
    return { from: toISODateLocal(start), to };
  }
  return { from: '', to: '' };
};

const formatDayHeading = (dayKey) => {
  if (!dayKey || dayKey === 'Unknown') return 'Date Unknown';
  const todayKey = toISODateLocal(new Date());
  const yest = new Date();
  yest.setDate(yest.getDate() - 1);
  const yestKey = toISODateLocal(yest);

  const [y, m, d] = dayKey.split('-').map(Number);
  const dt = new Date(y, m - 1, d);
  const pretty = dt.toLocaleDateString('en-IN', {
    weekday: 'short',
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  });
  if (dayKey === todayKey) return `Today · ${pretty}`;
  if (dayKey === yestKey) return `Yesterday · ${pretty}`;
  return pretty;
};

const HalteOrdersSync = () => {
  const navigate = useNavigate();
  const { addNotification } = useNotificationStore();

  const [orders, setOrders] = useState([]);
  const [stats, setStats] = useState(null);
  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);

  // Single-screen Amazon-style tabs & day-wise interval presets
  // viewTab: 'UNPROCESSED' | 'ALL' | 'DEDUCTED' | 'SKIPPED'
  const [viewTab, setViewTab] = useState('UNPROCESSED');
  const [datePreset, setDatePreset] = useState('all'); // Unprocessed defaults to 'all' so none are missed
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [lookbackDays, setLookbackDays] = useState(30);
  const [search, setSearch] = useState('');
  const [orderState, setOrderState] = useState('');

  // Selected Order for Details Modal
  const [selectedOrder, setSelectedOrder] = useState(null);

  // Deduct / 100% Discounted Items / POS Bill Modal State
  // modalMode: null | 'deduct' | 'bill_only' | 'batch'
  const [modalMode, setModalMode] = useState(null);
  const [modalOrder, setModalOrder] = useState(null);
  const [warehouses, setWarehouses] = useState([]);
  const [selectedWarehouseId, setSelectedWarehouseId] = useState('');
  const [stockBySku, setStockBySku] = useState({});
  const [extraItems, setExtraItems] = useState([]);
  const [productQuery, setProductQuery] = useState('');
  const [productResults, setProductResults] = useState([]);
  const [searchingProducts, setSearchingProducts] = useState(false);
  const [generatePosBill, setGeneratePosBill] = useState(true);
  const [invoicePrefix, setInvoicePrefix] = useState('JGST');
  const [availablePrefixes, setAvailablePrefixes] = useState(['JGST', 'GST', 'MFN']);
  const [customInvoiceNo, setCustomInvoiceNo] = useState('');
  const [paymentMethod, setPaymentMethod] = useState('Online');
  const [deductNotes, setDeductNotes] = useState('');
  const [submittingModal, setSubmittingModal] = useState(false);

  const applyPreset = (preset) => {
    setDatePreset(preset);
    if (preset === 'custom') return;
    const { from, to } = getPresetDates(preset);
    setDateFrom(from);
    setDateTo(to);
  };

  const handleSelectViewTab = (nextTab) => {
    setViewTab(nextTab);
    if (nextTab === 'UNPROCESSED') {
      applyPreset('all');
    } else if (datePreset === 'all') {
      applyPreset('7d');
    }
  };

  const fetchStats = useCallback(async () => {
    try {
      const data = await halteOrdersService.getStats();
      setStats(data);
    } catch (err) {
      console.error('Failed to load Halte order stats:', err);
    }
  }, []);

  const fetchOrders = useCallback(async () => {
    setLoading(true);
    try {
      const invStatusParam =
        viewTab === 'UNPROCESSED'
          ? 'PENDING'
          : viewTab === 'DEDUCTED'
            ? 'DEDUCTED'
            : viewTab === 'SKIPPED'
              ? 'SKIPPED'
              : undefined;

      const res = await halteOrdersService.getOrders({
        page: 1,
        limit: 500,
        inventory_status: invStatusParam,
        order_state: orderState || undefined,
        date_from: datePreset !== 'all' && dateFrom ? dateFrom : undefined,
        date_to: datePreset !== 'all' && dateTo ? dateTo : undefined,
        search: search.trim() || undefined,
      });
      setOrders(res.orders || []);
    } catch (err) {
      console.error('Failed to fetch Halte orders:', err);
      addNotification({
        type: 'error',
        message: 'Failed to load website orders from database.'
      });
    } finally {
      setLoading(false);
    }
  }, [viewTab, orderState, datePreset, dateFrom, dateTo, search, addNotification]);

  useEffect(() => {
    fetchStats();
    fetchOrders();
  }, [fetchStats, fetchOrders]);

  // Day-wise grouping (latest day on top, matching Amazon Daily Orders)
  const { dailyGroups, totalQty, totalAmt } = useMemo(() => {
    const groupsMap = new Map();
    let sumQty = 0;
    let sumAmt = 0;

    // Client-side instant search filter for SKU/item match too
    const q = search.trim().toLowerCase();
    const visible = !q
      ? orders
      : orders.filter((o) => {
          const textBlob = [
            o.order_id,
            o.customer_name,
            o.customer_phone,
            o.ship_city,
            o.ship_state,
            o.linked_invoice_number,
            ...(o.items || []).map((it) => `${it.sku || ''} ${it.product_title || ''}`),
          ]
            .filter(Boolean)
            .join(' ')
            .toLowerCase();
          return textBlob.includes(q);
        });

    for (const o of visible) {
      let dayKey = 'Unknown';
      if (o.order_time) {
        const dt = new Date(o.order_time);
        if (!isNaN(dt.getTime())) {
          dayKey = toISODateLocal(dt);
        }
      }
      if (!groupsMap.has(dayKey)) {
        groupsMap.set(dayKey, {
          dayKey,
          items: [],
          totalQty: 0,
          totalAmt: 0,
          pendingCount: 0,
          deductedCount: 0,
        });
      }
      const grp = groupsMap.get(dayKey);
      grp.items.push(o);
      const qVal = Number(o.item_count || 0);
      const aVal = Number(o.total_amount || 0);
      grp.totalQty += qVal;
      grp.totalAmt += aVal;
      if (o.inventory_status === 'PENDING') grp.pendingCount += 1;
      if (o.inventory_status === 'DEDUCTED') grp.deductedCount += 1;
      sumQty += qVal;
      sumAmt += aVal;
    }

    const sortedGroups = Array.from(groupsMap.values()).sort((a, b) => {
      if (a.dayKey === 'Unknown') return 1;
      if (b.dayKey === 'Unknown') return -1;
      return b.dayKey.localeCompare(a.dayKey);
    });

    return {
      dailyGroups: sortedGroups,
      totalQty: sumQty,
      totalAmt: sumAmt,
    };
  }, [orders, search]);

  const visibleCount = useMemo(
    () => dailyGroups.reduce((s, g) => s + g.items.length, 0),
    [dailyGroups]
  );

  // Load warehouses & stock whenever modal opens or warehouse changes
  const refreshDeductContext = useCallback(async (whId, orderObj) => {
    try {
      const skus = (orderObj?.items || []).map((it) => it.sku).filter(Boolean);
      const ctx = await halteOrdersService.getDeductContext({
        warehouse_id: whId ? Number(whId) : undefined,
        skus,
      });
      setWarehouses(ctx.warehouses || []);
      if (ctx.available_prefixes?.length) {
        setAvailablePrefixes(ctx.available_prefixes);
      }
      setStockBySku(ctx.stock_by_sku || {});
    } catch (err) {
      console.error('Failed to load warehouse context:', err);
    }
  }, []);

  const openDeductModal = async (ord, mode = 'deduct') => {
    setModalOrder(ord || null);
    setModalMode(mode);
    // Always prompt cashier to pick the warehouse explicitly
    setSelectedWarehouseId('');
    setStockBySku({});
    setExtraItems([]);
    setProductQuery('');
    setProductResults([]);
    setGeneratePosBill(true);
    setInvoicePrefix('JGST');
    setCustomInvoiceNo('');
    const stLower = (ord?.order_state || '').toLowerCase();
    setPaymentMethod(['paid', 'shipped', 'delivered', 'processing'].includes(stLower) ? 'Online' : 'COD');
    setDeductNotes('');
    await refreshDeductContext('', ord);
  };

  const closeDeductModal = () => {
    if (submittingModal) return;
    setModalMode(null);
    setModalOrder(null);
  };

  useEffect(() => {
    if (!modalMode) return;
    refreshDeductContext(selectedWarehouseId, modalOrder);
  }, [modalMode, selectedWarehouseId, modalOrder, refreshDeductContext]);

  // Debounced product search for adding 100% discounted / extra items
  useEffect(() => {
    if (!modalMode || modalMode === 'batch') return;
    const q = productQuery.trim();
    if (!q) {
      setProductResults([]);
      return;
    }
    const timer = setTimeout(async () => {
      setSearchingProducts(true);
      try {
        const res = await halteOrdersService.searchProducts({
          q,
          warehouse_id: selectedWarehouseId ? Number(selectedWarehouseId) : undefined,
        });
        setProductResults(Array.isArray(res) ? res : []);
      } catch (err) {
        console.error('Product search failed:', err);
      } finally {
        setSearchingProducts(false);
      }
    }, 220);
    return () => clearTimeout(timer);
  }, [productQuery, selectedWarehouseId, modalMode]);

  const handleAddExtraItem = (prod) => {
    setExtraItems((prev) => {
      const existingIdx = prev.findIndex((x) => x.sku === prod.sku);
      if (existingIdx >= 0) {
        return prev.map((x, idx) =>
          idx === existingIdx ? { ...x, quantity: Number(x.quantity || 1) + 1 } : x
        );
      }
      return [
        ...prev,
        {
          product_id: prod.product_id,
          sku: prod.sku,
          product_name: prod.name,
          quantity: 1,
          selling_price: Number(prod.item_rate || 0),
          discount_percent: 100,
          gst_rate: prod.gst_rate ?? 18,
          hsn_sac: prod.hsn || '',
          unit: prod.unit || 'PIECE',
          available_stock: prod.available_stock ?? 0,
          is_freebie: true,
        },
      ];
    });
    setProductQuery('');
    setProductResults([]);
  };

  const handleUpdateExtraItem = (idx, patch) => {
    setExtraItems((prev) =>
      prev.map((item, i) => {
        if (i !== idx) return item;
        const updated = { ...item, ...patch };
        if (patch.discount_percent !== undefined) {
          const pct = Math.min(100, Math.max(0, Number(patch.discount_percent) || 0));
          updated.discount_percent = patch.discount_percent === '' ? '' : pct;
          updated.is_freebie = pct >= 100;
        }
        return updated;
      })
    );
  };

  const handleRemoveExtraItem = (idx) => {
    setExtraItems((prev) => prev.filter((_, i) => i !== idx));
  };

  const handleSyncFromHalte = async () => {
    setSyncing(true);
    try {
      const isAll = lookbackDays === 'all';
      const res = await halteOrdersService.syncOrders({
        lookback_days: isAll ? 365 : Number(lookbackDays),
        sync_all: isAll,
        auto_deduct_paid: false,
      });
      addNotification({
        type: 'success',
        message: res.message || 'Halte.in orders successfully synced!'
      });
      await fetchStats();
      await fetchOrders();
    } catch (err) {
      const msg = err.response?.data?.detail || err.message || 'Failed to sync with Halte.in API';
      addNotification({
        type: 'error',
        message: `Sync Error: ${msg}`
      });
    } finally {
      setSyncing(false);
    }
  };

  const handleConfirmModalSubmit = async () => {
    const needsWarehouse = modalMode !== 'bill_only' || extraItems.length > 0;
    if (needsWarehouse && !selectedWarehouseId) {
      addNotification({
        type: 'error',
        message: 'Please select a warehouse from which to deduct inventory.'
      });
      return;
    }

    setSubmittingModal(true);
    try {
      const cleanExtras = extraItems.map((ext) => {
        const discPct = ext.discount_percent !== '' && ext.discount_percent !== undefined
          ? Math.min(100, Math.max(0, parseFloat(ext.discount_percent) || 0))
          : 100;
        return {
          sku: ext.sku,
          product_id: ext.product_id || undefined,
          product_name: ext.product_name,
          quantity: Math.max(1, parseInt(ext.quantity, 10) || 1),
          selling_price: Math.max(0, parseFloat(ext.selling_price) || 0),
          discount_percent: discPct,
          gst_rate: ext.gst_rate !== undefined ? Number(ext.gst_rate) : undefined,
          hsn_sac: ext.hsn_sac || undefined,
          unit: ext.unit || undefined,
          is_freebie: discPct >= 100,
        };
      });

      if (modalMode === 'batch') {
        const res = await halteOrdersService.batchDeduct({
          warehouse_id: Number(selectedWarehouseId),
          generate_pos_bill: generatePosBill,
          invoice_prefix: invoicePrefix,
        });
        addNotification({
          type: 'success',
          message: `Batch deduction from ${res.warehouse_code}: ${res.successful_ids?.length || 0}/${res.processed_count || 0} orders processed${res.created_bills?.length ? ` (${res.created_bills.length} POS bills created)` : ''}.`
        });
        setModalMode(null);
        setModalOrder(null);
        await fetchStats();
        await fetchOrders();
        return;
      }

      let res;
      if (modalMode === 'bill_only') {
        res = await halteOrdersService.generateBill(modalOrder.order_id, {
          warehouse_id: selectedWarehouseId ? Number(selectedWarehouseId) : undefined,
          extra_items: cleanExtras,
          invoice_prefix: invoicePrefix,
          custom_invoice_number: customInvoiceNo.trim() || undefined,
          payment_method: paymentMethod,
          notes: deductNotes.trim() || undefined,
        });
      } else {
        res = await halteOrdersService.deductOrder(modalOrder.order_id, {
          warehouse_id: Number(selectedWarehouseId),
          extra_items: cleanExtras,
          generate_pos_bill: generatePosBill,
          invoice_prefix: invoicePrefix,
          custom_invoice_number: customInvoiceNo.trim() || undefined,
          payment_method: paymentMethod,
          notes: deductNotes.trim() || undefined,
        });
      }

      addNotification({
        type: 'success',
        message: res.message || `Order #${modalOrder.order_id} processed.`
      });
      setModalMode(null);
      setModalOrder(null);
      await fetchStats();
      await fetchOrders();

      if (res?.sale_id) {
        navigate(`/sales/${res.sale_id}/invoice`, {
          state: res.receipt ? { receipt: res.receipt } : undefined
        });
      }
    } catch (err) {
      const msg = err.response?.data?.detail || err.message || 'Operation failed';
      addNotification({
        type: 'error',
        message: `Failed: ${msg}`
      });
    } finally {
      setSubmittingModal(false);
    }
  };

  const handleSkipOrder = async (orderId) => {
    try {
      await halteOrdersService.skipOrder(orderId);
      addNotification({
        type: 'info',
        message: `Order #${orderId} marked as SKIPPED.`
      });
      await fetchStats();
      await fetchOrders();
    } catch (err) {
      addNotification({
        type: 'error',
        message: 'Failed to update order status.'
      });
    }
  };

  const formatCurrency = (amt) =>
    new Intl.NumberFormat('en-IN', {
      style: 'currency',
      currency: 'INR',
      maximumFractionDigits: 0,
    }).format(amt || 0);

  const formatTimeShort = (isoStr) => {
    if (!isoStr) return '-';
    try {
      const d = new Date(isoStr);
      if (isNaN(d.getTime())) return '-';
      return d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: true });
    } catch {
      return '-';
    }
  };

  const formatDateFull = (isoStr) => {
    if (!isoStr) return '-';
    try {
      const d = new Date(isoStr);
      if (isNaN(d.getTime())) return String(isoStr);
      return d.toLocaleString('en-IN', {
        day: '2-digit',
        month: '2-digit',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
    } catch {
      return String(isoStr);
    }
  };

  const extraPaidTotal = extraItems.reduce(
    (sum, it) => sum + Number(it.quantity || 0) * Number(it.selling_price || 0),
    0
  );

  return (
    <div className={styles.screenShell}>
      {/* Compact Header */}
      <div className={styles.header}>
        <div className={styles.titleArea}>
          <h1>
            <FiGlobe style={{ color: '#2563eb' }} />
            Website Orders (Halte.in)
          </h1>
          <span className={styles.latestPill}>
            Latest: {stats?.latest_order_time ? formatDateFull(stats.latest_order_time) : 'None'}
          </span>
        </div>

        <div className={styles.actionControls}>
          <select
            className={styles.lookbackSelect}
            value={lookbackDays}
            onChange={(e) => setLookbackDays(e.target.value)}
            title="Sync lookback window"
          >
            <option value="7">Sync 7 Days</option>
            <option value="15">Sync 15 Days</option>
            <option value="30">Sync 30 Days</option>
            <option value="90">Sync 90 Days</option>
            <option value="all">Sync All</option>
          </select>

          <button
            className={styles.syncBtn}
            onClick={handleSyncFromHalte}
            disabled={syncing}
          >
            <FiRefreshCw className={syncing ? 'spin-icon' : ''} />
            {syncing ? 'Syncing...' : 'Sync Orders'}
          </button>

          {stats?.pending_deduction > 0 && (
            <button
              className={styles.batchDeductBtn}
              onClick={() => openDeductModal(null, 'batch')}
              disabled={loading || syncing}
            >
              <FiCheck />
              Deduct Pending ({stats.pending_deduction})
            </button>
          )}
        </div>
      </div>

      {/* View Tabs (exact Amazon Orders tab bar) */}
      <div className={styles.viewTabBar}>
        {[
          { id: 'UNPROCESSED', label: 'Unprocessed Orders', count: stats?.unprocessed_count ?? 0, warn: true },
          { id: 'ALL', label: 'All Website Orders', count: stats?.total_orders ?? 0 },
          { id: 'DEDUCTED', label: 'Deducted & Billed', count: stats?.deducted_count ?? 0 },
          { id: 'SKIPPED', label: 'Skipped', count: stats?.skipped_count ?? 0 },
        ].map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => handleSelectViewTab(tab.id)}
            className={`${styles.viewTab} ${viewTab === tab.id ? styles.viewTabActive : ''}`}
          >
            <span>{tab.label}</span>
            <span className={`${styles.viewTabCount} ${tab.warn && tab.count > 0 ? styles.viewTabCountWarn : ''}`}>
              {tab.count}
            </span>
          </button>
        ))}
      </div>

      {/* Day-Wise Presets & Filters (Single Compact Strip like Amazon Daily Orders) */}
      <div className={styles.dateToolbar}>
        <div className={styles.presetGroup}>
          {[
            { id: '1d', label: '1 Day (Today)' },
            { id: '3d', label: 'Last 3 Days' },
            { id: '7d', label: 'Last 7 Days' },
            { id: '30d', label: 'Last 30 Days' },
            { id: 'custom', label: 'Custom' },
            { id: 'all', label: 'All Dates' },
          ].map((p) => (
            <button
              key={p.id}
              type="button"
              onClick={() => applyPreset(p.id)}
              className={`${styles.presetBtn} ${datePreset === p.id ? styles.presetBtnActive : ''}`}
            >
              {p.label}
            </button>
          ))}
        </div>

        {datePreset !== 'all' && (
          <div className={styles.dateInputs}>
            <input
              type="date"
              value={dateFrom}
              onChange={(e) => {
                setDatePreset('custom');
                setDateFrom(e.target.value);
              }}
              className={styles.dateInput}
            />
            <span style={{ color: '#64748b', fontSize: '12px' }}>to</span>
            <input
              type="date"
              value={dateTo}
              onChange={(e) => {
                setDatePreset('custom');
                setDateTo(e.target.value);
              }}
              className={styles.dateInput}
            />
          </div>
        )}

        <div className={styles.inlineFilters}>
          <div className={styles.searchBoxCompact}>
            <FiSearch className={styles.searchIcon} />
            <input
              type="text"
              className={styles.searchInputCompact}
              placeholder="Search #ID, name, phone, SKU, city..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>

          <select
            className={styles.filterSelectCompact}
            value={orderState}
            onChange={(e) => setOrderState(e.target.value)}
          >
            <option value="">All Payment States</option>
            <option value="PAID">PAID</option>
            <option value="Shipped">Shipped</option>
            <option value="UNPAID">UNPAID / COD</option>
            <option value="Delivered">Delivered</option>
            <option value="Cancelled">Cancelled</option>
          </select>
        </div>

        <div className={styles.intervalSummary}>
          <strong>{visibleCount}</strong> orders · <strong>{totalQty}</strong> qty ·{' '}
          <strong>{formatCurrency(totalAmt)}</strong> · <strong>{dailyGroups.length}</strong> day(s)
        </div>
      </div>

      {/* Single-Screen Day-Wise Scrollable Workspace */}
      <div className={styles.dailyViewport}>
        {loading ? (
          <div className={styles.emptyBox}>Loading website orders...</div>
        ) : dailyGroups.length === 0 ? (
          <div className={styles.emptyBox}>
            <p style={{ margin: '0 0 10px 0' }}>
              No {viewTab === 'UNPROCESSED' ? 'unprocessed ' : ''}website orders found
              {datePreset !== 'all' && dateFrom && dateTo ? ` between ${dateFrom} and ${dateTo}` : ''}.
            </p>
            <div style={{ display: 'flex', gap: '8px', justifyContent: 'center', flexWrap: 'wrap' }}>
              {datePreset !== '7d' && (
                <button className={styles.presetBtn} onClick={() => applyPreset('7d')}>Show Last 7 Days</button>
              )}
              {datePreset !== 'all' && (
                <button className={styles.syncBtn} onClick={() => applyPreset('all')}>Show All Dates</button>
              )}
            </div>
          </div>
        ) : (
          <div className={styles.dailyStack}>
            {dailyGroups.map((group) => (
              <div key={group.dayKey} className={styles.daySection}>
                <div className={styles.dayHeader}>
                  <div className={styles.dayTitle}>{formatDayHeading(group.dayKey)}</div>
                  <div className={styles.dayMeta}>
                    <span className={styles.dayChip}>{group.items.length} order{group.items.length === 1 ? '' : 's'}</span>
                    <span className={styles.dayChip}>{group.totalQty} qty</span>
                    <span className={styles.dayChip}>{formatCurrency(group.totalAmt)}</span>
                    {group.pendingCount > 0 && (
                      <span className={`${styles.dayChip} ${styles.dayChipWarn}`}>
                        {group.pendingCount} Unprocessed
                      </span>
                    )}
                    {group.deductedCount > 0 && (
                      <span className={`${styles.dayChip} ${styles.dayChipOk}`}>
                        {group.deductedCount} Deducted
                      </span>
                    )}
                  </div>
                </div>

                <table className={styles.compactTable}>
                  <thead>
                    <tr>
                      <th style={{ width: '92px' }}>Order ID</th>
                      <th>Customer / Destination</th>
                      <th>Items (SKU × Qty)</th>
                      <th style={{ width: '82px' }}>Total</th>
                      <th style={{ width: '88px' }}>Payment</th>
                      <th style={{ width: '165px' }}>Warehouse / POS Bill</th>
                      <th style={{ width: '210px', textAlign: 'right' }}>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {group.items.map((ord) => {
                      const stateLower = (ord.order_state || '').toLowerCase();
                      const isPaid = stateLower === 'paid' || stateLower === 'shipped' || stateLower === 'delivered' || stateLower === 'processing';
                      const isDeducted = ord.inventory_status === 'DEDUCTED';
                      const isSkipped = ord.inventory_status === 'SKIPPED';

                      return (
                        <tr key={ord.order_id}>
                          <td>
                            <span
                              className={styles.orderId}
                              onClick={() => setSelectedOrder(ord)}
                              title="Click for order details"
                            >
                              #{ord.order_id}
                            </span>
                            <div className={styles.subTiny}>{formatTimeShort(ord.order_time)}</div>
                          </td>

                          <td>
                            <div className={styles.customerNameCompact}>{ord.customer_name || 'Customer'}</div>
                            <div className={styles.subTiny}>
                              {ord.customer_phone || '-'}
                              {ord.ship_city ? ` · ${ord.ship_city}${ord.ship_state ? `, ${ord.ship_state}` : ''}` : ''}
                            </div>
                          </td>

                          <td>
                            <div className={styles.itemsCompactWrap}>
                              {(ord.items || []).map((item, idx) => (
                                <div key={idx} className={styles.itemLineCompact}>
                                  <span className={styles.itemSku}>{item.sku}</span>
                                  <span className={styles.itemQty}>×{item.quantity}</span>
                                  <span className={styles.itemTitleTrunc} title={item.product_title || ''}>
                                    {item.product_title || ''}
                                  </span>
                                </div>
                              ))}
                            </div>
                          </td>

                          <td className={styles.amount}>{formatCurrency(ord.total_amount)}</td>

                          <td>
                            <span className={`${styles.badge} ${isPaid ? (stateLower === 'shipped' ? styles.badgeShipped : styles.badgePaid) : styles.badgeUnpaid}`}>
                              {ord.order_state}
                            </span>
                          </td>

                          <td>
                            <div style={{ display: 'flex', flexDirection: 'column', gap: '2px', alignItems: 'flex-start' }}>
                              {isDeducted ? (
                                <span className={`${styles.badge} ${styles.badgeDeducted}`}>
                                  <FiCheckCircle /> {ord.deducted_warehouse_code || 'DEDUCTED'}
                                </span>
                              ) : isSkipped ? (
                                <span className={`${styles.badge} ${styles.badgeSkipped}`}>Skipped</span>
                              ) : (
                                <span className={`${styles.badge} ${styles.badgePending}`}>
                                  <FiAlertCircle /> Unprocessed
                                </span>
                              )}
                              {ord.linked_invoice_number && (
                                <span className={styles.billTag}>{ord.linked_invoice_number}</span>
                              )}
                            </div>
                          </td>

                          <td style={{ textAlign: 'right' }}>
                            <div className={styles.actionBtnGroup} style={{ justifyContent: 'flex-end' }}>
                              {!isDeducted && !isSkipped && (
                                <>
                                  <button
                                    className={styles.actionDeductBtn}
                                    onClick={() => openDeductModal(ord, 'deduct')}
                                    title="Select warehouse, add 100% discounted items, deduct stock & create POS bill"
                                  >
                                    Deduct &amp; Bill
                                  </button>
                                  <button
                                    className={styles.actionSkipBtn}
                                    onClick={() => handleSkipOrder(ord.order_id)}
                                    title="Skip stock deduction"
                                  >
                                    Skip
                                  </button>
                                </>
                              )}
                              {isDeducted && ord.linked_sale_id && (
                                <button
                                  className={styles.actionViewBillBtn}
                                  onClick={() => navigate(`/sales/${ord.linked_sale_id}/invoice`)}
                                  title={`Open POS Bill ${ord.linked_invoice_number || ''}`}
                                >
                                  <FiFileText /> POS Bill
                                </button>
                              )}
                              {isDeducted && !ord.linked_sale_id && (
                                <button
                                  className={styles.actionDeductBtn}
                                  onClick={() => openDeductModal(ord, 'bill_only')}
                                  title="Generate POS Tax Invoice"
                                >
                                  + POS Bill
                                </button>
                              )}
                              {isPaid && (
                                <button
                                  className={styles.actionViewBtn}
                                  style={{ color: '#b45309', borderColor: '#fcd34d' }}
                                  onClick={() => navigate(`/sales-returns?halteOrderId=${ord.order_id}`)}
                                  title="Create SR Website Return"
                                >
                                  <FiRotateCcw />
                                </button>
                              )}
                              <button
                                className={styles.actionViewBtn}
                                onClick={() => setSelectedOrder(ord)}
                                title="Order details"
                              >
                                <FiEye />
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Order Details Modal */}
      {selectedOrder && (
        <div className={styles.modalBackdrop} onClick={() => setSelectedOrder(null)}>
          <div className={styles.modalContent} onClick={(e) => e.stopPropagation()}>
            <div className={styles.modalHeader}>
              <h3 style={{ margin: 0 }}>Halte.in Order #{selectedOrder.order_id} Details</h3>
              <button className={styles.modalClose} onClick={() => setSelectedOrder(null)}>
                <FiX />
              </button>
            </div>

            <div className={styles.modalGrid}>
              <div className={styles.modalSection}>
                <h4>Customer Information</h4>
                <div><strong>Name:</strong> {selectedOrder.customer_name || 'N/A'}</div>
                <div><strong>Phone:</strong> {selectedOrder.customer_phone || 'N/A'}</div>
                <div><strong>Email:</strong> {selectedOrder.customer_email || 'N/A'}</div>
              </div>

              <div className={styles.modalSection}>
                <h4>Order Summary</h4>
                <div><strong>Order Date:</strong> {formatDateFull(selectedOrder.order_time)}</div>
                <div><strong>Status:</strong> {selectedOrder.order_state}</div>
                <div><strong>Total Amount:</strong> {formatCurrency(selectedOrder.total_amount)}</div>
                <div>
                  <strong>Inventory:</strong> {selectedOrder.inventory_status}
                  {selectedOrder.deducted_warehouse_code ? ` (${selectedOrder.deducted_warehouse_code})` : ''}
                </div>
                {selectedOrder.linked_invoice_number && (
                  <div><strong>POS Bill:</strong> {selectedOrder.linked_invoice_number}</div>
                )}
              </div>
            </div>

            {selectedOrder.shipping_address && (
              <div className={styles.modalSection} style={{ marginBottom: '12px' }}>
                <h4>Shipping Address</h4>
                <div>{selectedOrder.shipping_address.address_line_1 || selectedOrder.shipping_address.line1}</div>
                {(selectedOrder.shipping_address.address_line_2 || selectedOrder.shipping_address.line2) && (
                  <div>{selectedOrder.shipping_address.address_line_2 || selectedOrder.shipping_address.line2}</div>
                )}
                <div>
                  {selectedOrder.shipping_address.city}, {selectedOrder.shipping_address.state} - {selectedOrder.shipping_address.zip_code}
                </div>
              </div>
            )}

            <h4>Order Items ({selectedOrder.items?.length || 0})</h4>
            <table className={styles.modalItemsTable}>
              <thead>
                <tr>
                  <th>SKU</th>
                  <th>Product Title</th>
                  <th>Qty</th>
                  <th>Price</th>
                  <th>Line Total</th>
                </tr>
              </thead>
              <tbody>
                {selectedOrder.items?.map((it, idx) => (
                  <tr key={idx}>
                    <td><code>{it.sku}</code></td>
                    <td>{it.product_title || it.sku}</td>
                    <td>{it.quantity}</td>
                    <td>{formatCurrency(it.price_at_purchase)}</td>
                    <td>{formatCurrency((it.quantity || 1) * (it.price_at_purchase || 0))}</td>
                  </tr>
                ))}
              </tbody>
            </table>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '18px' }}>
              {selectedOrder.inventory_status !== 'DEDUCTED' && selectedOrder.inventory_status !== 'SKIPPED' && (
                <button
                  className={styles.actionDeductBtn}
                  style={{ padding: '8px 16px', fontSize: '13px' }}
                  onClick={() => {
                    const ordRef = selectedOrder;
                    setSelectedOrder(null);
                    openDeductModal(ordRef, 'deduct');
                  }}
                >
                  Select Warehouse, 100% Discounted Items &amp; Create POS Bill
                </button>
              )}
              {selectedOrder.linked_sale_id && (
                <button
                  className={styles.actionViewBillBtn}
                  style={{ padding: '8px 16px', fontSize: '13px' }}
                  onClick={() => navigate(`/sales/${selectedOrder.linked_sale_id}/invoice`)}
                >
                  <FiFileText /> View POS Bill ({selectedOrder.linked_invoice_number})
                </button>
              )}
              <button
                className={styles.actionSkipBtn}
                style={{ padding: '8px 16px' }}
                onClick={() => setSelectedOrder(null)}
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Warehouse Selection + 100% Discounted Items + POS Bill Modal */}
      {modalMode && (
        <div className={styles.modalBackdrop} onClick={closeDeductModal}>
          <div className={`${styles.modalContent} ${styles.deductModalWide}`} onClick={(e) => e.stopPropagation()}>
            <div className={styles.modalHeader}>
              <div>
                <h3 style={{ margin: 0 }}>
                  {modalMode === 'batch'
                    ? `Batch Deduct ${stats?.pending_deduction ?? 0} Pending Paid Orders`
                    : modalMode === 'bill_only'
                      ? `Create POS Tax Invoice — Order #${modalOrder?.order_id}`
                      : `Deduct Inventory & Create POS Bill — Order #${modalOrder?.order_id}`}
                </h3>
                {modalOrder && (
                  <div style={{ fontSize: '12px', color: '#6b7280', marginTop: '4px' }}>
                    {modalOrder.customer_name || 'Customer'} · {modalOrder.ship_city || ''}{modalOrder.ship_state ? `, ${modalOrder.ship_state}` : ''} · Paid Total: <strong>{formatCurrency(modalOrder.total_amount)}</strong>
                  </div>
                )}
              </div>
              <button className={styles.modalClose} onClick={closeDeductModal}>
                <FiX />
              </button>
            </div>

            <div className={styles.modalFieldGroup}>
              <label className={styles.modalLabel}>
                Select Warehouse to Deduct From {modalMode === 'bill_only' && extraItems.length === 0 ? '(Required if adding 100% discounted items)' : '*'}
              </label>
              <select
                className={styles.modalSelect}
                value={selectedWarehouseId}
                onChange={(e) => setSelectedWarehouseId(e.target.value)}
              >
                <option value="">-- Select Warehouse (Required) --</option>
                {warehouses.map((wh) => (
                  <option key={wh.id} value={wh.id}>
                    {wh.code} — {wh.name} ({wh.warehouse_type})
                  </option>
                ))}
              </select>
            </div>

            {modalOrder && (
              <div className={styles.modalBlock}>
                <div className={styles.modalBlockHeader}>
                  <span>Order Items ({modalOrder.items?.length || 0})</span>
                  {selectedWarehouseId && <span className={styles.hintText}>Live stock in selected warehouse</span>}
                </div>
                <table className={styles.modalItemsTable}>
                  <thead>
                    <tr>
                      <th>SKU</th>
                      <th>Item</th>
                      <th>Qty</th>
                      <th>Web Price</th>
                      <th>Warehouse Stock</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(modalOrder.items || []).map((it, idx) => {
                      const skuU = String(it.sku || '').toUpperCase();
                      const avail = stockBySku[skuU];
                      const lowStock = selectedWarehouseId && (avail === undefined || avail < Number(it.quantity || 1));
                      return (
                        <tr key={idx}>
                          <td><code>{it.sku}</code></td>
                          <td style={{ fontSize: '12px' }}>{it.product_title || it.sku}</td>
                          <td><strong>{it.quantity}</strong></td>
                          <td>{formatCurrency(it.price_at_purchase)}</td>
                          <td>
                            {!selectedWarehouseId ? (
                              <span style={{ color: '#9ca3af', fontSize: '12px' }}>Select warehouse</span>
                            ) : (
                              <span style={{ fontWeight: 700, color: lowStock ? '#dc2626' : '#059669' }}>
                                {avail ?? 0} in stock
                              </span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {modalMode !== 'batch' && (
              <div className={styles.modalBlock}>
                <div className={styles.modalBlockHeader}>
                  <span><FiGift style={{ verticalAlign: '-2px', color: '#7c3aed' }} /> Add 100% Discounted / Extra Items (e.g. Gloves, Bungee Ropes)</span>
                </div>

                <div className={styles.extraSearchWrap}>
                  <FiSearch className={styles.searchIcon} />
                  <input
                    type="text"
                    className={styles.searchInput}
                    placeholder="Search JSPL product by SKU or name (e.g. gloves, bungee, sprayer)..."
                    value={productQuery}
                    onChange={(e) => setProductQuery(e.target.value)}
                  />
                  {searchingProducts && <span className={styles.searchSpinner}>Searching...</span>}
                  {productResults.length > 0 && (
                    <div className={styles.searchDropdown}>
                      {productResults.map((p) => (
                        <button
                          key={p.product_id}
                          type="button"
                          className={styles.searchResultBtn}
                          onClick={() => handleAddExtraItem(p)}
                        >
                          <div>
                            <strong>{p.sku}</strong> — <span>{p.name}</span>
                          </div>
                          <div className={styles.searchResultMeta}>
                            Stock: {p.available_stock} · Rate: ₹{Number(p.item_rate || 0).toFixed(2)} · + Add (100% Disc)
                          </div>
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                {extraItems.length > 0 && (
                  <table className={styles.modalItemsTable}>
                    <thead>
                      <tr>
                        <th>SKU</th>
                        <th>Item Name</th>
                        <th style={{ width: '70px' }}>Qty</th>
                        <th style={{ width: '100px' }}>Rate (₹)</th>
                        <th style={{ width: '80px' }}>Disc %</th>
                        <th style={{ width: '80px' }}>Net</th>
                        <th>Stock</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {extraItems.map((ext, idx) => {
                        const qtyVal = Math.max(0, Number(ext.quantity) || 0);
                        const rateVal = Math.max(0, Number(ext.selling_price) || 0);
                        const discVal = ext.discount_percent !== '' && ext.discount_percent !== undefined
                          ? Math.min(100, Math.max(0, Number(ext.discount_percent) || 0))
                          : 100;
                        const netVal = qtyVal * rateVal * (1 - discVal / 100);
                        return (
                          <tr key={ext.sku}>
                            <td><code>{ext.sku}</code></td>
                            <td style={{ fontSize: '12px' }}>
                              {ext.product_name}
                              {discVal >= 100 && (
                                <span className={styles.disc100Pill}>100% DISC</span>
                              )}
                            </td>
                            <td>
                              <input
                                type="number"
                                min="1"
                                className={styles.inlineNumInput}
                                value={ext.quantity}
                                onChange={(e) => handleUpdateExtraItem(idx, { quantity: e.target.value })}
                              />
                            </td>
                            <td>
                              <input
                                type="number"
                                min="0"
                                step="0.01"
                                className={styles.inlineNumInput}
                                value={ext.selling_price}
                                onChange={(e) => handleUpdateExtraItem(idx, { selling_price: e.target.value })}
                              />
                            </td>
                            <td>
                              <input
                                type="number"
                                min="0"
                                max="100"
                                step="1"
                                className={styles.inlineNumInput}
                                value={ext.discount_percent ?? 100}
                                onChange={(e) => handleUpdateExtraItem(idx, { discount_percent: e.target.value })}
                              />
                            </td>
                            <td style={{ fontSize: '12px', fontWeight: 600 }}>₹{netVal.toFixed(2)}</td>
                            <td style={{ fontSize: '12px', fontWeight: 600 }}>{ext.available_stock ?? '-'}</td>
                            <td style={{ textAlign: 'right' }}>
                              <button
                                type="button"
                                className={styles.removeExtraBtn}
                                onClick={() => handleRemoveExtraItem(idx)}
                                title="Remove item"
                              >
                                <FiTrash2 />
                              </button>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            )}

            <div className={styles.modalBlock}>
              <label className={styles.checkboxRow}>
                <input
                  type="checkbox"
                  checked={modalMode === 'bill_only' ? true : generatePosBill}
                  disabled={modalMode === 'bill_only'}
                  onChange={(e) => setGeneratePosBill(e.target.checked)}
                />
                <span><strong>Generate Same POS Format Tax Invoice</strong> (ready to view &amp; print from Sales / POS)</span>
              </label>

              {(generatePosBill || modalMode === 'bill_only') && (
                <div className={styles.billOptionsGrid}>
                  <div>
                    <label className={styles.subLabel}>Invoice Series</label>
                    <select
                      className={styles.modalSelect}
                      value={invoicePrefix}
                      onChange={(e) => setInvoicePrefix(e.target.value)}
                    >
                      {availablePrefixes.map((pf) => (
                        <option key={pf} value={pf}>{pf}-</option>
                      ))}
                    </select>
                  </div>

                  {modalMode !== 'batch' && (
                    <>
                      <div>
                        <label className={styles.subLabel}>Payment Mode</label>
                        <select
                          className={styles.modalSelect}
                          value={paymentMethod}
                          onChange={(e) => setPaymentMethod(e.target.value)}
                        >
                          <option value="Online">Online / Website Paid</option>
                          <option value="UPI">UPI</option>
                          <option value="COD">COD</option>
                          <option value="Cash">Cash</option>
                          <option value="Card">Card</option>
                          <option value="Bank Transfer">Bank Transfer</option>
                        </select>
                      </div>

                      <div>
                        <label className={styles.subLabel}>Custom Invoice No. (Optional)</label>
                        <input
                          type="text"
                          className={styles.modalInput}
                          placeholder="Auto next number"
                          value={customInvoiceNo}
                          onChange={(e) => setCustomInvoiceNo(e.target.value)}
                        />
                      </div>
                    </>
                  )}
                </div>
              )}

              {modalMode !== 'batch' && (
                <div style={{ marginTop: '10px' }}>
                  <label className={styles.subLabel}>Dispatch / Packing Notes (Optional)</label>
                  <input
                    type="text"
                    className={styles.modalInput}
                    placeholder="e.g. Packed 1 pair gloves + 2 bungee ropes from selected warehouse"
                    value={deductNotes}
                    onChange={(e) => setDeductNotes(e.target.value)}
                  />
                </div>
              )}

              {modalOrder && extraPaidTotal > 0 && (
                <div style={{ marginTop: '8px', fontSize: '12px', color: '#1e40af' }}>
                  Bill Total with Added Items: <strong>{formatCurrency((modalOrder.total_amount || 0) + extraPaidTotal)}</strong>
                </div>
              )}
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '18px' }}>
              <button className={styles.actionSkipBtn} style={{ padding: '9px 16px' }} onClick={closeDeductModal} disabled={submittingModal}>
                Cancel
              </button>
              <button
                className={styles.actionDeductBtn}
                style={{ padding: '9px 18px', fontSize: '13px' }}
                onClick={handleConfirmModalSubmit}
                disabled={submittingModal || ((modalMode !== 'bill_only' || extraItems.length > 0) && !selectedWarehouseId)}
              >
                <FiPlus style={{ verticalAlign: '-2px' }} />{' '}
                {submittingModal
                  ? 'Processing...'
                  : modalMode === 'batch'
                    ? `Deduct All Pending${generatePosBill ? ' & Create POS Bills' : ''}`
                    : modalMode === 'bill_only'
                      ? 'Create POS Format Bill'
                      : `Deduct Stock${generatePosBill ? ' & Generate POS Bill' : ''}`}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default HalteOrdersSync;
