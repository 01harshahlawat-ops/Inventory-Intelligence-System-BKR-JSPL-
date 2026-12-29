import React, { useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { amazonService } from '../../services/amazonService';
import { useNotificationStore } from '../../stores/notificationStore';
import useCompanyStore from '../../stores/useCompanyStore';
import { DataTable, TableHeader, TableRow } from '../../components/DataTable';
import Button from '../../components/forms/Button';
import { formatDate } from '../../utils/dateUtils';
import styles from './Returns.module.css';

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

const STATUS_BADGE_MAP = {
    Shipped: 'Received',
    Pending: 'Pending',
    Unshipped: 'InTransit',
    Cancelled: 'DEFECTIVE',
    Returned: 'InTransit',
    Refunded: 'InTransit',
};

const AmazonOrders = () => {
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
    const [search, setSearch] = useState(initialSearch);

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

    const syncMutation = useMutation({
        mutationFn: () => amazonService.syncOrdersFromHalte(),
        onSuccess: (res) => {
            const imp = res?.imported_orders ?? res?.imported ?? 0;
            const upd = res?.updated_statuses ?? res?.updated ?? 0;
            addNotification(`Amazon orders synced (${imp} imported, ${upd} updated)`, 'success');
            queryClient.invalidateQueries({ queryKey: ['amazonOrders'] });
        },
        onError: (err) => {
            addNotification(err?.response?.data?.detail || 'Failed to sync Amazon orders', 'error');
        },
    });

    const dailyGroups = useMemo(() => {
        const groups = new Map();
        for (const ord of orders) {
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
    }, [orders]);

    const summaryStats = useMemo(() => {
        const qty = orders.reduce((s, r) => s + (Number(r.qty) || 0), 0);
        const amt = orders.reduce(
            (s, r) => s + (String(r.status).toLowerCase() === 'cancelled' ? 0 : (Number(r.net_amount) || 0)),
            0
        );
        return { qty, amt };
    }, [orders]);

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
            render: (val, ord) => (
                <span>
                    <strong>{ord.network || 'AFN'}</strong>{val ? ` · ${val}` : ''}
                </span>
            ),
        },
        {
            key: 'state_name',
            label: 'Buyer / State',
            render: (val, ord) => (
                <div>
                    {ord.party_name ? <div style={{ fontWeight: 500 }}>{ord.party_name}</div> : null}
                    <div style={{ fontSize: '12px', color: '#64748b' }}>{val || '-'}</div>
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
    ];

    return (
        <div className={styles.container}>
            <div className={styles.header}>
                <div>
                    <h2>Amazon Daily Orders</h2>
                    <p className={styles.subtitle}>
                        Track Amazon orders day-by-day (latest on top), filter by interval, and check invoice/shipment sync status.
                    </p>
                </div>
                <div className={styles.actions}>
                    <div className={styles.syncStatus}>
                        <span>Latest Order: {data?.latest_order_date ? new Date(data.latest_order_date).toLocaleString('en-IN') : 'None'}</span>
                    </div>
                    <Button
                        variant="primary"
                        onClick={() => syncMutation.mutate()}
                        isLoading={syncMutation.isPending}
                    >
                        Sync Latest Orders
                    </Button>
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
                    <strong>{orders.length}</strong> orders · <strong>{summaryStats.qty}</strong> qty ·{' '}
                    <strong>₹{summaryStats.amt.toLocaleString('en-IN', { maximumFractionDigits: 0 })}</strong> ·{' '}
                    <strong>{dailyGroups.length}</strong> day(s)
                </div>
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
        </div>
    );
};

export default AmazonOrders;
