import React, { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import styles from './InterCompanyHistory.module.css';
import api from '../../services/api';
import { formatDate } from '../../utils/dateUtils';
import { useNotificationStore } from '../../stores/notificationStore';
import useCompanyStore from '../../stores/useCompanyStore';

const InterCompanyHistory = () => {
  const addNotification = useNotificationStore(state => state.addNotification);
  const { companyId } = useCompanyStore();
  const [transfers, setTransfers] = useState([]);
  const [isLoading, setIsLoading] = useState(true);
  const navigate = useNavigate();

  useEffect(() => {
    const fetchHistory = async () => {
      setIsLoading(true);
      try {
        const response = await api.get('/api/transfers?history=true');
        const data = Array.isArray(response.data) ? response.data : (response.data?.data || []);
        setTransfers(data);
      } catch (error) {
        addNotification({ type: 'error', title: 'Error', message: 'Error fetching inter-company history' });
      } finally {
        setIsLoading(false);
      }
    };

    fetchHistory();
  }, [companyId]);

  return (
    <div className={styles.container}>
      <header className={styles.header}>
        <h1 className={styles.title}>Inter-Company History</h1>
      </header>

      <div className={styles.tableContainer}>
        {isLoading ? (
          <div className={styles.loading}>Loading...</div>
        ) : (
          <table className={styles.table}>
            <thead>
              <tr>
                <th>Transfer Number</th>
                <th>Date</th>
                <th>From</th>
                <th>To</th>
                <th>Invoice No</th>
                <th>Total Qty</th>
                <th>Total Amount</th>
                <th>Status</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {transfers.length > 0 ? (
                transfers.map((trf) => (
                  <tr key={trf.id}>
                    <td>{trf.transfer_number}</td>
                    <td>{formatDate(trf.created_at)}</td>
                    <td>{trf.from_company_name}</td>
                    <td>{trf.to_company_name}</td>
                    <td>{trf.invoice_number || trf.invoice_id || '-'}</td>
                    <td>{trf.total_qty}</td>
                    <td>₹{(trf.total_amount || 0).toFixed(2)}</td>
                    <td>
                      <span className={`${styles.status} ${styles[(trf.status || '').toLowerCase()] || ''}`}>
                        {trf.status}
                      </span>
                    </td>
                    <td>
                      {trf.invoice_id ? (
                        <button 
                          className={styles.viewBtn} 
                          onClick={() => navigate(`/sales/${trf.invoice_id}/invoice`)}
                        >
                          View Invoice
                        </button>
                      ) : (
                        '-'
                      )}
                    </td>
                  </tr>
                ))
              ) : (
                <tr>
                  <td colSpan="9" className={styles.empty}>No transfer history found</td>
                </tr>
              )}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
};

export default InterCompanyHistory;
