import React, { useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { FiEdit3, FiPlus, FiTrash2, FiDownload, FiX, FiInfo } from 'react-icons/fi';
import { amazonService } from '../../services/amazonService';
import { useNotificationStore } from '../../stores/notificationStore';
import useCompanyStore from '../../stores/useCompanyStore';
import { DataTable, TableHeader, TableRow } from '../../components/DataTable';
import Button from '../../components/forms/Button';
import { formatDate } from '../../utils/dateUtils';
import { ROUTES } from '../../constants/routes';
import styles from './Returns.module.css';

const toISODateLocal = (d) => {
    const yr = d.getFullYear();
    const mo = String(d.getMonth() + 1).padStart(2, '0');
    const dy = String(d.getDate()).padStart(2, '0');
    return `${yr}-${mo}-${dy}`;
};

const toDateInputVal = (iso) => (iso ? String(iso).slice(0, 10) : '');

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

const STATUS_BADGE_MAP = {
    Shipped: 'Received',
    Pending: 'Pending',
    Unshipped: 'InTransit',
    Cancelled: 'DEFECTIVE',
    Returned: 'InTransit',
    Refunded: 'InTransit',
};

const AmazonOrders = () => {
    const navigate = useNavigate();
    const [searchParams] = useSearchParams();
    const initialSearch = searchParams.get('search') || '';
    const initialPreset = initialSearch ? 'all' : '3d';
    const initialDates = getPresetDates(initialPreset);

    const [datePreset, setDatePreset] = useState(initialPreset);
    const [dateFrom, setDateFrom] = useState(initialDates.from);
    const [dateTo, setDateTo] = useState(initialDates.to);
    const [statusFilter, setStatusFilter] = useState('');
    const [networkFilter, setNetworkFilter] = useState('');
    const [warehouseFilter, setWarehouseFilter] = useState('');
    const [cashierBucket, setCashierBucket] = useState('ALL'); // ALL | SELLER_FLEX_CANDIDATES | NATIONAL_FC | MFN
    const [search, setSearch] = useState(initialSearch);

    const [editorMode, setEditorMode] = useState(null); // null | 'create' | 'edit'
    const [editingOrder, setEditingOrder] = useState(null);
    const [deletingOrder, setDeletingOrder] = useState(null);
    const [formData, setFormData] = useState({
        order_id: '',
        invoice_number: '',
        sku: '',
        status: 'Shipped',
        network: 'AFN',
        warehouse_id: '',
        qty: '1',
        order_date: toISODateLocal(new Date()),
        invoice_date: toISODateLocal(new Date()),
        shipment_date: toISODateLocal(new Date()),
        net_amount: '',
        gross_amount: '',
        tax_amount: '',
        party_name: '',
        state_name: '',
        hsn_code: '',
        customer_gstin: '',
        closed: true,
    });

    const { companyId } = useCompanyStore();
    const queryClient = useQueryClient();
    const addNotification = useNotificationStore((state) => state.addNotification);

    const applyPreset = (preset) => {
        setDatePreset(preset);
        if (preset === 'custom') return;
        const { from, to } = getPresetDates(preset);
        setDateFrom(from);
        setDateTo(to);
    };

    const { data, isLoading } = useQuery({
        queryKey: ['amazonOrders', companyId, statusFilter, networkFilter, warehouseFilter, search, datePreset, dateFrom, dateTo],
        queryFn: async () => {
            const params = {};
            if (statusFilter) params.status = statusFilter;
            if (networkFilter) params.network = networkFilter;
            if (warehouseFilter) params.warehouse_id = Number(warehouseFilter);
            if (search) params.search = search;
            if (datePreset !== 'all') {
                if (dateFrom) params.date_from = dateFrom;
                if (dateTo) params.date_to = dateTo;
            }
            return await amazonService.getOrders(params);
        },
        enabled: !!companyId,
    });

    const orders = data?.orders || [];
    const warehouses = data?.warehouses || [];
    const products = data?.products || [];

    const productBySku = useMemo(() => {
        const m = new Map();
        for (const p of products) {
            if (p.sku) m.set(p.sku.trim().toUpperCase(), p);
        }
        return m;
    }, [products]);

    const invalidateAfterChange = () => {
        queryClient.invalidateQueries({ queryKey: ['amazonOrders'] });
        queryClient.invalidateQueries({ queryKey: ['reports'] });
        queryClient.invalidateQueries({ queryKey: ['amazonReturns'] });
    };

    const syncMutation = useMutation({
        mutationFn: () => amazonService.syncOrdersFromHalte(),
        onSuccess: (res) => {
            const imp = res?.imported_orders ?? res?.imported ?? 0;
            const upd = res?.updated_statuses ?? res?.updated ?? 0;
            addNotification(`Amazon orders synced (${imp} imported, ${upd} updated)`, 'success');
            invalidateAfterChange();
        },
        onError: (err) => {
            addNotification(err?.response?.data?.detail || 'Failed to sync Amazon orders', 'error');
        },
    });

    const saveMutation = useMutation({
        mutationFn: async () => {
            const payload = {
                order_id: formData.order_id.trim(),
                sku: formData.sku.trim().toUpperCase(),
                warehouse_id: formData.warehouse_id ? Number(formData.warehouse_id) : null,
                network: formData.network || 'AFN',
                status: formData.status || 'Shipped',
                qty: parseInt(formData.qty || '1', 10) || 1,
                invoice_number: formData.invoice_number.trim() || null,
                order_date: formData.order_date || null,
                invoice_date: formData.invoice_date || null,
                shipment_date: formData.shipment_date || null,
                net_amount: formData.net_amount !== '' ? Number(formData.net_amount) : null,
                gross_amount: formData.gross_amount !== '' ? Number(formData.gross_amount) : null,
                tax_amount: formData.tax_amount !== '' ? Number(formData.tax_amount) : null,
                party_name: formData.party_name.trim() || null,
                state_name: formData.state_name.trim() || null,
                hsn_code: formData.hsn_code.trim() || null,
                customer_gstin: formData.customer_gstin.trim().toUpperCase() || null,
                closed: Boolean(formData.closed),
            };
            if (editorMode === 'edit' && editingOrder) {
                return await amazonService.updateOrder(editingOrder.id, payload);
            }
            return await amazonService.createOrder(payload);
        },
        onSuccess: () => {
            addNotification(
                editorMode === 'edit'
                    ? 'Order updated — all Download Centre reports updated!'
                    : 'Order added — included in Amazon Orders & all Download Centre reports!',
                'success'
            );
            setEditorMode(null);
            setEditingOrder(null);
            invalidateAfterChange();
        },
        onError: (err) => {
            addNotification(err?.response?.data?.detail || 'Failed to save Amazon order', 'error');
        },
    });

    const deleteMutation = useMutation({
        mutationFn: (allocId) => amazonService.deleteOrder(allocId),
        onSuccess: () => {
            addNotification('Order deleted from Amazon Orders & Download Centre reports', 'success');
            setDeletingOrder(null);
            invalidateAfterChange();
        },
        onError: (err) => {
            addNotification(err?.response?.data?.detail || 'Failed to delete Amazon order', 'error');
        },
    });

    const openCreateModal = () => {
        const today = toISODateLocal(new Date());
        const defaultWh = warehouses.find((w) => ['VSHB', 'BKR_CENTRAL', 'IN'].includes((w.code || '').toUpperCase())) || warehouses[0];
        setEditingOrder(null);
        setFormData({
            order_id: '',
            invoice_number: '',
            sku: '',
            status: 'Shipped',
            network: 'AFN',
            warehouse_id: defaultWh ? String(defaultWh.id) : '',
            qty: '1',
            order_date: today,
            invoice_date: today,
            shipment_date: today,
            net_amount: '',
            gross_amount: '',
            tax_amount: '',
            party_name: '',
            state_name: '',
            hsn_code: '',
            customer_gstin: '',
            closed: true,
        });
        setEditorMode('create');
    };

    const openEditModal = (ord) => {
        setEditingOrder(ord);
        setFormData({
            order_id: ord.order_id || '',
            invoice_number: ord.invoice_number || '',
            sku: ord.sku || '',
            status: ord.status || 'Shipped',
            network: ord.network || 'AFN',
            warehouse_id: ord.warehouse_id ? String(ord.warehouse_id) : '',
            qty: String(ord.qty ?? 1),
            order_date: toDateInputVal(ord.order_date),
            invoice_date: toDateInputVal(ord.invoice_date),
            shipment_date: toDateInputVal(ord.shipment_date),
            net_amount: ord.net_amount !== null && ord.net_amount !== undefined ? String(Math.abs(ord.net_amount)) : '',
            gross_amount: ord.gross_amount !== null && ord.gross_amount !== undefined ? String(Math.abs(ord.gross_amount)) : '',
            tax_amount: ord.tax_amount !== null && ord.tax_amount !== undefined ? String(Math.abs(ord.tax_amount)) : '',
            party_name: ord.party_name || '',
            state_name: ord.state_name || '',
            hsn_code: ord.hsn_code || '',
            customer_gstin: ord.customer_gstin || '',
            closed: ord.closed ?? true,
        });
        setEditorMode('edit');
    };

    const handleSkuChange = (nextSku) => {
        const matched = productBySku.get(nextSku.trim().toUpperCase());
        setFormData((prev) => ({
            ...prev,
            sku: nextSku,
            hsn_code: matched?.hsn ? matched.hsn : prev.hsn_code,
        }));
    };

    const handleNetChange = (nextNetStr) => {
        const matched = productBySku.get((formData.sku || '').trim().toUpperCase());
        const gstRate = matched?.gst_rate ?? 18.0;
        const nVal = parseFloat(nextNetStr);
        if (!Number.isNaN(nVal) && nextNetStr.trim() !== '') {
            const gVal = gstRate > 0 ? +(nVal / (1 + gstRate / 100)).toFixed(2) : +nVal.toFixed(2);
            const tVal = +(nVal - gVal).toFixed(2);
            setFormData((prev) => ({
                ...prev,
                net_amount: nextNetStr,
                gross_amount: String(gVal),
                tax_amount: String(tVal),
            }));
        } else {
            setFormData((prev) => ({
                ...prev,
                net_amount: nextNetStr,
                gross_amount: '',
                tax_amount: '',
            }));
        }
    };

    const getOrderBucket = (ord) => {
        const net = ord.network || 'AFN';
        if (net === 'MFN') return 'MFN';
        const stLower = String(ord.status || '').toLowerCase();
        const wh = (ord.warehouse_code || '').toUpperCase();
        const inv = (ord.invoice_number || '').toUpperCase();
        const isPendingAfn = (stLower === 'pending' || stLower === 'unshipped') && !inv.startsWith('VSHB-') && (!wh || wh === 'VSHB');
        if (isPendingAfn) {
            const code = ord.fulfillment_hint?.code;
            if (code === 'NATIONAL_FC_ONLY' || code === 'LIKELY_NATIONAL_FC') return 'NATIONAL_FC';
            return 'SELLER_FLEX_CANDIDATES';
        }
        if (wh === 'VSHB' || inv.startsWith('VSHB-')) return 'SELLER_FLEX_CANDIDATES';
        return 'NATIONAL_FC';
    };

    const bucketCounts = useMemo(() => {
        const c = { ALL: orders.length, SELLER_FLEX_CANDIDATES: 0, NATIONAL_FC: 0, MFN: 0 };
        for (const ord of orders) {
            const b = getOrderBucket(ord);
            c[b] = (c[b] || 0) + 1;
        }
        return c;
    }, [orders]);

    const visibleOrders = useMemo(() => {
        if (cashierBucket === 'ALL') return orders;
        return orders.filter((ord) => getOrderBucket(ord) === cashierBucket);
    }, [orders, cashierBucket]);

    const dailyGroups = useMemo(() => {
        const groups = new Map();
        for (const ord of visibleOrders) {
            const rawDt = ord.effective_date || ord.order_date || ord.shipment_date || ord.invoice_date;
            const dayKey = rawDt ? String(rawDt).slice(0, 10) : 'Unknown';
            if (!groups.has(dayKey)) groups.set(dayKey, []);
            groups.get(dayKey).push(ord);
        }
        return Array.from(groups.entries())
            .sort((a, b) => {
                if (a[0] === 'Unknown') return 1;
                if (b[0] === 'Unknown') return -1;
                return b[0].localeCompare(a[0]);
            })
            .map(([dayKey, items]) => {
                const totalQty = items.reduce((s, r) => s + (Number(r.qty) || 0), 0);
                const totalAmt = items.reduce(
                    (s, r) => s + (String(r.status).toLowerCase() === 'cancelled' ? 0 : (Number(r.net_amount) || 0)),
                    0
                );
                const shippedCount = items.filter((r) => String(r.status).toLowerCase() === 'shipped').length;
                const pendingCount = items.filter((r) => ['pending', 'unshipped'].includes(String(r.status).toLowerCase())).length;
                const cancelledCount = items.filter((r) => String(r.status).toLowerCase() === 'cancelled').length;
                return { dayKey, items, totalQty, totalAmt, shippedCount, pendingCount, cancelledCount };
            });
    }, [visibleOrders]);

    const summaryStats = useMemo(() => {
        const qty = visibleOrders.reduce((s, r) => s + (Number(r.qty) || 0), 0);
        const amt = visibleOrders.reduce(
            (s, r) => s + (String(r.status).toLowerCase() === 'cancelled' ? 0 : (Number(r.net_amount) || 0)),
            0
        );
        return { qty, amt };
    }, [visibleOrders]);

    const columns = [
        {
            key: 'order_id',
            label: 'Amazon Order ID',
            render: (val) => val ? <strong style={{ fontFamily: 'monospace', color: '#0f172a' }}>{val}</strong> : '-',
        },
        {
            key: 'invoice_number',
            label: 'Invoice No.',
            render: (val) => val
                ? <strong>{val}</strong>
                : <span style={{ color: '#b45309', background: '#fef3c7', padding: '2px 7px', borderRadius: '4px', fontSize: '11px', fontWeight: 600 }}>Pending MTR</span>,
        },
        { key: 'sku', label: 'SKU' },
        { key: 'product_name', label: 'Product Name' },
        { key: 'qty', label: 'Qty' },
        {
            key: 'net_amount',
            label: 'Amount',
            render: (val, ord) => (
                String(ord.status).toLowerCase() === 'cancelled'
                    ? <span style={{ color: '#94a3b8' }}>₹0.00</span>
                    : (val !== null && val !== undefined ? <strong>₹{Number(val).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</strong> : '-')
            ),
        },
        {
            key: 'warehouse_code',
            label: 'Channel / FC',
            render: (val, ord) => {
                const net = ord.network || 'AFN';
                const stLower = String(ord.status || '').toLowerCase();
                const hasVshbInv = String(ord.invoice_number || '').toUpperCase().startsWith('VSHB-');
                const isPendingAfn = net === 'AFN' && (stLower === 'pending' || stLower === 'unshipped') && !hasVshbInv && (!val || val === 'VSHB');
                if (isPendingAfn) {
                    const hint = ord.fulfillment_hint;
                    const pillClass = hint?.code === 'SELLER_FLEX_ONLY'
                        ? styles.hintSellerFlex
                        : (hint?.code === 'NATIONAL_FC_ONLY' || hint?.code === 'LIKELY_NATIONAL_FC')
                            ? styles.hintNationalFc
                            : styles.hintUncertain;
                    return (
                        <div>
                            <div style={{ marginBottom: '3px' }}>
                                <span className={`${styles.hintPill} ${pillClass}`}>
                                    {hint?.label || 'AFN · FC Pending'}
                                </span>
                            </div>
                            <div style={{ fontSize: '11px', color: '#64748b' }}>
                                {hint?.detail || 'Seller Flex or National FBA FC (updated on ship)'}
                            </div>
                        </div>
                    );
                }
                const fcLabel = val === 'VSHB' ? 'VSHB (Seller Flex)' : (val === 'IN' ? 'IN (Easy Ship)' : val);
                return (
                    <div>
                        <strong>{net}</strong>{fcLabel ? ` · ${fcLabel}` : ''}
                    </div>
                );
            },
        },
        {
            key: 'state_name',
            label: 'Buyer / State',
            render: (val, ord) => (
                <div>
                    {ord.party_name ? <div style={{ fontWeight: 500 }}>{ord.party_name}</div> : null}
                    <div style={{ fontSize: '12px', color: '#64748b' }}>
                        {val || '-'}{ord.customer_gstin ? ` · ${ord.customer_gstin}` : ''}
                    </div>
                </div>
            ),
        },
        {
            key: 'status',
            label: 'Status',
            render: (val) => (
                <span className={`${styles.badge} ${styles[STATUS_BADGE_MAP[val] || 'Pending']}`}>
                    {val || 'Unknown'}
                </span>
            ),
        },
        {
            key: 'effective_date',
            label: 'Order Date',
            render: (val, ord) => {
                const primary = ord.order_date || val || ord.shipment_date;
                const showShip = ord.shipment_date && ord.order_date && String(ord.shipment_date).slice(0, 10) !== String(ord.order_date).slice(0, 10);
                return (
                    <div>
                        <div style={{ fontWeight: 600 }}>{formatDate(primary)}</div>
                        {showShip && (
                            <div style={{ fontSize: '11px', color: '#64748b' }}>
                                Shipped: {formatDate(ord.shipment_date)}
                            </div>
                        )}
                    </div>
                );
            },
        },
        {
            key: 'actions',
            label: 'Actions',
            render: (_, ord) => (
                <div className={styles.actionGroup}>
                    <button
                        type="button"
                        onClick={() => openEditModal(ord)}
                        title="Edit order / report fields"
                        className={styles.editActionBtn}
                    >
                        <FiEdit3 /> Edit
                    </button>
                    <button
                        type="button"
                        onClick={() => setDeletingOrder(ord)}
                        title="Delete order from Orders & Reports"
                        className={styles.deleteActionBtn}
                    >
                        <FiTrash2 />
                    </button>
                </div>
            ),
        },
    ];

    return (
        <div className={styles.container}>
            <div className={styles.header}>
                <div>
                    <h2>Amazon Daily Orders</h2>
                    <p className={styles.subtitle}>
                        View Amazon orders day-by-day (latest on top), or Add / Edit / Delete order &amp; invoice fields — every change updates Sales, MTR &amp; Return reports automatically.
                    </p>
                </div>
                <div className={styles.actions}>
                    <div className={styles.syncStatus}>
                        <span>Latest Order: {data?.latest_order_date ? new Date(data.latest_order_date).toLocaleString('en-IN') : 'None'}</span>
                    </div>
                    <Button variant="secondary" onClick={() => navigate(ROUTES.DOWNLOAD_CENTRE)}>
                        <FiDownload style={{ marginRight: 5 }} /> Reports
                    </Button>
                    <Button variant="secondary" onClick={openCreateModal}>
                        <FiPlus style={{ marginRight: 5 }} /> Add Order
                    </Button>
                    <Button
                        variant="primary"
                        onClick={() => syncMutation.mutate()}
                        isLoading={syncMutation.isPending}
                    >
                        Sync Latest Orders
                    </Button>
                </div>
            </div>

            <div className={styles.infoNoteBanner}>
                <FiInfo style={{ fontSize: '1.15rem', flexShrink: 0, marginTop: '2px', color: '#2563eb' }} />
                <div>
                    <strong>Order Source Note (For Cashiers):</strong> This page shows <strong>all Amazon.in orders — Seller Flex (VSHB) + National Amazon FCs (BOM5, BLR8, PNQ3, MAA4, etc.) + Easy Ship (MFN) combined</strong> — not Seller Flex alone.
                    While an <strong>AFN</strong> order is still <strong>Pending</strong>, Amazon does not disclose whether Seller Flex or a National FBA FC will fulfill it until shipment, so it shows <em>AFN · FC Pending</em> rather than locking to Seller Flex.
                </div>
            </div>

            <div className={styles.dateToolbar}>
                <div className={styles.presetGroup}>
                    {[
                        { id: '1d', label: '1 Day (Today)' },
                        { id: '3d', label: 'Last 3 Days' },
                        { id: '7d', label: 'Last 7 Days' },
                        { id: '30d', label: 'Last 30 Days' },
                        { id: 'custom', label: 'Custom Interval' },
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
                        <label>
                            <span>From</span>
                            <input
                                type="date"
                                value={dateFrom}
                                onChange={(e) => {
                                    setDatePreset('custom');
                                    setDateFrom(e.target.value);
                                }}
                                className={styles.dateInput}
                            />
                        </label>
                        <label>
                            <span>To</span>
                            <input
                                type="date"
                                value={dateTo}
                                onChange={(e) => {
                                    setDatePreset('custom');
                                    setDateTo(e.target.value);
                                }}
                                className={styles.dateInput}
                            />
                        </label>
                    </div>
                )}

                <div className={styles.intervalSummary}>
                    <strong>{visibleOrders.length}</strong> orders · <strong>{summaryStats.qty}</strong> qty ·{' '}
                    <strong>₹{summaryStats.amt.toLocaleString('en-IN', { maximumFractionDigits: 0 })}</strong> ·{' '}
                    <strong>{dailyGroups.length}</strong> day(s)
                </div>
            </div>

            <div className={styles.viewTabBar}>
                {[
                    { id: 'ALL', label: 'All Amazon Orders' },
                    { id: 'SELLER_FLEX_CANDIDATES', label: 'Seller Flex (VSHB / Possible)' },
                    { id: 'NATIONAL_FC', label: 'National FBA FCs (Not in Seller Flex)' },
                    { id: 'MFN', label: 'Easy Ship / MFN' },
                ].map((tab) => (
                    <button
                        key={tab.id}
                        type="button"
                        onClick={() => setCashierBucket(tab.id)}
                        className={`${styles.viewTab} ${cashierBucket === tab.id ? styles.viewTabActive : ''}`}
                    >
                        <span>{tab.label}</span>
                        <span className={styles.viewTabCount}>{bucketCounts[tab.id] ?? 0}</span>
                    </button>
                ))}
            </div>

            <div className={styles.filters}>
                <input
                    type="text"
                    placeholder="Search Order ID, Invoice No, SKU, Buyer, or State..."
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    className={styles.searchInput}
                    autoFocus
                />
                <select
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value)}
                    className={styles.selectInput}
                >
                    <option value="">All Order Statuses</option>
                    <option value="Shipped">Shipped</option>
                    <option value="Pending">Pending</option>
                    <option value="Unshipped">Unshipped</option>
                    <option value="Cancelled">Cancelled</option>
                    <option value="Returned">Returned</option>
                </select>
                <select
                    value={networkFilter}
                    onChange={(e) => setNetworkFilter(e.target.value)}
                    className={styles.selectInput}
                >
                    <option value="">All Channels (AFN + MFN)</option>
                    <option value="AFN">Amazon FBA (AFN)</option>
                    <option value="MFN">Self Ship / Easy Ship (MFN)</option>
                </select>
                <select
                    value={warehouseFilter}
                    onChange={(e) => setWarehouseFilter(e.target.value)}
                    className={styles.selectInput}
                >
                    <option value="">All Warehouses / FCs</option>
                    {warehouses.map((w) => (
                        <option key={w.id} value={w.id}>
                            {w.code} — {w.name}
                        </option>
                    ))}
                </select>
            </div>

            {isLoading ? (
                <div className={styles.loading}>Loading Amazon orders...</div>
            ) : dailyGroups.length === 0 ? (
                <div className={styles.emptyBox}>
                    <p style={{ margin: '0 0 12px 0' }}>
                        No Amazon orders found{datePreset !== 'all' && dateFrom && dateTo ? ` between ${dateFrom} and ${dateTo}` : ''}.
                    </p>
                    <div style={{ display: 'flex', gap: '8px', justifyContent: 'center', flexWrap: 'wrap' }}>
                        {datePreset !== '7d' && (
                            <Button variant="secondary" onClick={() => applyPreset('7d')}>Show Last 7 Days</Button>
                        )}
                        {datePreset !== '30d' && (
                            <Button variant="secondary" onClick={() => applyPreset('30d')}>Show Last 30 Days</Button>
                        )}
                        {datePreset !== 'all' && (
                            <Button variant="primary" onClick={() => applyPreset('all')}>Show All Dates</Button>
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
                                    <span className={styles.dayChip}>₹{group.totalAmt.toLocaleString('en-IN', { maximumFractionDigits: 0 })}</span>
                                    {group.shippedCount > 0 && (
                                        <span className={`${styles.dayChip} ${styles.dayChipOk}`}>
                                            {group.shippedCount} Shipped
                                        </span>
                                    )}
                                    {group.pendingCount > 0 && (
                                        <span className={`${styles.dayChip} ${styles.dayChipWarn}`}>
                                            {group.pendingCount} Pending/Unshipped
                                        </span>
                                    )}
                                    {group.cancelledCount > 0 && (
                                        <span className={styles.dayChip}>
                                            {group.cancelledCount} Cancelled
                                        </span>
                                    )}
                                </div>
                            </div>
                            <DataTable>
                                <TableHeader columns={columns} />
                                <tbody>
                                    {group.items.map((ord) => (
                                        <TableRow key={ord.id} row={ord} columns={columns} />
                                    ))}
                                </tbody>
                            </DataTable>
                        </div>
                    ))}
                </div>
            )}

            {editorMode && (
                <div className={styles.modalOverlay} onClick={(e) => { if (e.target === e.currentTarget) setEditorMode(null); }}>
                    <div className={styles.orderModal}>
                        <div className={styles.orderModalHeader}>
                            <h3>{editorMode === 'edit' ? `Edit Amazon Order · ${editingOrder?.order_id}` : 'Add New Amazon Order'}</h3>
                            <button type="button" className={styles.orderModalCloseBtn} onClick={() => setEditorMode(null)} aria-label="Close modal">
                                <FiX />
                            </button>
                        </div>
                        <form
                            onSubmit={(e) => {
                                e.preventDefault();
                                saveMutation.mutate();
                            }}
                            style={{ display: 'flex', flexDirection: 'column', overflow: 'hidden' }}
                        >
                            <div className={styles.orderModalBody}>
                                <div className={styles.orderSection}>
                                    <p className={styles.orderSectionTitle}>Order &amp; Product Details</p>
                                    <div className={styles.orderGrid2}>
                                        <div className={styles.orderField}>
                                            <label>Amazon Order ID *</label>
                                            <input
                                                type="text"
                                                required
                                                placeholder="e.g. 402-1234567-8901234"
                                                className={styles.orderInput}
                                                value={formData.order_id}
                                                onChange={(e) => setFormData({ ...formData, order_id: e.target.value })}
                                            />
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>Invoice No. (for GST Reports)</label>
                                            <input
                                                type="text"
                                                placeholder="e.g. VSHB-1600 or IN-650"
                                                className={styles.orderInput}
                                                value={formData.invoice_number}
                                                onChange={(e) => setFormData({ ...formData, invoice_number: e.target.value })}
                                            />
                                        </div>
                                    </div>

                                    <div className={styles.orderGridSku}>
                                        <div className={styles.orderField}>
                                            <label>SKU *</label>
                                            <input
                                                type="text"
                                                required
                                                list="amazon-order-skus"
                                                placeholder="Type or pick SKU..."
                                                className={styles.orderInput}
                                                value={formData.sku}
                                                onChange={(e) => handleSkuChange(e.target.value)}
                                            />
                                            <datalist id="amazon-order-skus">
                                                {products.map((p) => (
                                                    <option key={p.sku} value={p.sku}>{p.name}</option>
                                                ))}
                                            </datalist>
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>Qty *</label>
                                            <input
                                                type="number"
                                                min="0"
                                                required
                                                className={styles.orderInput}
                                                value={formData.qty}
                                                onChange={(e) => setFormData({ ...formData, qty: e.target.value })}
                                            />
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>HSN Code</label>
                                            <input
                                                type="text"
                                                placeholder="e.g. 84248200"
                                                className={styles.orderInput}
                                                value={formData.hsn_code}
                                                onChange={(e) => setFormData({ ...formData, hsn_code: e.target.value })}
                                            />
                                        </div>
                                    </div>

                                    <div className={styles.orderGrid3}>
                                        <div className={styles.orderField}>
                                            <label>Status</label>
                                            <select
                                                className={styles.orderInput}
                                                value={formData.status}
                                                onChange={(e) => setFormData({ ...formData, status: e.target.value })}
                                            >
                                                <option value="Shipped">Shipped</option>
                                                <option value="Pending">Pending</option>
                                                <option value="Unshipped">Unshipped</option>
                                                <option value="Cancelled">Cancelled</option>
                                                <option value="Returned">Returned</option>
                                            </select>
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>Channel</label>
                                            <select
                                                className={styles.orderInput}
                                                value={formData.network}
                                                onChange={(e) => setFormData({ ...formData, network: e.target.value })}
                                            >
                                                <option value="AFN">AFN (Amazon FBA / Seller Flex)</option>
                                                <option value="MFN">MFN (Self / Easy Ship)</option>
                                            </select>
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>Warehouse / FC</label>
                                            <select
                                                className={styles.orderInput}
                                                value={formData.warehouse_id}
                                                onChange={(e) => setFormData({ ...formData, warehouse_id: e.target.value })}
                                            >
                                                <option value="">Select Warehouse...</option>
                                                {warehouses.map((w) => (
                                                    <option key={w.id} value={w.id}>{w.code} — {w.name}</option>
                                                ))}
                                            </select>
                                        </div>
                                    </div>
                                </div>

                                <div className={styles.orderSection}>
                                    <p className={styles.orderSectionTitle}>Dates &amp; Tax Amounts</p>
                                    <div className={styles.orderGrid3}>
                                        <div className={styles.orderField}>
                                            <label>Order Date</label>
                                            <input
                                                type="date"
                                                className={styles.orderInput}
                                                value={formData.order_date}
                                                onChange={(e) => setFormData({ ...formData, order_date: e.target.value })}
                                            />
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>Invoice Date</label>
                                            <input
                                                type="date"
                                                className={styles.orderInput}
                                                value={formData.invoice_date}
                                                onChange={(e) => setFormData({ ...formData, invoice_date: e.target.value })}
                                            />
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>Shipment Date (Report Date)</label>
                                            <input
                                                type="date"
                                                className={styles.orderInput}
                                                value={formData.shipment_date}
                                                onChange={(e) => setFormData({ ...formData, shipment_date: e.target.value })}
                                            />
                                        </div>
                                    </div>

                                    <div className={styles.orderGrid3}>
                                        <div className={styles.orderField}>
                                            <label>Net / Invoice Amt (₹)</label>
                                            <input
                                                type="number"
                                                step="0.01"
                                                placeholder="Auto-splits Gross & Tax"
                                                className={styles.orderInput}
                                                value={formData.net_amount}
                                                onChange={(e) => handleNetChange(e.target.value)}
                                            />
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>Taxable Gross (₹)</label>
                                            <input
                                                type="number"
                                                step="0.01"
                                                className={styles.orderInput}
                                                value={formData.gross_amount}
                                                onChange={(e) => setFormData({ ...formData, gross_amount: e.target.value })}
                                            />
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>Total Tax (₹)</label>
                                            <input
                                                type="number"
                                                step="0.01"
                                                className={styles.orderInput}
                                                value={formData.tax_amount}
                                                onChange={(e) => setFormData({ ...formData, tax_amount: e.target.value })}
                                            />
                                        </div>
                                    </div>
                                </div>

                                <div className={styles.orderSection}>
                                    <p className={styles.orderSectionTitle}>Buyer / GST Details</p>
                                    <div className={styles.orderGrid3}>
                                        <div className={styles.orderField}>
                                            <label>Buyer / Party Name</label>
                                            <input
                                                type="text"
                                                placeholder="Optional B2C / Party B2B"
                                                className={styles.orderInput}
                                                value={formData.party_name}
                                                onChange={(e) => setFormData({ ...formData, party_name: e.target.value })}
                                            />
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>Ship-To State</label>
                                            <input
                                                type="text"
                                                placeholder="e.g. Maharashtra"
                                                className={styles.orderInput}
                                                value={formData.state_name}
                                                onChange={(e) => setFormData({ ...formData, state_name: e.target.value })}
                                            />
                                        </div>
                                        <div className={styles.orderField}>
                                            <label>Buyer GSTIN (B2B)</label>
                                            <input
                                                type="text"
                                                placeholder="Optional 15-char GSTIN"
                                                className={styles.orderInput}
                                                value={formData.customer_gstin}
                                                onChange={(e) => setFormData({ ...formData, customer_gstin: e.target.value })}
                                            />
                                        </div>
                                    </div>
                                </div>

                                <label className={styles.orderLockToggle}>
                                    <input
                                        type="checkbox"
                                        checked={formData.closed}
                                        onChange={(e) => setFormData({ ...formData, closed: e.target.checked })}
                                    />
                                    Lock from live sync overwrites (recommended for manual edits &amp; invoiced rows)
                                </label>
                            </div>

                            <div className={styles.orderModalFooter}>
                                <Button type="button" variant="secondary" onClick={() => setEditorMode(null)}>
                                    Cancel
                                </Button>
                                <Button type="submit" variant="primary" isLoading={saveMutation.isPending}>
                                    {editorMode === 'edit' ? 'Save Changes to Reports' : 'Add Order to Reports'}
                                </Button>
                            </div>
                        </form>
                    </div>
                </div>
            )}

            {deletingOrder && (
                <div className={styles.modalOverlay}>
                    <div className={styles.modal} style={{ maxWidth: '440px', width: '95%' }}>
                        <h3>Delete Amazon Order Row?</h3>
                        <p style={{ fontSize: '13.5px', color: '#475569' }}>
                            This will permanently delete <strong>{deletingOrder.order_id}</strong> ({deletingOrder.sku}
                            {deletingOrder.invoice_number ? ` · ${deletingOrder.invoice_number}` : ''}) from Amazon Orders and all future generated reports (Sales, 86-Col MTR, Returns).
                        </p>
                        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px', marginTop: '14px' }}>
                            <Button type="button" variant="secondary" onClick={() => setDeletingOrder(null)}>
                                Cancel
                            </Button>
                            <Button
                                type="button"
                                variant="danger"
                                isLoading={deleteMutation.isPending}
                                onClick={() => deleteMutation.mutate(deletingOrder.id)}
                            >
                                Delete Order
                            </Button>
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
};

export default AmazonOrders;
