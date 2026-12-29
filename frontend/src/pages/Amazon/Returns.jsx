import React, { useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { amazonReturnsService } from '../../services/amazonReturnsService';
import { salesReturnsService } from '../../services/salesReturns';
import { warehouseService } from '../../services/warehouse';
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

const AmazonReturns = () => {
    const [searchParams] = useSearchParams();
    const initialSearch = searchParams.get('search') || '';
    const initialPreset = initialSearch ? 'all' : '3d';
    const initialDates = getPresetDates(initialPreset);
    const [datePreset, setDatePreset] = useState(initialPreset);
    const [dateFrom, setDateFrom] = useState(initialDates.from);
    const [dateTo, setDateTo] = useState(initialDates.to);
    const [statusFilter, setStatusFilter] = useState('');
    const [verificationFilter, setVerificationFilter] = useState('ALL');
    const [seriesFilter, setSeriesFilter] = useState('ALL');
    const [search, setSearch] = useState(initialSearch);
    const [inspectingReturn, setInspectingReturn] = useState(null);
    const [inspectionDecision, setInspectionDecision] = useState('RESTOCK');
    const [selectedWarehouseId, setSelectedWarehouseId] = useState('');
    const [inspectionNotes, setInspectionNotes] = useState('');
    const [customReturnNumber, setCustomReturnNumber] = useState('');
    const [suggestedReturnNumber, setSuggestedReturnNumber] = useState('');
    
    const { companyId } = useCompanyStore();
    const queryClient = useQueryClient();
    const addNotification = useNotificationStore(state => state.addNotification);

    const applyPreset = (preset) => {
        setDatePreset(preset);
        if (preset === 'custom') return;
        const { from, to } = getPresetDates(preset);
        setDateFrom(from);
        setDateTo(to);
    };

    // Fetch active warehouses
    const { data: warehouses = [] } = useQuery({
        queryKey: ['warehouses', companyId],
        queryFn: async () => {
            const data = await warehouseService.getWarehouses();
            return Array.isArray(data) ? data : (data?.items || []);
        }
    });

    const { data: returns = [], isLoading } = useQuery({
        queryKey: ['amazonReturns', companyId, statusFilter, verificationFilter, seriesFilter, search, datePreset, dateFrom, dateTo],
        queryFn: async () => {
            const params = {};
            if (statusFilter) params.status = statusFilter;
            if (verificationFilter && verificationFilter !== 'ALL') {
                params.inspection_status = verificationFilter;
            }
            if (seriesFilter && seriesFilter !== 'ALL') {
                params.series_filter = seriesFilter;
            }
            if (search) params.search = search;
            if (datePreset !== 'all') {
                if (dateFrom) params.date_from = dateFrom;
                if (dateTo) params.date_to = dateTo;
            }
            const data = await amazonReturnsService.getReturns(params);
            return data;
        }
    });

    const dailyGroups = useMemo(() => {
        const groups = new Map();
        for (const ret of returns) {
            const rawDt = ret.effective_date || ret.received_at || ret.requested_at || ret.created_at;
            const dayKey = rawDt ? String(rawDt).slice(0, 10) : 'Unknown';
            if (!groups.has(dayKey)) {
                groups.set(dayKey, []);
            }
            groups.get(dayKey).push(ret);
        }
        return Array.from(groups.entries())
            .sort((a, b) => {
                if (a[0] === 'Unknown') return 1;
                if (b[0] === 'Unknown') return -1;
                return b[0].localeCompare(a[0]);
            })
            .map(([dayKey, items]) => {
                const totalQty = items.reduce((sum, r) => sum + (Number(r.quantity) || 0), 0);
                const pendingCount = items.filter((r) => !r.inspection_status).length;
                const verifiedCount = items.length - pendingCount;
                return { dayKey, items, totalQty, pendingCount, verifiedCount };
            });
    }, [returns]);

    const totalQtySelected = useMemo(
        () => returns.reduce((sum, r) => sum + (Number(r.quantity) || 0), 0),
        [returns]
    );

    const { data: syncStatus } = useQuery({
        queryKey: ['amazonReturnsSyncStatus', companyId],
        queryFn: async () => {
            const data = await amazonReturnsService.getSyncStatus();
            return data;
        },
        refetchInterval: (query) => (query?.state?.data?.status === 'Running' ? 15000 : 120000),
        refetchIntervalInBackground: false
    });

    const manualSyncMutation = useMutation({
        mutationFn: async () => {
            const data = await amazonReturnsService.triggerSync();
            return data;
        },
        onSuccess: () => {
            addNotification('Amazon Returns sync completed successfully', 'success');
            queryClient.invalidateQueries(['amazonReturns']);
            queryClient.invalidateQueries(['amazonReturnsSyncStatus']);
        },
        onError: (err) => {
            addNotification(err.response?.data?.detail || 'Failed to sync Amazon returns', 'error');
        }
    });

    const handleSync = () => {
        manualSyncMutation.mutate();
    };

    const inspectMutation = useMutation({
        mutationFn: async ({ returnId, data }) => {
            const responseData = await amazonReturnsService.inspectReturn(returnId, data);
            return responseData;
        },
        onSuccess: (data) => {
            const retNoMsg = data?.return_number ? ` — Assigned Return No: ${data.return_number}` : '';
            addNotification(`Return successfully verified: ${data.inspection_status}${retNoMsg}`, 'success');
            setInspectingReturn(null);
            setInspectionNotes('');
            setInspectionDecision('RESTOCK');
            setCustomReturnNumber('');
            setSuggestedReturnNumber('');
            queryClient.invalidateQueries(['amazonReturns']);
            queryClient.invalidateQueries({ queryKey: ['salesReturns'] });
            queryClient.invalidateQueries({ queryKey: ['inventory'] });
            queryClient.invalidateQueries({ queryKey: ['defectiveInventory'] });
        },
        onError: (err) => {
            addNotification(err.response?.data?.detail || 'Failed to verify return', 'error');
        }
    });

    const openInspectModal = (ret) => {
        setInspectingReturn(ret);
        setInspectionDecision('RESTOCK');
        setInspectionNotes('');
        setCustomReturnNumber('');
        setSuggestedReturnNumber('');
        const activeWh = warehouses.find(w => (w.status || '').toUpperCase() === 'ACTIVE') || warehouses[0];
        if (activeWh) {
            setSelectedWarehouseId(String(activeWh.id));
        }
        salesReturnsService.getNextNumber('AMAZON')
            .then(res => {
                if (res?.formatted_next_number) {
                    setSuggestedReturnNumber(res.formatted_next_number);
                    setCustomReturnNumber(res.formatted_next_number);
                }
            })
            .catch(err => console.error('Failed to preview next GGSR return number', err));
    };

    const handleInspectSubmit = (e) => {
        e.preventDefault();
        if (!inspectingReturn) return;
        inspectMutation.mutate({
            returnId: inspectingReturn.id,
            data: {
                decision: inspectionDecision,
                warehouse_id: inspectionDecision === 'RESTOCK' && selectedWarehouseId ? Number(selectedWarehouseId) : undefined,
                notes: inspectionNotes,
                images: [],
                custom_return_number: inspectionDecision !== 'REJECTED' ? (customReturnNumber.trim() || undefined) : undefined
            }
        });
    };

    const activeWarehouses = warehouses.filter(w => !w.status || (w.status || '').toUpperCase() === 'ACTIVE');
    const selectedWarehouse = warehouses.find(w => String(w.id) === String(selectedWarehouseId));

    const columns = [
        {
            key: 'amazon_order_id',
            label: 'Amazon Order ID',
            render: (val) => val ? <strong style={{ fontFamily: 'monospace', color: '#0f172a' }}>{val}</strong> : '-'
        },
        {
            key: 'invoice_number',
            label: 'Invoice No.',
            render: (val) => val
                ? <strong>{val}</strong>
                : <span style={{ color: '#b45309', background: '#fef3c7', padding: '2px 7px', borderRadius: '4px', fontSize: '11px', fontWeight: 600 }}>Pending MTR</span>
        },
        {
            key: 'return_number',
            label: 'Return No.',
            render: (val) => val ? <strong style={{ color: '#166534' }}>{val}</strong> : <span style={{ color: '#94a3b8', fontSize: '12px' }}>Generated on confirm</span>
        },
        {
            key: 'return_series',
            label: 'Return Series',
            render: (val) => val
                ? <span className={`${styles.badge} ${styles.RESTOCKED}`}>{val}</span>
                : <span className={`${styles.badge} ${styles.Pending}`}>No Series</span>
        },
        { key: 'amazon_return_id', label: 'Return ID / LPN' },
        { key: 'sku', label: 'SKU' },
        { key: 'product_name', label: 'Product Name' },
        { key: 'quantity', label: 'Qty' },
        { key: 'return_reason', label: 'Return Reason & Remarks' },
        { 
            key: 'return_status', 
            label: 'Tracking Status', 
            render: (val) => <span className={`${styles.badge} ${styles[val?.replace(' ', '') || '']}`}>{val}</span> 
        },
        { 
            key: 'inspection_status', 
            label: 'Verification Status', 
            render: (val) => {
                if (!val) {
                    return <span className={`${styles.badge} ${styles.AwaitingVerification}`}>Awaiting Verification</span>;
                }
                return <span className={`${styles.badge} ${styles[val] || styles.Pending}`}>{val}</span>;
            }
        },
        { 
            key: 'effective_date', 
            label: 'Return Date', 
            render: (val, ret) => {
                const primary = ret.received_at || val || ret.requested_at || ret.created_at;
                const req = ret.requested_at;
                const showReq = req && ret.received_at && String(req).slice(0, 10) !== String(ret.received_at).slice(0, 10);
                return (
                    <div>
                        <div style={{ fontWeight: 600 }}>{formatDate(primary)}</div>
                        {showReq && (
                            <div style={{ fontSize: '11px', color: '#64748b' }}>
                                Req: {formatDate(req)}
                            </div>
                        )}
                    </div>
                );
            }
        },
        {
            key: 'actions',
            label: 'Actions',
            render: (_, ret) => (
                !ret.inspection_status ? (
                    <Button 
                        variant="primary" 
                        onClick={() => openInspectModal(ret)}
                        style={{ fontSize: '0.8rem', padding: '6px 12px' }}
                    >
                        Verify & Restock
                    </Button>
                ) : (
                    <div style={{ fontSize: '0.8rem', color: 'var(--text-secondary)' }}>
                        {ret.inspection_notes ? `Notes: ${ret.inspection_notes}` : 'Verified'}
                    </div>
                )
            )
        }
    ];

    return (
        <div className={styles.container}>
            <div className={styles.header}>
                <div>
                    <h2>Amazon Customer Returns</h2>
                    <p className={styles.subtitle}>Synchronize returns, inspect condition, and verify before restocking inventory.</p>
                </div>
                <div className={styles.actions}>
                    <div className={styles.syncStatus}>
                        <span>Last Sync: {syncStatus?.last_run ? new Date(syncStatus.last_run).toLocaleString() : 'Never'}</span>
                        <span className={`${styles.statusBadge} ${styles[syncStatus?.status?.toLowerCase() || 'unknown']}`}>
                            {syncStatus?.status || 'Unknown'}
                        </span>
                    </div>
                    <Button 
                        variant="primary" 
                        onClick={handleSync}
                        isLoading={manualSyncMutation.isPending}
                    >
                        Sync Amazon Returns
                    </Button>
                </div>
            </div>

            {/* Not Configured Notice for Company (e.g. BKR prior to credentials) */}
            {syncStatus && syncStatus.configured === false && (
                <div style={{
                    background: '#fffbeb', border: '1px solid #f59e0b', borderRadius: '8px',
                    padding: '12px 16px', marginBottom: '12px', color: '#92400e', fontSize: '13px'
                }}>
                    <strong>Amazon SP-API Not Connected ({syncStatus.company_code || 'Company'}):</strong>{' '}
                    Missing environment variables: {(syncStatus.missing_fields || []).join(', ')}. Once inserted in Render, Amazon returns sync activates automatically.
                </div>
            )}

            {/* Inventory Verification Guardrail Banner */}
            <div className={styles.guardrailBanner}>
                <span className={styles.guardrailIcon}>🛡️</span>
                <div>
                    <strong>Strict Inventory Guardrail:</strong>
                    <span> Amazon returns do NOT automatically revert or increment inventory. Staff must inspect and verify the return's condition before stock is restored to any warehouse.</span>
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
                    <strong>{returns.length}</strong> returns · <strong>{totalQtySelected}</strong> units · <strong>{dailyGroups.length}</strong> day(s)
                </div>
            </div>

            <div className={styles.filters}>
                <input 
                    type="text" 
                    placeholder="Search Invoice No, Order, Return ID / LPN, or SKU..." 
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    className={styles.searchInput}
                    autoFocus
                />
                <select 
                    value={seriesFilter} 
                    onChange={(e) => setSeriesFilter(e.target.value)}
                    className={styles.selectInput}
                >
                    <option value="ALL">All Amazon Returns (Incl. Pending MTR)</option>
                    <option value="GGSR">GGSR Series Only (VSHB / IN / KWZ)</option>
                    <option value="OTHER">Other FCs / Uninvoiced</option>
                </select>
                <select 
                    value={verificationFilter} 
                    onChange={(e) => setVerificationFilter(e.target.value)}
                    className={styles.selectInput}
                >
                    <option value="ALL">All Verification Statuses</option>
                    <option value="PENDING">Awaiting Verification</option>
                    <option value="RESTOCKED">Verified & Restocked</option>
                    <option value="DEFECTIVE">Verified Defective</option>
                    <option value="REJECTED">Rejected</option>
                </select>
                <select 
                    value={statusFilter} 
                    onChange={(e) => setStatusFilter(e.target.value)}
                    className={styles.selectInput}
                >
                    <option value="">All Tracking Statuses</option>
                    <option value="Received">Received</option>
                    <option value="In Transit">In Transit</option>
                </select>
            </div>

            {isLoading ? (
                <div className={styles.loading}>Loading Amazon returns...</div>
            ) : dailyGroups.length === 0 ? (
                <div className={styles.emptyBox}>
                    <p style={{ margin: '0 0 12px 0' }}>
                        No Amazon returns found{datePreset !== 'all' && dateFrom && dateTo ? ` between ${dateFrom} and ${dateTo}` : ''}.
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
                                    <span className={styles.dayChip}>{group.items.length} return{group.items.length === 1 ? '' : 's'}</span>
                                    <span className={styles.dayChip}>{group.totalQty} qty</span>
                                    {group.pendingCount > 0 && (
                                        <span className={`${styles.dayChip} ${styles.dayChipWarn}`}>
                                            {group.pendingCount} Awaiting Verification
                                        </span>
                                    )}
                                    {group.verifiedCount > 0 && (
                                        <span className={`${styles.dayChip} ${styles.dayChipOk}`}>
                                            {group.verifiedCount} Verified
                                        </span>
                                    )}
                                </div>
                            </div>
                            <DataTable>
                                <TableHeader columns={columns} />
                                <tbody>
                                    {group.items.map(ret => (
                                        <TableRow key={ret.id} row={ret} columns={columns} />
                                    ))}
                                </tbody>
                            </DataTable>
                        </div>
                    ))}
                </div>
            )}

            {inspectingReturn && (
                <div className={styles.modalOverlay}>
                    <div className={styles.modal}>
                        <h3>Verify Customer Return</h3>
                        <div className={styles.modalBody}>
                            <div className={styles.detailGrid}>
                                <div className={styles.detailItem}>
                                    <strong>SKU</strong>
                                    <span>{inspectingReturn.sku}</span>
                                </div>
                                <div className={styles.detailItem}>
                                    <strong>Quantity</strong>
                                    <span>{inspectingReturn.quantity}</span>
                                </div>
                                <div className={styles.detailItem}>
                                    <strong>Order ID</strong>
                                    <span>{inspectingReturn.amazon_order_id}</span>
                                </div>
                                <div className={styles.detailItem}>
                                    <strong>Return ID / LPN</strong>
                                    <span>{inspectingReturn.amazon_return_id}</span>
                                </div>
                                <div className={styles.detailItem} style={{ gridColumn: 'span 2' }}>
                                    <strong>Product Name</strong>
                                    <span>{inspectingReturn.product_name || '-'}</span>
                                </div>
                                <div className={styles.detailItem} style={{ gridColumn: 'span 2' }}>
                                    <strong>Amazon Return Reason & Notes</strong>
                                    <span>{inspectingReturn.return_reason || 'Customer Return'}</span>
                                </div>
                            </div>
                            
                            <form onSubmit={handleInspectSubmit} className={styles.inspectForm}>
                                <div className={styles.formGroup}>
                                    <label>Inspection Decision:</label>
                                    <div className={styles.radioGroup}>
                                        <div 
                                            className={`${styles.decisionOption} ${inspectionDecision === 'RESTOCK' ? styles.selected : ''}`}
                                            onClick={() => setInspectionDecision('RESTOCK')}
                                        >
                                            <input 
                                                type="radio" 
                                                name="decision"
                                                value="RESTOCK"
                                                checked={inspectionDecision === 'RESTOCK'}
                                                onChange={() => setInspectionDecision('RESTOCK')}
                                            />
                                            <div>
                                                <div className={styles.decisionOptionTitle}>Good Condition (Verify & Restock)</div>
                                                <div className={styles.decisionOptionDesc}>Product is in sellable condition. Reverts inventory back to selected warehouse.</div>
                                            </div>
                                        </div>

                                        <div 
                                            className={`${styles.decisionOption} ${inspectionDecision === 'DEFECTIVE' ? styles.selected : ''}`}
                                            onClick={() => setInspectionDecision('DEFECTIVE')}
                                        >
                                            <input 
                                                type="radio" 
                                                name="decision"
                                                value="DEFECTIVE"
                                                checked={inspectionDecision === 'DEFECTIVE'}
                                                onChange={() => setInspectionDecision('DEFECTIVE')}
                                            />
                                            <div>
                                                <div className={styles.decisionOptionTitle}>Defective / Damaged</div>
                                                <div className={styles.decisionOptionDesc}>Product is broken or opened. Routes to Defective Inventory without increasing sellable stock.</div>
                                            </div>
                                        </div>

                                        <div 
                                            className={`${styles.decisionOption} ${inspectionDecision === 'REJECTED' ? styles.selected : ''}`}
                                            onClick={() => setInspectionDecision('REJECTED')}
                                        >
                                            <input 
                                                type="radio" 
                                                name="decision"
                                                value="REJECTED"
                                                checked={inspectionDecision === 'REJECTED'}
                                                onChange={() => setInspectionDecision('REJECTED')}
                                            />
                                            <div>
                                                <div className={styles.decisionOptionTitle}>Reject Return (Fraud / Empty Box)</div>
                                                <div className={styles.decisionOptionDesc}>Wrong item received, fraudulent return, or discarded. No inventory will be restored.</div>
                                            </div>
                                        </div>
                                    </div>
                                </div>

                                {inspectionDecision === 'RESTOCK' && (
                                    <div className={styles.formGroup}>
                                        <label>Restock To Warehouse:</label>
                                        <select 
                                            value={selectedWarehouseId} 
                                            onChange={(e) => setSelectedWarehouseId(e.target.value)}
                                            className={styles.selectInput}
                                            style={{ width: '100%' }}
                                            required
                                        >
                                            {activeWarehouses.map(wh => (
                                                <option key={wh.id} value={wh.id}>
                                                    {wh.name} ({wh.code || wh.id})
                                                </option>
                                            ))}
                                        </select>
                                        <div className={`${styles.actionWarning} ${styles.restock}`}>
                                            ✅ Will add +{inspectingReturn.quantity} unit(s) of {inspectingReturn.sku} into {selectedWarehouse?.name || 'warehouse'}.
                                        </div>
                                    </div>
                                )}

                                {inspectionDecision === 'DEFECTIVE' && (
                                    <div className={`${styles.actionWarning} ${styles.defective}`}>
                                        ⚠️ Product will be logged under Defective Inventory. Sellable inventory will NOT increase.
                                    </div>
                                )}

                                {inspectionDecision === 'REJECTED' && (
                                    <div className={`${styles.actionWarning} ${styles.rejected}`}>
                                        🚫 Return is marked as Rejected. No inventory movements will occur.
                                    </div>
                                )}

                                {inspectionDecision !== 'REJECTED' && (
                                    <div className={styles.formGroup} style={{ marginTop: '14px' }}>
                                        <label>
                                            Return Bill Number (GGSR Series):
                                            <span style={{ fontWeight: 400, color: '#64748b', marginLeft: '6px', fontSize: '12px' }}>
                                                (Suggested next: {suggestedReturnNumber || 'Loading...'})
                                            </span>
                                        </label>
                                        <input
                                            type="text"
                                            value={customReturnNumber}
                                            onChange={(e) => setCustomReturnNumber(e.target.value)}
                                            placeholder={suggestedReturnNumber || 'GGSR-261'}
                                            required
                                            style={{
                                                width: '100%', padding: '8px 10px', borderRadius: '6px',
                                                border: '1px solid #cbd5e1', fontSize: '14px', fontWeight: 700
                                            }}
                                        />
                                    </div>
                                )}

                                <div className={styles.formGroup} style={{ marginTop: '14px' }}>
                                    <label>Inspection Notes / Remarks:</label>
                                    <textarea 
                                        value={inspectionNotes}
                                        onChange={(e) => setInspectionNotes(e.target.value)}
                                        placeholder="Add inspection observations, physical condition remarks..."
                                        rows="3"
                                        className={styles.textarea}
                                    />
                                </div>

                                <div className={styles.modalActions}>
                                    <Button 
                                        type="button"
                                        variant="secondary"
                                        onClick={() => setInspectingReturn(null)}
                                        disabled={inspectMutation.isPending}
                                    >
                                        Cancel
                                    </Button>
                                    <Button 
                                        type="submit" 
                                        variant="primary"
                                        isLoading={inspectMutation.isPending}
                                    >
                                        Confirm Verification
                                    </Button>
                                </div>
                            </form>
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
};

export default AmazonReturns;
