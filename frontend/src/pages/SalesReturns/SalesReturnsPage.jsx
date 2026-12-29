import React, { useState, useEffect } from 'react';
import { useParams, useNavigate, useSearchParams } from 'react-router-dom';
import { FiPlus, FiEye, FiCheck, FiX, FiRefreshCw } from 'react-icons/fi';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { salesReturnsService } from '../../services/salesReturns';
import { handleApiError } from '../../utils/errorHandler';
import { formatDate } from '../../utils/dateUtils';
import useCompanyStore from '../../stores/useCompanyStore';
import CreateReturnModal from './CreateReturnModal';
import ViewReturnModal from './ViewReturnModal';
import styles from './SalesReturnsPage.module.css';

export default function SalesReturnsPage() {
  const { returnId } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const currentCompany = useCompanyStore(state => state.currentCompany);
  
  const queryClient = useQueryClient();
  
  const initialHalteOrderId = searchParams.get('halteOrderId');
  const [showCreateModal, setShowCreateModal] = useState(Boolean(initialHalteOrderId));
  const [preselectedHalteOrderId, setPreselectedHalteOrderId] = useState(initialHalteOrderId || '');
  const [seriesFilter, setSeriesFilter] = useState('SR');
  const [resequencing, setResequencing] = useState(false);
  const [viewReturn, setViewReturn] = useState(null);
  const [confirmModalReturn, setConfirmModalReturn] = useState(null);
  const [confirmReturnNumber, setConfirmReturnNumber] = useState('');
  const [confirmSuggestedNumber, setConfirmSuggestedNumber] = useState('');
  const [confirmError, setConfirmError] = useState('');

  const returnTabs = [
    { id: 'SR', label: 'Combined SR Series (Offline + Website)' },
    { id: 'OFFLINE', label: 'Offline Returns (SR)' },
    { id: 'WEBSITE', label: 'Website Returns - Halte India (SR)' },
    { id: 'GGSR', label: 'Amazon Returns (GGSR)' },
    { id: 'ALL', label: 'All Returns' },
  ];

  useEffect(() => {
    if (returnId) {
      setViewReturn({ id: returnId });
    }
  }, [returnId]);

  useEffect(() => {
    const hid = searchParams.get('halteOrderId');
    if (hid) {
      setPreselectedHalteOrderId(hid);
      setShowCreateModal(true);
    }
  }, [searchParams]);

  const { data: returns = [], isLoading: loading, error: returnsError } = useQuery({
    queryKey: ['salesReturns', currentCompany?.id, seriesFilter],
    queryFn: () => salesReturnsService.getReturns(seriesFilter !== 'ALL' ? { series_filter: seriesFilter } : {}),
    enabled: !!currentCompany?.id
  });

  if (returnsError) {
    handleApiError(returnsError, 'Failed to load sales returns.');
  }

  const completeMutation = useMutation({
    mutationFn: ({ id, customReturnNumber }) =>
      salesReturnsService.completeReturn(id, {
        custom_return_number: customReturnNumber?.trim() || undefined,
      }),
    onSuccess: () => {
      setConfirmModalReturn(null);
      setConfirmReturnNumber('');
      setConfirmSuggestedNumber('');
      setConfirmError('');
      queryClient.invalidateQueries({ queryKey: ['salesReturns'] });
      queryClient.invalidateQueries({ queryKey: ['inventory'] });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['reports'] });
    },
    onError: (err) => {
      const msg = err?.response?.data?.detail || 'Failed to complete return';
      setConfirmError(typeof msg === 'string' ? msg : 'Failed to complete return');
      handleApiError(err, 'Failed to complete return');
    }
  });

  const cancelMutation = useMutation({
    mutationFn: (id) => salesReturnsService.cancelReturn(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['salesReturns'] });
      queryClient.invalidateQueries({ queryKey: ['inventory'] });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['reports'] });
    },
    onError: (err) => handleApiError(err, 'Failed to cancel return')
  });

  const openConfirmReturnModal = async (ret) => {
    setConfirmModalReturn(ret);
    setConfirmError('');
    setConfirmSuggestedNumber('');
    setConfirmReturnNumber('');
    try {
      const res = await salesReturnsService.getNextNumber(ret.return_type || 'OFFLINE');
      if (res?.formatted_next_number) {
        setConfirmSuggestedNumber(res.formatted_next_number);
        setConfirmReturnNumber(res.formatted_next_number);
      }
    } catch (err) {
      console.error('Failed to load next return number', err);
    }
  };

  const handleConfirmSubmit = (e) => {
    e.preventDefault();
    if (!confirmModalReturn) return;
    if (!confirmReturnNumber.trim()) {
      setConfirmError('Please enter a Return Number.');
      return;
    }
    setConfirmError('');
    completeMutation.mutate({
      id: confirmModalReturn.id,
      customReturnNumber: confirmReturnNumber.trim()
    });
  };

  const handleStatusUpdate = (retOrId, status) => {
    if (status === 'Completed') {
      openConfirmReturnModal(retOrId);
    } else if (status === 'Cancelled') {
      cancelMutation.mutate(typeof retOrId === 'object' ? retOrId.id : retOrId);
    }
  };

  const handleResequenceSR = async () => {
    try {
      setResequencing(true);
      await salesReturnsService.resequenceSR();
      queryClient.invalidateQueries({ queryKey: ['salesReturns'] });
      queryClient.invalidateQueries({ queryKey: ['salesReturnsReport'] });
    } catch (err) {
      handleApiError(err, 'Failed to re-sequence SR numbers');
    } finally {
      setResequencing(false);
    }
  };

  return (
    <div className={styles.container}>
      <div className={`${styles.header} ${styles.noPrint}`}>
        <div>
          <h2 style={{ margin: 0 }}>Sales Returns</h2>
          <span style={{ fontSize: '12px', color: '#64748b' }}>
            Combined Offline Returns + Halte.in Website Returns (SR Series starting SR-20 chronologically by date from Oct 1) &amp; Amazon Returns (GGSR)
          </span>
        </div>
        <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap', alignItems: 'center' }}>
          <button
            type="button"
            onClick={handleResequenceSR}
            disabled={resequencing}
            style={{
              display: 'inline-flex', alignItems: 'center', gap: '6px',
              padding: '8px 14px', borderRadius: '6px', border: '1px solid #cbd5e1',
              background: '#fff', color: '#334155', fontWeight: 600, fontSize: '13px', cursor: 'pointer'
            }}
            title="Sort and re-number combined Offline + Website returns chronologically from Oct 1 starting SR-20"
          >
            <FiRefreshCw /> {resequencing ? 'Sorting SR...' : 'Sort SR by Date'}
          </button>
          <button 
            className={styles.primaryButton}
            onClick={() => {
              setPreselectedHalteOrderId('');
              setShowCreateModal(true);
            }}
          >
            <FiPlus /> New Return
          </button>
        </div>
      </div>

      {/* Clear Sales Returns Tabs: Combined SR Series + Separate Views */}
      <div
        className={styles.noPrint}
        style={{
        display: 'flex', gap: '8px', flexWrap: 'wrap', marginBottom: '16px',
        borderBottom: '2px solid #e2e8f0', paddingBottom: '10px'
      }}>
        {returnTabs.map((tab) => {
          const active = seriesFilter === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setSeriesFilter(tab.id)}
              style={{
                padding: '8px 16px',
                borderRadius: '6px',
                border: active ? '1px solid #2563eb' : '1px solid #cbd5e1',
                background: active ? '#2563eb' : '#ffffff',
                color: active ? '#ffffff' : '#334155',
                fontWeight: 600,
                fontSize: '13px',
                cursor: 'pointer'
              }}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {returnsError && <div className={styles.errorText} style={{color: 'red', marginBottom: '16px'}}>Failed to load sales returns.</div>}

      <div className={`${styles.tableWrapper} ${styles.noPrint}`}>
        <table className={styles.table}>
          <thead>
            <tr>
              <th>Return No</th>
              <th>Date</th>
              <th>Series / Type</th>
              <th>Customer</th>
              <th>Status</th>
              <th>Total Amount</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan="7" className={styles.empty}>Loading...</td>
              </tr>
            ) : returns.length === 0 ? (
              <tr>
                <td colSpan="7" className={styles.empty}>No sales returns found.</td>
              </tr>
            ) : (
              returns.map((ret) => (
                <tr key={ret.id}>
                  <td><strong>{ret.return_number}</strong></td>
                  <td>{formatDate(ret.return_date || ret.created_at)}</td>
                  <td>
                    {(() => {
                      const rt = (ret.return_type || '').toUpperCase();
                      const isAmz = rt.includes('AMAZON') || rt.includes('GGSR');
                      const isWeb = rt.includes('WEBSITE') || rt.includes('HALTE');
                      return (
                        <span style={{
                          display: 'inline-block', padding: '2px 8px', borderRadius: '4px', fontSize: '11px', fontWeight: 700,
                          background: isAmz ? '#ffedd5' : (isWeb ? '#dcfce7' : '#e0e7ff'),
                          color: isAmz ? '#9a3412' : (isWeb ? '#166534' : '#3730a3')
                        }}>
                          {isAmz ? 'AMAZON (GGSR)' : (isWeb ? 'WEBSITE HALTE (SR)' : 'OFFLINE (SR)')}
                        </span>
                      );
                    })()}
                  </td>
                  <td>{ret.customer_name || 'Walk-in Customer'}</td>
                  <td>
                    <span className={`${styles.badge} ${styles[ret.status?.toLowerCase()] || ''}`}>
                      {ret.status}
                    </span>
                  </td>
                  <td>₹ {ret.grand_total?.toFixed(2) || '0.00'}</td>
                  <td>
                    <div style={{ display: 'flex', gap: '12px' }}>
                      <button className={styles.actionButton} onClick={() => setViewReturn(ret)}>
                        <FiEye /> View
                      </button>
                      
                      {ret.status === 'Draft' && (
                        <>
                          <button 
                            className={styles.actionButton} 
                            style={{ color: 'green', fontWeight: 600 }}
                            onClick={() => handleStatusUpdate(ret, 'Completed')}
                            title="Confirm return & enter return number"
                          >
                            <FiCheck /> Confirm Return
                          </button>
                          <button 
                            className={styles.actionButton} 
                            style={{ color: 'red' }}
                            onClick={() => handleStatusUpdate(ret.id, 'Cancelled')}
                          >
                            <FiX /> Cancel
                          </button>
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {showCreateModal && (
        <CreateReturnModal 
          initialHalteOrderId={preselectedHalteOrderId}
          initialReturnType={preselectedHalteOrderId || seriesFilter === 'WEBSITE' ? 'WEBSITE' : (seriesFilter === 'GGSR' ? 'AMAZON' : 'OFFLINE')}
          onClose={() => {
            setShowCreateModal(false);
            setPreselectedHalteOrderId('');
            if (searchParams.get('halteOrderId')) setSearchParams({});
          }} 
          onSuccess={() => {
            setShowCreateModal(false);
            setPreselectedHalteOrderId('');
            if (searchParams.get('halteOrderId')) setSearchParams({});
            queryClient.invalidateQueries({ queryKey: ['salesReturns'] });
            queryClient.invalidateQueries({ queryKey: ['inventory'] });
          }}
        />
      )}

      <ViewReturnModal 
        returnDetails={viewReturn} 
        onClose={() => {
          setViewReturn(null);
          if (returnId) navigate('/sales-returns', { replace: true });
        }} 
      />

      {confirmModalReturn && (
        <div style={{
          position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
          backgroundColor: 'rgba(0,0,0,0.5)', display: 'flex',
          alignItems: 'center', justifyContent: 'center', zIndex: 1150
        }}>
          <div style={{ background: '#fff', padding: '24px', borderRadius: '8px', width: '92%', maxWidth: '420px' }}>
            <h3 style={{ margin: '0 0 8px 0', fontSize: '18px' }}>Confirm Return</h3>
            <p style={{ margin: '0 0 14px 0', fontSize: '13px', color: '#64748b' }}>
              Enter the Return Number to assign (suggested next: <strong>{confirmSuggestedNumber || '...'}</strong>). Next return will auto-increment from this number.
            </p>
            <form onSubmit={handleConfirmSubmit}>
              <div style={{ marginBottom: '14px' }}>
                <label style={{ display: 'block', fontSize: '13px', fontWeight: 600, marginBottom: '6px' }}>
                  Return Number *
                </label>
                <input
                  type="text"
                  value={confirmReturnNumber}
                  onChange={(e) => setConfirmReturnNumber(e.target.value)}
                  placeholder={confirmSuggestedNumber || 'SR-20'}
                  required
                  style={{ width: '100%', padding: '9px 10px', borderRadius: '6px', border: '1px solid #cbd5e1', fontSize: '15px', fontWeight: 700 }}
                />
              </div>
              {confirmError && (
                <div style={{ color: '#dc2626', background: '#fee2e2', padding: '8px 10px', borderRadius: '5px', marginBottom: '12px', fontSize: '12px' }}>
                  {confirmError}
                </div>
              )}
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px' }}>
                <button
                  type="button"
                  onClick={() => {
                    setConfirmModalReturn(null);
                    setConfirmError('');
                  }}
                  disabled={completeMutation.isPending}
                  style={{ padding: '8px 16px', background: '#f3f4f6', border: '1px solid #d1d5db', borderRadius: '5px', cursor: 'pointer', fontWeight: 600 }}
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className={styles.primaryButton}
                  disabled={completeMutation.isPending}
                >
                  {completeMutation.isPending ? 'Confirming...' : 'Confirm Return'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
