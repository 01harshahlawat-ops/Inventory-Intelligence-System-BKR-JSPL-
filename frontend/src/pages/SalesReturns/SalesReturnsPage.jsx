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
  const [seriesFilter, setSeriesFilter] = useState('ALL');
  const [resequencing, setResequencing] = useState(false);
  const [viewReturn, setViewReturn] = useState(null);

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
    mutationFn: (id) => salesReturnsService.completeReturn(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['salesReturns'] });
      queryClient.invalidateQueries({ queryKey: ['inventory'] });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
      queryClient.invalidateQueries({ queryKey: ['reports'] });
    },
    onError: (err) => handleApiError(err, 'Failed to complete return')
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

  const handleStatusUpdate = (id, status) => {
    if (status === 'Completed') {
      completeMutation.mutate(id);
    } else if (status === 'Cancelled') {
      cancelMutation.mutate(id);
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
      <div className={styles.header}>
        <div>
          <h2 style={{ margin: 0 }}>Sales Returns</h2>
          <span style={{ fontSize: '12px', color: '#64748b' }}>
            Combined Offline Returns + Halte.in Website Returns (SR Series starting SR-19 chronologically by date) &amp; Amazon Returns (GGSR)
          </span>
        </div>
        <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap', alignItems: 'center' }}>
          <select
            value={seriesFilter}
            onChange={(e) => setSeriesFilter(e.target.value)}
            style={{ padding: '8px 12px', borderRadius: '6px', border: '1px solid #cbd5e1', fontSize: '13px', background: '#fff' }}
          >
            <option value="ALL">All Series</option>
            <option value="SR">SR Series (Offline + Website)</option>
            <option value="OFFLINE">Offline Only (SR)</option>
            <option value="WEBSITE">Website Only (Halte.in - SR)</option>
            <option value="GGSR">Amazon Only (GGSR)</option>
          </select>
          <button
            type="button"
            onClick={handleResequenceSR}
            disabled={resequencing}
            style={{
              display: 'inline-flex', alignItems: 'center', gap: '6px',
              padding: '8px 14px', borderRadius: '6px', border: '1px solid #cbd5e1',
              background: '#fff', color: '#334155', fontWeight: 600, fontSize: '13px', cursor: 'pointer'
            }}
            title="Sort and re-number combined Offline + Website returns chronologically starting SR-19"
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

      {returnsError && <div className={styles.errorText} style={{color: 'red', marginBottom: '16px'}}>Failed to load sales returns.</div>}

      <div className={styles.tableWrapper}>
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
                            style={{ color: 'green' }}
                            onClick={() => handleStatusUpdate(ret.id, 'Completed')}
                          >
                            <FiCheck /> Complete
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
    </div>
  );
}
