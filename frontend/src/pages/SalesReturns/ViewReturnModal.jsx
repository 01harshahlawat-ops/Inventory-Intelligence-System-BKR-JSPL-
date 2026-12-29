import React, { useState, useEffect } from 'react';
import { salesReturnsService } from '../../services/salesReturns';
import CreditNoteRenderer from '../../components/sales-return/CreditNoteRenderer';
import styles from './SalesReturnsPage.module.css';

export default function ViewReturnModal({ returnDetails, onClose }) {
  const [fullData, setFullData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (returnDetails?.id) {
      setLoading(true);
      setError('');
      salesReturnsService.getReturnDetail(returnDetails.id)
        .then(data => {
          setFullData(data);
        })
        .catch(err => {
          console.error('Failed to load credit note details', err);
          setError('Failed to load credit note details. Showing basic preview.');
          setFullData(returnDetails);
        })
        .finally(() => setLoading(false));
    }
  }, [returnDetails?.id]);

  if (!returnDetails) return null;

  return (
    <div className={styles.modalOverlay}>
      <div className={styles.modalBox}>
        {loading ? (
          <div style={{ textAlign: 'center', padding: '40px', fontSize: '15px' }}>
            Loading Credit Note details...
          </div>
        ) : error && !fullData ? (
          <div style={{ textAlign: 'center', padding: '40px', color: 'red' }}>
            {error}
            <div style={{ marginTop: '16px' }}>
              <button onClick={onClose} style={{ padding: '8px 16px', cursor: 'pointer' }}>Close</button>
            </div>
          </div>
        ) : (
          <CreditNoteRenderer returnData={fullData || returnDetails} onClose={onClose} />
        )}
      </div>
    </div>
  );
}
