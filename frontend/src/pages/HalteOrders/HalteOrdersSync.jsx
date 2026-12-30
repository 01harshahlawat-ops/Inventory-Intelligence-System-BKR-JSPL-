import React, { useState, useEffect, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import halteOrdersService from '../../services/halteOrdersService';
import { useNotificationStore } from '../../stores/notificationStore';
import {
  FiRefreshCw, FiGlobe, FiSearch, FiCheckCircle, FiAlertCircle,
  FiBox, FiX, FiEye, FiCheck, FiRotateCcw, FiFileText, FiPlus, FiTrash2, FiGift
} from 'react-icons/fi';
import styles from './HalteOrdersSync.module.css';

const HalteOrdersSync = () => {
  const navigate = useNavigate();
  const { addNotification } = useNotificationStore();

  const [orders, setOrders] = useState([]);
  const [stats, setStats] = useState(null);
  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);

  // Filters & Pagination
  const [lookbackDays, setLookbackDays] = useState(30);
  const [search, setSearch] = useState('');
  const [inventoryStatus, setInventoryStatus] = useState('');
  const [orderState, setOrderState] = useState('');
  const [page, setPage] = useState(1);
  const [totalOrders, setTotalOrders] = useState(0);
  const limit = 50;

  // Selected Order for Details Modal
  const [selectedOrder, setSelectedOrder] = useState(null);

  // Deduct / Freebies / POS Bill Modal State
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
      const res = await halteOrdersService.getOrders({
        page,
        limit,
        inventory_status: inventoryStatus || undefined,
        order_state: orderState || undefined,
        search: search.trim() || undefined
      });
      setOrders(res.orders || []);
      setTotalOrders(res.total || 0);
    } catch (err) {
      console.error('Failed to fetch Halte orders:', err);
      addNotification({
        type: 'error',
        message: 'Failed to load website orders from database.'
      });
    } finally {
      setLoading(false);
    }
  }, [page, inventoryStatus, orderState, search, addNotification]);

  useEffect(() => {
    fetchStats();
    fetchOrders();
  }, [fetchStats, fetchOrders]);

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
    // Always require explicit warehouse selection — never default blindly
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

  // Debounced product search for adding freebies / extra items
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
        console.error('Freebie search failed:', err);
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
          selling_price: 0,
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
        if (patch.selling_price !== undefined) {
          updated.is_freebie = Number(patch.selling_price || 0) <= 0;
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
      const cleanExtras = extraItems.map((ext) => ({
        sku: ext.sku,
        product_id: ext.product_id || undefined,
        product_name: ext.product_name,
        quantity: Math.max(1, parseInt(ext.quantity, 10) || 1),
        selling_price: Math.max(0, parseFloat(ext.selling_price) || 0),
        gst_rate: ext.gst_rate !== undefined ? Number(ext.gst_rate) : undefined,
        hsn_sac: ext.hsn_sac || undefined,
        unit: ext.unit || undefined,
        is_freebie: Number(ext.selling_price || 0) <= 0,
      }));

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

  const formatCurrency = (amt) => {
    return new Intl.NumberFormat('en-IN', {
      style: 'currency',
      currency: 'INR',
      maximumFractionDigits: 2
    }).format(amt || 0);
  };

  const formatDate = (isoStr) => {
    if (!isoStr) return '-';
    try {
      const d = new Date(isoStr);
      if (isNaN(d.getTime())) return String(isoStr);
      const day = String(d.getDate()).padStart(2, '0');
      const month = String(d.getMonth() + 1).padStart(2, '0');
      const year = d.getFullYear();
      const hours = String(d.getHours()).padStart(2, '0');
      const mins = String(d.getMinutes()).padStart(2, '0');
      return `${day}/${month}/${year} ${hours}:${mins}`;
    } catch (e) {
      return String(isoStr);
    }
  };

  const totalPages = Math.ceil(totalOrders / limit) || 1;
  const extraPaidTotal = extraItems.reduce(
    (sum, it) => sum + (Number(it.quantity || 0) * Number(it.selling_price || 0)),
    0
  );

  return (
    <div className={styles.container}>
      {/* Header */}
      <div className={styles.header}>
        <div className={styles.titleArea}>
          <h1>
            <FiGlobe style={{ color: '#2563eb' }} />
            Halte Orders Sync (Website Orders)
          </h1>
          <p>Sync Halte.in website orders, select dispatch warehouse, attach freebies (e.g. gloves/ropes), and generate POS Tax Invoices.</p>
          <div className={styles.warehouseBadge}>
            <FiBox /> Interactive Warehouse Selection + POS Billing Enabled
          </div>
        </div>

        <div className={styles.actionControls}>
          <select
            className={styles.lookbackSelect}
            value={lookbackDays}
            onChange={(e) => setLookbackDays(e.target.value)}
          >
            <option value="7">Last 7 Days</option>
            <option value="15">Last 15 Days</option>
            <option value="30">Last 30 Days</option>
            <option value="60">Last 60 Days</option>
            <option value="90">Last 90 Days</option>
            <option value="all">All Time (Complete History)</option>
          </select>

          <button
            className={styles.syncBtn}
            onClick={handleSyncFromHalte}
            disabled={syncing}
          >
            <FiRefreshCw className={syncing ? 'spin-icon' : ''} />
            {syncing ? 'Syncing Halte.in...' : 'Sync Latest Orders'}
          </button>

          {stats?.pending_deduction > 0 && (
            <button
              className={styles.batchDeductBtn}
              onClick={() => openDeductModal(null, 'batch')}
              disabled={loading || syncing}
            >
              <FiCheck />
              Deduct All Pending Paid ({stats.pending_deduction})
            </button>
          )}
        </div>
      </div>

      {/* Metrics Summary */}
      <div className={styles.metricsGrid}>
        <div className={styles.metricCard}>
          <div className={styles.metricLabel}>Total Website Orders</div>
          <div className={styles.metricValue}>{stats?.total_orders ?? 0}</div>
          <div className={styles.metricSub}>Recorded from Halte.in</div>
        </div>

        <div className={`${styles.metricCard} ${styles.revenueCard}`}>
          <div className={styles.metricLabel}>Total Website GMV</div>
          <div className={styles.metricValue}>{formatCurrency(stats?.total_revenue)}</div>
          <div className={styles.metricSub}>Combined order value</div>
        </div>

        <div className={`${styles.metricCard} ${styles.pendingCard}`}>
          <div className={styles.metricLabel}>Pending Stock Deduction</div>
          <div className={styles.metricValue} style={{ color: stats?.pending_deduction > 0 ? '#d97706' : '#111827' }}>
            {stats?.pending_deduction ?? 0}
          </div>
          <div className={styles.metricSub}>Paid orders awaiting warehouse selection</div>
        </div>

        <div className={`${styles.metricCard} ${styles.deductedCard}`}>
          <div className={styles.metricLabel}>Deducted & Dispatched</div>
          <div className={styles.metricValue} style={{ color: '#059669' }}>
            {stats?.deducted_count ?? 0}
          </div>
          <div className={styles.metricSub}>Inventory deducted across selected warehouses</div>
        </div>
      </div>

      {/* Filter Bar */}
      <div className={styles.filterCard}>
        <div className={styles.searchBox}>
          <FiSearch className={styles.searchIcon} />
          <input
            type="text"
            className={styles.searchInput}
            placeholder="Search by Order ID (#10376), customer name, phone, city..."
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setPage(1);
            }}
          />
        </div>

        <select
          className={styles.filterSelect}
          value={inventoryStatus}
          onChange={(e) => {
            setInventoryStatus(e.target.value);
            setPage(1);
          }}
        >
          <option value="">All Inventory Statuses</option>
          <option value="PENDING">Pending Deduction</option>
          <option value="DEDUCTED">Deducted</option>
          <option value="SKIPPED">Skipped</option>
        </select>

        <select
          className={styles.filterSelect}
          value={orderState}
          onChange={(e) => {
            setOrderState(e.target.value);
            setPage(1);
          }}
        >
          <option value="">All Order States</option>
          <option value="PAID">PAID</option>
          <option value="Shipped">Shipped</option>
          <option value="UNPAID">UNPAID / COD</option>
          <option value="Delivered">Delivered</option>
          <option value="Cancelled">Cancelled</option>
        </select>
      </div>

      {/* Orders Table */}
      <div className={styles.tableCard}>
        <div className={styles.tableResponsive}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>Order ID</th>
                <th>Order Date</th>
                <th>Customer Details</th>
                <th>Destination</th>
                <th>Items (SKU & Qty)</th>
                <th>Order Total</th>
                <th>Payment Status</th>
                <th>Inventory & POS Bill</th>
                <th style={{ textAlign: 'right' }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan="9" style={{ textAlign: 'center', padding: '36px' }}>
                    Loading website orders...
                  </td>
                </tr>
              ) : orders.length === 0 ? (
                <tr>
                  <td colSpan="9">
                    <div className={styles.emptyState}>
                      <FiGlobe style={{ fontSize: '32px', marginBottom: '8px', color: '#9ca3af' }} />
                      <p>No website orders found matching the filter criteria.</p>
                      <button className={styles.syncBtn} onClick={handleSyncFromHalte} style={{ marginTop: '8px' }}>
                        Sync Now from Halte.in
                      </button>
                    </div>
                  </td>
                </tr>
              ) : (
                orders.map((ord) => {
                  const stateLower = (ord.order_state || '').toLowerCase();
                  const isPaid = stateLower === 'paid' || stateLower === 'shipped' || stateLower === 'delivered';
                  const isDeducted = ord.inventory_status === 'DEDUCTED';
                  const isSkipped = ord.inventory_status === 'SKIPPED';

                  return (
                    <tr key={ord.order_id}>
                      <td>
                        <span
                          className={styles.orderId}
                          onClick={() => setSelectedOrder(ord)}
                          title="Click to view order details"
                        >
                          #{ord.order_id}
                        </span>
                      </td>

                      <td style={{ fontSize: '13px', color: '#4b5563', whiteSpace: 'nowrap' }}>
                        {formatDate(ord.order_time)}
                      </td>

                      <td>
                        <div className={styles.customerInfo}>
                          <span className={styles.customerName}>{ord.customer_name || 'Walk-in Customer'}</span>
                          <span className={styles.customerMeta}>{ord.customer_phone || ord.customer_email || '-'}</span>
                        </div>
                      </td>

                      <td>
                        <div className={styles.customerMeta}>
                          {ord.ship_city ? `${ord.ship_city}, ${ord.ship_state || ''}` : '-'}
                          {ord.ship_postal_code && ` (${ord.ship_postal_code})`}
                        </div>
                      </td>

                      <td>
                        <div className={styles.itemsSummary}>
                          {ord.items?.map((item, idx) => (
                            <div key={idx} className={styles.itemLine}>
                              <span className={styles.itemSku}>{item.sku}</span>
                              <span className={styles.itemQty}>x {item.quantity}</span>
                              <span style={{ fontSize: '12px', color: '#6b7280', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                {item.product_title || ''}
                              </span>
                            </div>
                          ))}
                        </div>
                      </td>

                      <td className={styles.amount}>
                        {formatCurrency(ord.total_amount)}
                      </td>

                      <td>
                        <span className={`
                          ${styles.badge}
                          ${isPaid ? (stateLower === 'shipped' ? styles.badgeShipped : styles.badgePaid) : styles.badgeUnpaid}
                        `}>
                          {ord.order_state}
                        </span>
                      </td>

                      <td>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', alignItems: 'flex-start' }}>
                          {isDeducted ? (
                            <span className={`${styles.badge} ${styles.badgeDeducted}`} title={`Deducted at ${formatDate(ord.deducted_at)}`}>
                              <FiCheckCircle /> Deducted ({ord.deducted_warehouse_code || 'JSPL'})
                            </span>
                          ) : isSkipped ? (
                            <span className={`${styles.badge} ${styles.badgeSkipped}`}>
                              Skipped
                            </span>
                          ) : (
                            <span className={`${styles.badge} ${styles.badgePending}`}>
                              <FiAlertCircle /> Pending Deduction
                            </span>
                          )}
                          {ord.linked_invoice_number && (
                            <span style={{ fontSize: '11px', fontWeight: 600, color: '#1d4ed8' }}>
                              Bill: {ord.linked_invoice_number}
                            </span>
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
                                title="Choose warehouse, add freebies, deduct stock & generate POS bill"
                              >
                                Deduct & Bill
                              </button>
                              <button
                                className={styles.actionSkipBtn}
                                onClick={() => handleSkipOrder(ord.order_id)}
                                title="Skip inventory deduction"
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
                              title="Generate POS Tax Invoice for this website order"
                            >
                              + POS Bill
                            </button>
                          )}
                          {isPaid && (
                            <button
                              className={styles.actionViewBtn}
                              style={{ color: '#b45309', borderColor: '#fcd34d' }}
                              onClick={() => navigate(`/sales-returns?halteOrderId=${ord.order_id}`)}
                              title="Create SR Series Website Return"
                            >
                              <FiRotateCcw />
                            </button>
                          )}
                          <button
                            className={styles.actionViewBtn}
                            onClick={() => setSelectedOrder(ord)}
                            title="View Full Order Details"
                          >
                            <FiEye />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {/* Pagination */}
        {totalOrders > limit && (
          <div className={styles.pagination}>
            <div>
              Showing {((page - 1) * limit) + 1} to {Math.min(page * limit, totalOrders)} of {totalOrders} orders
            </div>
            <div className={styles.pageControls}>
              <button
                className={styles.pageBtn}
                disabled={page <= 1}
                onClick={() => setPage(p => p - 1)}
              >
                Previous
              </button>
              <span style={{ padding: '6px 12px' }}>Page {page} of {totalPages}</span>
              <button
                className={styles.pageBtn}
                disabled={page >= totalPages}
                onClick={() => setPage(p => p + 1)}
              >
                Next
              </button>
            </div>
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
                {selectedOrder.gst_no && <div><strong>GSTIN:</strong> {selectedOrder.gst_no}</div>}
                {selectedOrder.company_name && <div><strong>Company:</strong> {selectedOrder.company_name}</div>}
              </div>

              <div className={styles.modalSection}>
                <h4>Order Summary</h4>
                <div><strong>Order Date:</strong> {formatDate(selectedOrder.order_time)}</div>
                <div><strong>Status:</strong> {selectedOrder.order_state}</div>
                <div><strong>Total Amount:</strong> {formatCurrency(selectedOrder.total_amount)}</div>
                <div>
                  <strong>Inventory Status:</strong> {selectedOrder.inventory_status}
                  {selectedOrder.deducted_warehouse_code ? ` (${selectedOrder.deducted_warehouse_code})` : ''}
                </div>
                {selectedOrder.deducted_at && (
                  <div><strong>Deducted At:</strong> {formatDate(selectedOrder.deducted_at)}</div>
                )}
                {selectedOrder.linked_invoice_number && (
                  <div><strong>POS Bill:</strong> {selectedOrder.linked_invoice_number}</div>
                )}
              </div>
            </div>

            {selectedOrder.shipping_address && (
              <div className={styles.modalSection} style={{ marginBottom: '16px' }}>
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
                  <th>Quantity</th>
                  <th>Price at Purchase</th>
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

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '20px' }}>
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
                  Select Warehouse, Freebies & Create POS Bill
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

      {/* Warehouse Selection + Freebies + POS Bill Modal */}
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

            {/* 1. Required Warehouse Selection */}
            <div className={styles.modalFieldGroup}>
              <label className={styles.modalLabel}>
                Select Warehouse to Deduct From {modalMode === 'bill_only' && extraItems.length === 0 ? '(Required if adding freebies)' : '*'}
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

            {/* 2. Website Order Items + Live Warehouse Stock */}
            {modalOrder && (
              <div className={styles.modalBlock}>
                <div className={styles.modalBlockHeader}>
                  <span>Order Items ({modalOrder.items?.length || 0})</span>
                  {selectedWarehouseId && <span className={styles.hintText}>Showing live stock in selected warehouse</span>}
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

            {/* 3. Freebies / Extra Items */}
            {modalMode !== 'batch' && (
              <div className={styles.modalBlock}>
                <div className={styles.modalBlockHeader}>
                  <span><FiGift style={{ verticalAlign: '-2px', color: '#7c3aed' }} /> Add Freebie / Extra Items (e.g. Gloves, Bungee Ropes)</span>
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
                            Stock: {p.available_stock} · + Add Freebie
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
                        <th style={{ width: '80px' }}>Qty</th>
                        <th style={{ width: '115px' }}>Bill Rate (₹)</th>
                        <th>Stock</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {extraItems.map((ext, idx) => (
                        <tr key={ext.sku}>
                          <td><code>{ext.sku}</code></td>
                          <td style={{ fontSize: '12px' }}>
                            {ext.product_name}
                            {Number(ext.selling_price || 0) <= 0 && (
                              <span className={styles.freebiePill}>FREEBIE</span>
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
                              step="1"
                              className={styles.inlineNumInput}
                              value={ext.selling_price}
                              onChange={(e) => handleUpdateExtraItem(idx, { selling_price: e.target.value })}
                            />
                          </td>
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
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            )}

            {/* 4. POS Bill Configuration */}
            <div className={styles.modalBlock}>
              <label className={styles.checkboxRow}>
                <input
                  type="checkbox"
                  checked={modalMode === 'bill_only' ? true : generatePosBill}
                  disabled={modalMode === 'bill_only'}
                  onChange={(e) => setGeneratePosBill(e.target.checked)}
                />
                <span><strong>Generate Same POS Format Tax Invoice</strong> (ready to view & print from Sales / POS)</span>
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
