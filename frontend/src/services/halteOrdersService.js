import api from './api';

export const halteOrdersService = {
  getStats: async () => {
    const res = await api.get('/api/halte-orders/stats');
    return res.data;
  },

  getDeductContext: async ({ warehouse_id, skus } = {}) => {
    const params = {};
    if (warehouse_id) params.warehouse_id = warehouse_id;
    if (skus && skus.length > 0) params.skus = Array.isArray(skus) ? skus.join(',') : skus;
    const res = await api.get('/api/halte-orders/deduct-context', { params });
    return res.data;
  },

  searchProducts: async ({ q, warehouse_id } = {}) => {
    const params = { q: q || '' };
    if (warehouse_id) params.warehouse_id = warehouse_id;
    const res = await api.get('/api/halte-orders/products/search', { params });
    return res.data;
  },

  getOrders: async (params = {}) => {
    const res = await api.get('/api/halte-orders', { params });
    return res.data;
  },

  syncOrders: async (options = { lookback_days: 30, auto_deduct_paid: false }) => {
    const res = await api.post('/api/halte-orders/sync', options);
    return res.data;
  },

  deductOrder: async (orderId, payload) => {
    const res = await api.post(`/api/halte-orders/${orderId}/deduct`, payload);
    return res.data;
  },

  generateBill: async (orderId, payload) => {
    const res = await api.post(`/api/halte-orders/${orderId}/generate-bill`, payload);
    return res.data;
  },

  batchDeduct: async (payload) => {
    const res = await api.post('/api/halte-orders/batch-deduct', payload);
    return res.data;
  },

  skipOrder: async (orderId) => {
    const res = await api.post(`/api/halte-orders/${orderId}/skip`);
    return res.data;
  }
};

export default halteOrdersService;
