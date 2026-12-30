import api from './api';
import { normalizeResponse } from '../utils/normalizeResponse';

export const adminPanelService = {
  getPanelData: async () => {
    const res = await api.get('/api/users/admin/panel');
    return normalizeResponse(res.data);
  },

  verifyAdminPassword: async (adminPassword) => {
    const res = await api.post('/api/auth/verify-admin', {
      admin_password: adminPassword,
    });
    return normalizeResponse(res.data);
  },

  createUser: async (payload) => {
    const res = await api.post('/api/users/admin/create', payload);
    return normalizeResponse(res.data);
  },

  updateFeatureLocks: async (userId, { locked_features, admin_password }) => {
    const res = await api.put(`/api/users/admin/${userId}/locks`, {
      locked_features,
      admin_password,
    });
    return normalizeResponse(res.data);
  },

  updateUser: async (userId, payload) => {
    const res = await api.put(`/api/users/admin/${userId}`, payload);
    return normalizeResponse(res.data);
  },
};
