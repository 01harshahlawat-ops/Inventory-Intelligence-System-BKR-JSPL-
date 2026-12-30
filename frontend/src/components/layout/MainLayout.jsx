import React, { Suspense, useEffect } from 'react';
import { Outlet, useLocation } from 'react-router-dom';
import Sidebar from './Sidebar';
import Topbar from './Topbar';
import useCompanyStore from '../../stores/useCompanyStore';
import { useAuthStore } from '../../stores/authStore';
import api from '../../services/api';
import { hasFeatureAccess, getFeatureKeyForPath, FEATURE_LABELS } from '../../constants/features';
import styles from './MainLayout.module.css';

const PageLoader = () => (
  <div style={{
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    height: '60vh',
    color: '#64748b',
    fontSize: '14px',
    fontWeight: 500,
    gap: '12px'
  }}>
    <div style={{
      width: '24px',
      height: '24px',
      border: '3px solid #e2e8f0',
      borderTopColor: '#3b82f6',
      borderRadius: '50%',
      animation: 'mainLayoutSpin 0.7s linear infinite'
    }} />
    <span>Loading page...</span>
    <style>{`@keyframes mainLayoutSpin { 0% { transform: rotate(0deg); } 100% { transform: rotate(360deg); } }`}</style>
  </div>
);

const MainLayout = () => {
  const companyId = useCompanyStore((state) => state.companyId);
  const user = useAuthStore((state) => state.user);
  const token = useAuthStore((state) => state.token);
  const location = useLocation();

  useEffect(() => {
    if (!token) return;
    let active = true;
    api.get('/api/auth/me')
      .then((res) => {
        if (active && res.data?.id) {
          useAuthStore.getState().setAuth(res.data, token);
        }
      })
      .catch((err) => {
        if (active && (err.response?.status === 401 || err.response?.status === 403)) {
          useAuthStore.getState().logout();
        }
      });
    return () => { active = false; };
  }, [token, location.pathname]);

  const featureKey = getFeatureKeyForPath(location.pathname);
  const isLocked = !hasFeatureAccess(user, featureKey);

  return (
    <div className={styles.layout}>
      <Sidebar />
      <div className={styles.contentWrapper}>
        <Topbar />
        <main className={styles.main}>
          <div className={styles.pageContent}>
            {isLocked ? (
              <div style={{
                maxWidth: 520,
                margin: '72px auto',
                padding: '28px 32px',
                borderRadius: 12,
                background: 'var(--color-surface, #fff)',
                border: '1px solid #fecaca',
                boxShadow: '0 6px 20px rgba(0,0,0,0.06)',
                textAlign: 'center',
              }}>
                <div style={{ fontSize: 36, marginBottom: 10 }}>🔒</div>
                <h2 style={{ margin: '0 0 8px', color: '#991b1b', fontSize: 20 }}>
                  Feature Locked by Admin
                </h2>
                <p style={{ margin: 0, color: '#475569', fontSize: 14, lineHeight: 1.6 }}>
                  Access to <strong>{FEATURE_LABELS[featureKey] || 'this module'}</strong> is currently restricted for your account.
                  Please ask an Administrator to unlock it from the Admin Panel.
                </p>
              </div>
            ) : (
              <Suspense fallback={<PageLoader />}>
                <Outlet key={companyId} />
              </Suspense>
            )}
          </div>
        </main>
      </div>
    </div>
  );
};

export default MainLayout;
