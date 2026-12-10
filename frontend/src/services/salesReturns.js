import api from './api';
import { normalizeResponse } from '../utils/normalizeResponse';

export const salesReturnsService = {
  getReturns: async (params = {}) => {
    const response = await api.get('/api/sales-returns/', { params });
    return normalizeResponse(response.data);
  },
  getReturnDetail: async (id) => {
    const response = await api.get(`/api/sales-returns/${id}`);
    return normalizeResponse(response.data);
  },
  getNextNumber: async (returnType = 'OFFLINE') => {
    const response = await api.get(`/api/sales-returns/next-number?return_type=${encodeURIComponent(returnType)}`);
    return response.data;
  },
  resequenceSR: async () => {
    const response = await api.post('/api/sales-returns/resequence-sr');
    return normalizeResponse(response.data);
  },
  createDraft: async (data) => {
    const response = await api.post('/api/sales-returns/draft', data);
    return normalizeResponse(response.data);
  },
  completeReturn: async (id, payload = {}) => {
    const body = typeof payload === 'object' && payload !== null ? payload : (payload ? { warehouse_id: payload } : {});
    const response = await api.post(`/api/sales-returns/${id}/complete`, body);
    return normalizeResponse(response.data);
  },
  cancelReturn: async (id) => {
    const response = await api.post(`/api/sales-returns/${id}/cancel`);
    return normalizeResponse(response.data);
  }
};
