import React, { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { ROUTES } from '../../constants/routes';
import api from '../../services/api';
import { formatDate } from '../../utils/dateUtils';
import useCompanyStore from '../../stores/useCompanyStore';
import styles from './TransferList.module.css';

const TransferList = () => {
  const navigate = useNavigate();
  const { companyId } = useCompanyStore();
  const [transfers, setTransfers] = useState([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    api.get('/api/transfers/')
      .then((res) => {
        if (!active) return;
        const rows = Array.isArray(res.data) ? res.data : (res.data?.data || []);
        setTransfers(rows.map((t) => ({
          id: t.id,
          transferNumber: t.transfer_number || `TRF-${t.id}`,
          from: t.from_company_name || '-',
          to: t.to_company_name || '-',
          status: t.status || 'Pending',
          createdDate: t.created_at ? formatDate(t.created_at) : '-',
          dispatchDate: t.status === 'Completed' && t.created_at ? formatDate(t.created_at) : '-',
          value: Number(t.total_amount || 0),
        })));
      })
      .catch(() => {
        if (active) setTransfers([]);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [companyId]);

  const getStatusBadge = (status) => {
    const statusClass = status.replace(/\s+/g, '').toLowerCase();
    return <span className={`${styles.badge} ${styles[statusClass] || styles.defaultBadge}`}>{status}</span>;
  };

  if (loading) return <div className={styles.loading}>Loading Transfers...</div>;

  return (
    <div className={styles.container}>
      <div className={styles.header}>
        <div className={styles.titleArea}>
          <button className={styles.backBtn} onClick={() => navigate(ROUTES.REPLENISHMENT_DASHBOARD)}>&larr; Dashboard</button>
          <h1>Stock Transfers</h1>
        </div>
      </div>

      <div className={styles.tableContainer}>
        <table className={styles.table}>
          <thead>
            <tr>
              <th>Transfer Number</th>
              <th>From</th>
              <th>To</th>
              <th>Status</th>
              <th>Created Date</th>
              <th>Dispatch Date</th>
              <th>Value</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {transfers.map((trf) => (
              <tr key={trf.id}>
                <td>{trf.transferNumber || trf.id}</td>
                <td>{trf.from}</td>
                <td>{trf.to}</td>
                <td>{getStatusBadge(trf.status)}</td>
                <td>{trf.createdDate}</td>
                <td>{trf.dispatchDate}</td>
                <td>₹{trf.value.toFixed(2)}</td>
                <td>
                  <button 
                    className={styles.linkBtn} 
                    onClick={() => navigate(ROUTES.REPLENISHMENT_TRANSFER_DETAIL.replace(':transferId', trf.id))}
                  >
                    View Details
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {transfers.length === 0 && (
          <p className={styles.emptyState}>No stock transfers found.</p>
        )}
      </div>
    </div>
  );
};

export default TransferList;
