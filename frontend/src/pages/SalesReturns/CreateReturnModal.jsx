import React, { useState, useEffect } from 'react';
import api from '../../services/api';
import { salesReturnsService } from '../../services/salesReturns';
import { useQueryClient } from '@tanstack/react-query';
import styles from './SalesReturnsPage.module.css';

export default function CreateReturnModal({ onClose, onSuccess, initialHalteOrderId = '', initialReturnType = '' }) {
  const queryClient = useQueryClient();
  const [returnType, setReturnType] = useState(
    initialReturnType || (initialHalteOrderId ? 'WEBSITE' : 'OFFLINE')
  ); // OFFLINE | WEBSITE | AMAZON
  const [nextNumber, setNextNumber] = useState('');
  const [customReturnNumber, setCustomReturnNumber] = useState('');
  const [createdDraftId, setCreatedDraftId] = useState(null);
  const [returnDate, setReturnDate] = useState(() => new Date().toISOString().slice(0, 10));
  
  // Offline Return fields
  const [sales, setSales] = useState([]);
  const [selectedSaleId, setSelectedSaleId] = useState('');
  const [saleDetails, setSaleDetails] = useState(null);
  const [returnItems, setReturnItems] = useState({});

  // Website Return (Halte India) fields
  const [halteOrders, setHalteOrders] = useState([]);
  const [selectedHalteOrderId, setSelectedHalteOrderId] = useState(initialHalteOrderId ? String(initialHalteOrderId) : '');
  const [halteSearch, setHalteSearch] = useState('');
  const [halteItemQuantities, setHalteItemQuantities] = useState({});
  const [halteManualMode, setHalteManualMode] = useState(false);

  // Amazon / Manual Direct Return fields
  const [amazonOrderId, setAmazonOrderId] = useState('');
  const [amazonCustomerName, setAmazonCustomerName] = useState('Amazon Seller Portal Customer');
  const [amazonCustomerState, setAmazonCustomerState] = useState('Haryana');
  const [amazonSku, setAmazonSku] = useState('');
  const [amazonProductName, setAmazonProductName] = useState('');
  const [amazonQty, setAmazonQty] = useState(1);
  const [amazonUnitPrice, setAmazonUnitPrice] = useState('');
  const [amazonGstRate, setAmazonGstRate] = useState(18);
  const [amazonReason, setAmazonReason] = useState('Customer Return');

  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');

  // 1. Fetch next return number preview when returnType changes
  useEffect(() => {
    setCreatedDraftId(null);
    salesReturnsService.getNextNumber(returnType)
      .then(res => {
        if (res?.formatted_next_number) {
          setNextNumber(res.formatted_next_number);
          setCustomReturnNumber(res.formatted_next_number);
        }
      })
      .catch(err => console.error('Failed to preview next return number', err));
  }, [returnType]);

  // 2. Fetch recent sales for Offline return OR Halte orders for Website return
  useEffect(() => {
    if (returnType === 'OFFLINE') {
      api.get('/api/pos/history?limit=150')
        .then(res => setSales(res.data?.items || []))
        .catch(err => console.error(err));
    } else if (returnType === 'WEBSITE') {
      api.get('/api/halte-orders?limit=200')
        .then(res => setHalteOrders(res.data?.orders || []))
        .catch(err => console.error(err));
    }
  }, [returnType]);

  const selectedHalteOrder = halteOrders.find(o => String(o.order_id) === String(selectedHalteOrderId)) || null;

  useEffect(() => {
    if (selectedHalteOrder && returnType === 'WEBSITE') {
      const init = {};
      (selectedHalteOrder.items || []).forEach((it, idx) => {
        init[idx] = {
          returned_quantity: Number(it.quantity || 1),
          return_reason: 'Customer Return'
        };
      });
      setHalteItemQuantities(init);
    }
  }, [selectedHalteOrderId, halteOrders, returnType]);

  // 3. Fetch sale details when an offline sale is selected
  useEffect(() => {
    if (selectedSaleId && returnType === 'OFFLINE') {
      setSaleDetails(null);
      setReturnItems({});
      api.get(`/api/pos/sales/${selectedSaleId}`)
        .then(res => {
          if (res.data?.receipt) {
            setSaleDetails(res.data.receipt);
            const initialItems = {};
            res.data.receipt.items.forEach(item => {
              initialItems[item.id] = {
                returned_quantity: 0,
                return_reason: 'Customer Changed Mind',
                max_qty: item.quantity - (item.returned_quantity || 0)
              };
            });
            setReturnItems(initialItems);
          }
        })
        .catch(err => {
          console.error(err);
          setError('Failed to load invoice details');
        });
    }
  }, [selectedSaleId, returnType]);

  const handleQtyChange = (itemId, qty) => {
    setReturnItems(prev => ({
      ...prev,
      [itemId]: {
        ...prev[itemId],
        returned_quantity: Math.min(Math.max(0, parseInt(qty || 0)), prev[itemId].max_qty)
      }
    }));
  };

  const handleReasonChange = (itemId, reason) => {
    setReturnItems(prev => ({
      ...prev,
      [itemId]: { ...prev[itemId], return_reason: reason }
    }));
  };

  const handleSubmit = async (confirmImmediately = false) => {
    if (confirmImmediately && !customReturnNumber.trim()) {
      setError('Please enter a Return Number to confirm.');
      return;
    }

    setCreating(true);
    setError('');

    try {
      let draftId = createdDraftId;
      if (!draftId) {
        let createdRes = null;
        if (returnType === 'OFFLINE') {
        if (!selectedSaleId) {
          setError('Please select an invoice to return against.');
          setCreating(false);
          return;
        }

        const itemsToReturn = Object.entries(returnItems)
          .map(([saleItemId, data]) => ({
            sale_item_id: parseInt(saleItemId),
            returned_quantity: data.returned_quantity,
            return_reason: data.return_reason
          }))
          .filter(i => i.returned_quantity > 0);

        if (itemsToReturn.length === 0) {
          setError('Please select at least one item to return with quantity > 0');
          setCreating(false);
          return;
        }

        createdRes = await api.post('/api/sales-returns/draft', {
          sale_id: parseInt(selectedSaleId),
          return_type: 'OFFLINE',
          return_date: returnDate ? `${returnDate}T12:00:00` : undefined,
          items: itemsToReturn
        });
      } else if (returnType === 'WEBSITE') {
        if (!halteManualMode && selectedHalteOrder) {
          const itemsToReturn = (selectedHalteOrder.items || [])
            .map((it, idx) => {
              const state = halteItemQuantities[idx] || {};
              const qty = parseInt(state.returned_quantity || 0);
              const gst = 18;
              const incl = parseFloat(it.price_at_purchase || 0);
              const unitExcl = parseFloat((incl / (1 + gst / 100)).toFixed(2));
              const taxable = parseFloat((unitExcl * qty).toFixed(2));
              const taxAmt = parseFloat((taxable * (gst / 100)).toFixed(2));
              return {
                sku_snapshot: String(it.sku || '').trim().toUpperCase(),
                product_name_snapshot: it.product_title || String(it.sku || '').trim().toUpperCase(),
                returned_quantity: qty,
                return_reason: `${state.return_reason || 'Customer Return'} (Halte.in Order #${selectedHalteOrder.order_id})`,
                unit_price: unitExcl,
                tax_rate: gst,
                tax_amount: taxAmt,
                total_price: taxable + taxAmt
              };
            })
            .filter(i => i.returned_quantity > 0 && i.sku_snapshot);

          if (itemsToReturn.length === 0) {
            setError('Please select at least one Halte.in order item with quantity > 0');
            setCreating(false);
            return;
          }

          createdRes = await api.post('/api/sales-returns/draft', {
            halte_order_id: parseInt(selectedHalteOrder.order_id),
            return_type: 'WEBSITE',
            return_date: returnDate ? `${returnDate}T12:00:00` : undefined,
            customer_name: selectedHalteOrder.customer_name || `Halte.in Customer (#${selectedHalteOrder.order_id})`,
            items: itemsToReturn
          });
        } else {
          if (!amazonSku.trim()) {
            setError('Please select a Halte.in order or enter SKU for website return.');
            setCreating(false);
            return;
          }
          const price = parseFloat(amazonUnitPrice) || 0;
          const gst = parseFloat(amazonGstRate) || 18;
          const taxable = parseFloat((price * parseInt(amazonQty || 1)).toFixed(2));
          const taxAmt = parseFloat((taxable * (gst / 100)).toFixed(2));
          createdRes = await api.post('/api/sales-returns/draft', {
            return_type: 'WEBSITE',
            return_date: returnDate ? `${returnDate}T12:00:00` : undefined,
            customer_name: `${amazonCustomerName === 'Amazon Seller Portal Customer' ? 'Halte.in Website Customer' : amazonCustomerName}${amazonOrderId ? ` - Order #${amazonOrderId}` : ''}`,
            items: [{
              sku_snapshot: amazonSku.trim().toUpperCase(),
              product_name_snapshot: amazonProductName.trim() || amazonSku.trim().toUpperCase(),
              returned_quantity: parseInt(amazonQty || 1),
              return_reason: `${amazonReason}${amazonOrderId ? ` (Halte.in Order #${amazonOrderId})` : ''}`,
              unit_price: price,
              tax_rate: gst,
              tax_amount: taxAmt,
              total_price: taxable + taxAmt
            }]
          });
        }
      } else {
        // Amazon Return
        if (!amazonSku.trim()) {
          setError('Please enter product SKU for Amazon return.');
          setCreating(false);
          return;
        }
        if (!amazonQty || parseInt(amazonQty) <= 0) {
          setError('Please enter a valid return quantity > 0.');
          setCreating(false);
          return;
        }

        const price = parseFloat(amazonUnitPrice) || 0;
        const gst = parseFloat(amazonGstRate) || 18;
        const taxable = parseFloat((price * parseInt(amazonQty)).toFixed(2));
        const taxAmt = parseFloat((taxable * (gst / 100)).toFixed(2));
        const grand = parseFloat((taxable + taxAmt).toFixed(2));

        createdRes = await api.post('/api/sales-returns/draft', {
          return_type: 'AMAZON',
          return_date: returnDate ? `${returnDate}T12:00:00` : undefined,
          customer_name: `${amazonCustomerName} (${amazonCustomerState}) - Order: ${amazonOrderId || 'Direct'}`,
          total_taxable_amount: taxable,
          total_tax: taxAmt,
          grand_total: grand,
          items: [{
            sku_snapshot: amazonSku.trim().toUpperCase(),
            product_name_snapshot: amazonProductName.trim() || amazonSku.trim().toUpperCase(),
            returned_quantity: parseInt(amazonQty),
            return_reason: `${amazonReason}${amazonOrderId ? ` (Order #${amazonOrderId})` : ''}`,
            unit_price: price,
            tax_rate: gst,
            tax_amount: taxAmt,
            total_price: taxable + taxAmt
          }]
        });
        }
        draftId = createdRes?.data?.id || null;
        if (draftId) {
          setCreatedDraftId(draftId);
        }
      }

      if (confirmImmediately && draftId) {
        await api.post(`/api/sales-returns/${draftId}/complete`, {
          custom_return_number: customReturnNumber.trim()
        });
      }

      queryClient.invalidateQueries({ queryKey: ['inventory'] });
      queryClient.invalidateQueries({ queryKey: ['salesReturns'] });
      queryClient.invalidateQueries({ queryKey: ['sales'] });
      onSuccess();
    } catch (err) {
      console.error(err);
      let errorMessage = 'Failed to create sales return';
      if (err.response?.data?.detail) {
        if (typeof err.response.data.detail === 'string') {
          errorMessage = err.response.data.detail;
        } else if (Array.isArray(err.response.data.detail)) {
          errorMessage = err.response.data.detail.map(e => `${e.loc?.slice(-1)?.[0] || 'Field'}: ${e.msg}`).join(', ');
        }
      }
      setError(errorMessage);
    } finally {
      setCreating(false);
    }
  };

  return (
    <div style={{
      position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
      backgroundColor: 'rgba(0,0,0,0.5)', display: 'flex',
      alignItems: 'center', justifyContent: 'center', zIndex: 1100
    }}>
      <div style={{
        background: '#fff', padding: '24px', borderRadius: '8px', 
        width: '90%', maxWidth: '820px', maxHeight: '90vh', overflowY: 'auto'
      }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
          <div>
            <h3 style={{ margin: 0, fontSize: '1.25rem', fontWeight: 700 }}>Register Sales Return</h3>
            <span style={{ fontSize: '12px', color: '#6b7280' }}>
              Series: <strong>{returnType === 'AMAZON' ? 'GGSR (Amazon Return)' : (returnType === 'WEBSITE' ? 'SR (Halte.in Website Return - Combined SR-20+)' : 'SR (Offline Return - Combined SR-20+)')}</strong>
            </span>
          </div>
          <button onClick={onClose} style={{ background: 'none', border: 'none', fontSize: '1.5rem', cursor: 'pointer' }}>&times;</button>
        </div>

        {/* Series & Preview Banner */}
        <div style={{
          background: '#eff6ff', border: '1px solid #bfdbfe', borderRadius: '6px',
          padding: '10px 14px', marginBottom: '18px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px'
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '16px', flexWrap: 'wrap' }}>
            <div>
              <label style={{ display: 'block', fontSize: '12px', color: '#1e40af', fontWeight: 600, marginBottom: '2px' }}>
                Return Number (Next: {nextNumber || '...'}):
              </label>
              <input
                type="text"
                value={customReturnNumber}
                onChange={(e) => setCustomReturnNumber(e.target.value)}
                placeholder={nextNumber || (returnType === 'AMAZON' ? 'GGSR-261' : 'SR-20')}
                style={{
                  padding: '5px 10px', borderRadius: '4px', border: '1px solid #93c5fd',
                  fontSize: '15px', fontWeight: 700, color: '#1e3a8a', width: '165px', background: '#fff'
                }}
              />
            </div>
            <div>
              <label style={{ display: 'block', fontSize: '11px', color: '#1e40af', fontWeight: 600 }}>Return Date (SR Date Order):</label>
              <input
                type="date"
                value={returnDate}
                onChange={(e) => setReturnDate(e.target.value)}
                style={{ padding: '4px 8px', borderRadius: '4px', border: '1px solid #93c5fd', fontSize: '12px' }}
              />
            </div>
          </div>
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
            <button
              type="button"
              onClick={() => setReturnType('OFFLINE')}
              style={{
                padding: '6px 12px', borderRadius: '4px', border: '1px solid #2563eb',
                background: returnType === 'OFFLINE' ? '#2563eb' : '#fff',
                color: returnType === 'OFFLINE' ? '#fff' : '#2563eb',
                fontWeight: 600, fontSize: '12px', cursor: 'pointer'
              }}
            >
              Offline Return (SR)
            </button>
            <button
              type="button"
              onClick={() => setReturnType('WEBSITE')}
              style={{
                padding: '6px 12px', borderRadius: '4px', border: '1px solid #16a34a',
                background: returnType === 'WEBSITE' ? '#16a34a' : '#fff',
                color: returnType === 'WEBSITE' ? '#fff' : '#16a34a',
                fontWeight: 600, fontSize: '12px', cursor: 'pointer'
              }}
            >
              Website Return - Halte.in (SR)
            </button>
            <button
              type="button"
              onClick={() => setReturnType('AMAZON')}
              style={{
                padding: '6px 12px', borderRadius: '4px', border: '1px solid #ea580c',
                background: returnType === 'AMAZON' ? '#ea580c' : '#fff',
                color: returnType === 'AMAZON' ? '#fff' : '#ea580c',
                fontWeight: 600, fontSize: '12px', cursor: 'pointer'
              }}
            >
              Amazon Return (GGSR)
            </button>
          </div>
        </div>

        {error && (
          <div style={{ color: '#dc2626', background: '#fee2e2', padding: '10px 12px', borderRadius: '6px', marginBottom: '16px', fontSize: '13px' }}>
            {error}
          </div>
        )}

        {returnType === 'OFFLINE' ? (
          <div>
            <div style={{ marginBottom: '20px' }}>
              <label style={{ display: 'block', marginBottom: '8px', fontWeight: '600', fontSize: '13px' }}>
                Select Invoice to Return Against:
              </label>
              <select 
                value={selectedSaleId}
                onChange={(e) => setSelectedSaleId(e.target.value)}
                style={{ width: '100%', padding: '10px', borderRadius: '6px', border: '1px solid #d1d5db', fontSize: '13px' }}
              >
                <option value="">-- Select an Invoice / Bill --</option>
                {sales.map(sale => (
                  <option key={sale.id} value={sale.id}>
                    {sale.invoice_number || sale.bill_number} - {sale.customer_name || 'Walk-in'} - ₹{Number(sale.grand_total || 0).toFixed(2)}
                  </option>
                ))}
              </select>
            </div>

            {saleDetails && (
              <div style={{ marginTop: '16px' }}>
                <h4 style={{ marginBottom: '10px', fontSize: '14px', fontWeight: 600 }}>Items to Return:</h4>
                <table className={styles.table} style={{ border: '1px solid #e5e7eb' }}>
                  <thead>
                    <tr>
                      <th>Product</th>
                      <th style={{ textAlign: 'center' }}>Billed Qty</th>
                      <th style={{ textAlign: 'center' }}>Return Qty</th>
                      <th>Return Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {saleDetails.items.map(item => (
                      <tr key={item.id}>
                        <td>
                          <div><strong>{item.product_name}</strong></div>
                          <small style={{ color: '#6b7280' }}>SKU: {item.sku} | Price: ₹{Number(item.price || item.unit_price || 0).toFixed(2)}</small>
                        </td>
                        <td style={{ textAlign: 'center' }}>{item.quantity}</td>
                        <td style={{ textAlign: 'center' }}>
                          <input 
                            type="number"
                            min="0"
                            max={item.quantity}
                            value={returnItems[item.id]?.returned_quantity || 0}
                            onChange={(e) => handleQtyChange(item.id, e.target.value)}
                            style={{ width: '70px', padding: '6px', border: '1px solid #d1d5db', borderRadius: '4px', textAlign: 'center' }}
                          />
                        </td>
                        <td>
                          <select 
                            value={returnItems[item.id]?.return_reason || ''}
                            onChange={(e) => handleReasonChange(item.id, e.target.value)}
                            style={{ width: '100%', padding: '6px', border: '1px solid #d1d5db', borderRadius: '4px', fontSize: '12px' }}
                          >
                            <option value="Customer Changed Mind">Customer Changed Mind</option>
                            <option value="Defective / Damaged">Defective / Damaged</option>
                            <option value="Wrong Item Shipped">Wrong Item Shipped</option>
                            <option value="Quality Issue">Quality Issue</option>
                            <option value="Customer Return">Customer Return</option>
                          </select>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ) : returnType === 'WEBSITE' && !halteManualMode ? (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
              <label style={{ fontWeight: '600', fontSize: '13px' }}>
                Select Halte.in Website Order to Return (SR Series):
              </label>
              <button
                type="button"
                onClick={() => setHalteManualMode(true)}
                style={{ background: 'none', border: 'none', color: '#2563eb', fontSize: '12px', fontWeight: 600, cursor: 'pointer' }}
              >
                Enter SKU Manually Instead
              </button>
            </div>
            <input
              type="text"
              placeholder="Filter Halte.in orders by Order ID, Customer Name, Phone..."
              value={halteSearch}
              onChange={(e) => setHalteSearch(e.target.value)}
              style={{ width: '100%', padding: '8px 10px', borderRadius: '6px', border: '1px solid #d1d5db', fontSize: '12px', marginBottom: '8px' }}
            />
            <select
              value={selectedHalteOrderId}
              onChange={(e) => setSelectedHalteOrderId(e.target.value)}
              style={{ width: '100%', padding: '10px', borderRadius: '6px', border: '1px solid #d1d5db', fontSize: '13px' }}
            >
              <option value="">-- Select a Halte.in Website Order --</option>
              {halteOrders
                .filter(o => {
                  const q = halteSearch.trim().toLowerCase();
                  if (!q) return true;
                  return (
                    String(o.order_id).includes(q) ||
                    (o.customer_name || '').toLowerCase().includes(q) ||
                    (o.customer_phone || '').toLowerCase().includes(q)
                  );
                })
                .map(o => (
                  <option key={o.order_id} value={o.order_id}>
                    #{o.order_id} ({o.order_state}) - {o.customer_name || 'Website Customer'} - ₹{Number(o.total_amount || 0).toFixed(0)}
                  </option>
                ))}
            </select>

            {selectedHalteOrder && (
              <div style={{ marginTop: '16px' }}>
                <h4 style={{ marginBottom: '10px', fontSize: '14px', fontWeight: 600 }}>Website Order Items to Return:</h4>
                <table className={styles.table} style={{ border: '1px solid #e5e7eb' }}>
                  <thead>
                    <tr>
                      <th>Product</th>
                      <th style={{ textAlign: 'center' }}>Ordered Qty</th>
                      <th style={{ textAlign: 'center' }}>Return Qty</th>
                      <th>Return Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(selectedHalteOrder.items || []).map((it, idx) => (
                      <tr key={idx}>
                        <td>
                          <div><strong>{it.product_title || it.sku}</strong></div>
                          <small style={{ color: '#6b7280' }}>SKU: {it.sku} | Price: ₹{Number(it.price_at_purchase || 0).toFixed(0)}</small>
                        </td>
                        <td style={{ textAlign: 'center' }}>{it.quantity || 1}</td>
                        <td style={{ textAlign: 'center' }}>
                          <input
                            type="number"
                            min="0"
                            max={it.quantity || 1}
                            value={halteItemQuantities[idx]?.returned_quantity ?? (it.quantity || 1)}
                            onChange={(e) => setHalteItemQuantities(prev => ({
                              ...prev,
                              [idx]: {
                                ...(prev[idx] || {}),
                                returned_quantity: Math.min(Math.max(0, parseInt(e.target.value || 0)), it.quantity || 1)
                              }
                            }))}
                            style={{ width: '70px', padding: '6px', border: '1px solid #d1d5db', borderRadius: '4px', textAlign: 'center' }}
                          />
                        </td>
                        <td>
                          <select
                            value={halteItemQuantities[idx]?.return_reason || 'Customer Return'}
                            onChange={(e) => setHalteItemQuantities(prev => ({
                              ...prev,
                              [idx]: { ...(prev[idx] || {}), return_reason: e.target.value }
                            }))}
                            style={{ width: '100%', padding: '6px', border: '1px solid #d1d5db', borderRadius: '4px', fontSize: '12px' }}
                          >
                            <option value="Customer Return">Customer Return</option>
                            <option value="Undeliverable / RTO">Undeliverable / RTO</option>
                            <option value="Defective / Damaged">Defective / Damaged</option>
                            <option value="Wrong Item Shipped">Wrong Item Shipped</option>
                            <option value="Customer Changed Mind">Customer Changed Mind</option>
                          </select>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ) : (
          /* Amazon or Manual Website Return Entry */
          <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            {returnType === 'WEBSITE' && (
              <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  onClick={() => setHalteManualMode(false)}
                  style={{ background: 'none', border: 'none', color: '#2563eb', fontSize: '12px', fontWeight: 600, cursor: 'pointer' }}
                >
                  Select from Halte.in Orders Instead
                </button>
              </div>
            )}
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px' }}>
              <div>
                <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '4px' }}>
                  {returnType === 'WEBSITE' ? 'Halte.in Order ID:' : 'Amazon Order ID:'}
                </label>
                <input
                  type="text"
                  placeholder="e.g. 408-1234567-8901234"
                  value={amazonOrderId}
                  onChange={(e) => setAmazonOrderId(e.target.value)}
                  style={{ width: '100%', padding: '8px 10px', borderRadius: '5px', border: '1px solid #d1d5db', fontSize: '13px' }}
                />
              </div>
              <div>
                <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '4px' }}>Customer State / Place of Supply:</label>
                <input
                  type="text"
                  placeholder="e.g. Haryana / Chandigarh / Delhi"
                  value={amazonCustomerState}
                  onChange={(e) => setAmazonCustomerState(e.target.value)}
                  style={{ width: '100%', padding: '8px 10px', borderRadius: '5px', border: '1px solid #d1d5db', fontSize: '13px' }}
                />
              </div>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: '1fr 2fr', gap: '12px' }}>
              <div>
                <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '4px' }}>SKU *:</label>
                <input
                  type="text"
                  placeholder="e.g. LG0831"
                  value={amazonSku}
                  onChange={(e) => setAmazonSku(e.target.value)}
                  style={{ width: '100%', padding: '8px 10px', borderRadius: '5px', border: '1px solid #d1d5db', fontSize: '13px' }}
                />
              </div>
              <div>
                <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '4px' }}>Product Description / Name:</label>
                <input
                  type="text"
                  placeholder="Product Name"
                  value={amazonProductName}
                  onChange={(e) => setAmazonProductName(e.target.value)}
                  style={{ width: '100%', padding: '8px 10px', borderRadius: '5px', border: '1px solid #d1d5db', fontSize: '13px' }}
                />
              </div>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: '12px' }}>
              <div>
                <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '4px' }}>Return Qty *:</label>
                <input
                  type="number"
                  min="1"
                  value={amazonQty}
                  onChange={(e) => setAmazonQty(e.target.value)}
                  style={{ width: '100%', padding: '8px 10px', borderRadius: '5px', border: '1px solid #d1d5db', fontSize: '13px' }}
                />
              </div>
              <div>
                <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '4px' }}>Unit Price (₹):</label>
                <input
                  type="number"
                  min="0"
                  placeholder="₹ Unit Price"
                  value={amazonUnitPrice}
                  onChange={(e) => setAmazonUnitPrice(e.target.value)}
                  style={{ width: '100%', padding: '8px 10px', borderRadius: '5px', border: '1px solid #d1d5db', fontSize: '13px' }}
                />
              </div>
              <div>
                <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '4px' }}>GST Rate (%):</label>
                <select
                  value={amazonGstRate}
                  onChange={(e) => setAmazonGstRate(e.target.value)}
                  style={{ width: '100%', padding: '8px 10px', borderRadius: '5px', border: '1px solid #d1d5db', fontSize: '13px' }}
                >
                  <option value="0">0%</option>
                  <option value="5">5%</option>
                  <option value="12">12%</option>
                  <option value="18">18%</option>
                  <option value="28">28%</option>
                </select>
              </div>
            </div>

            <div>
              <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, marginBottom: '4px' }}>Return Reason / Remarks:</label>
              <select
                value={amazonReason}
                onChange={(e) => setAmazonReason(e.target.value)}
                style={{ width: '100%', padding: '8px 10px', borderRadius: '5px', border: '1px solid #d1d5db', fontSize: '13px' }}
              >
                <option value="Customer Return">Customer Return</option>
                <option value="Defective / Damaged in Transit">Defective / Damaged in Transit</option>
                <option value="Wrong Item Returned">Wrong Item Returned</option>
                <option value="Undeliverable / RTO">Undeliverable / RTO</option>
                <option value="Customer Rejected">Customer Rejected</option>
              </select>
            </div>
          </div>
        )}

        <div style={{ display: 'flex', gap: '12px', marginTop: '24px', justifyContent: 'flex-end' }}>
          <button 
            type="button"
            onClick={onClose}
            style={{ padding: '8px 18px', background: '#f3f4f6', border: '1px solid #d1d5db', borderRadius: '5px', cursor: 'pointer', fontWeight: 600 }}
          >
            Cancel
          </button>
          <button 
            type="button"
            onClick={() => handleSubmit(false)}
            disabled={creating}
            style={{ padding: '8px 16px', background: '#eff6ff', border: '1px solid #93c5fd', color: '#1e40af', borderRadius: '5px', cursor: 'pointer', fontWeight: 600 }}
          >
            {creating ? 'Saving...' : 'Save Draft'}
          </button>
          <button 
            type="button"
            className={styles.primaryButton}
            onClick={() => handleSubmit(true)}
            disabled={creating}
          >
            {creating ? 'Confirming...' : `Confirm & Generate ${returnType === 'AMAZON' ? 'GGSR' : 'SR'} No.`}
          </button>
        </div>
      </div>
    </div>
  );
}
