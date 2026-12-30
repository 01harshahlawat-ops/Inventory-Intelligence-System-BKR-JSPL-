import React, { useEffect, useMemo, useState } from 'react';
import PageContainer from '../../components/layout/PageContainer';
import { adminPanelService } from '../../services/adminPanel';
import { useNotificationStore } from '../../stores/notificationStore';
import { useAuthStore } from '../../stores/authStore';
import { isUserAdmin } from '../../constants/features';
import {
  FiShield,
  FiUserPlus,
  FiLock,
  FiUnlock,
  FiKey,
  FiCheckCircle,
  FiSearch,
  FiSave,
  FiRefreshCw,
  FiEdit2,
  FiUserCheck,
  FiUserX,
} from 'react-icons/fi';
import styles from './AdminPanel.module.css';

const AdminPanel = () => {
  const { user: currentUser } = useAuthStore();
  const addNotification = useNotificationStore((s) => s.addNotification);

  const [loading, setLoading] = useState(true);
  const [users, setUsers] = useState([]);
  const [companies, setCompanies] = useState([]);
  const [roles, setRoles] = useState(['Cashier', 'Manager', 'Operator', 'Viewer', 'Admin']);
  const [featureCatalog, setFeatureCatalog] = useState([]);
  const [cashierDefaultLocks, setCashierDefaultLocks] = useState([]);

  // Existing Admin Verification state (in-memory only)
  const [adminPassword, setAdminPassword] = useState('');
  const [adminVerified, setAdminVerified] = useState(false);
  const [verifyingAdmin, setVerifyingAdmin] = useState(false);

  // User selection & live lock editing
  const [userSearch, setUserSearch] = useState('');
  const [selectedUserId, setSelectedUserId] = useState(null);
  const [draftLocks, setDraftLocks] = useState([]);
  const [savingLocks, setSavingLocks] = useState(false);

  // Add New User modal state
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [creatingUser, setCreatingUser] = useState(false);
  const [newUserForm, setNewUserForm] = useState({
    full_name: '',
    username: '',
    password: '',
    role: 'Cashier',
    company_ids: [2, 3],
    use_cashier_preset: true,
    admin_password: '',
  });

  // Edit user / reset password modal
  const [editingUser, setEditingUser] = useState(null);
  const [savingEditUser, setSavingEditUser] = useState(false);
  const [editUserForm, setEditUserForm] = useState({
    full_name: '',
    role: 'Cashier',
    is_active: true,
    company_ids: [],
    new_password: '',
    admin_password: '',
  });

  const loadPanel = async () => {
    setLoading(true);
    try {
      const data = await adminPanelService.getPanelData();
      const loadedUsers = data.users || [];
      setUsers(loadedUsers);
      setCompanies(data.companies || []);
      if (data.roles) setRoles(data.roles);
      setFeatureCatalog(data.feature_catalog || []);
      setCashierDefaultLocks(data.cashier_default_locks || []);

      if (loadedUsers.length > 0) {
        const existingSel = loadedUsers.find((u) => u.id === selectedUserId);
        const target =
          existingSel ||
          loadedUsers.find((u) => (u.role || '').toUpperCase() !== 'ADMIN') ||
          loadedUsers[0];
        if (target) {
          setSelectedUserId(target.id);
          setDraftLocks(target.locked_features || []);
        }
      }
    } catch (err) {
      addNotification({
        type: 'error',
        title: 'Admin Panel Error',
        message: err.response?.data?.detail || err.message || 'Failed to load admin panel.',
      });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadPanel();
  }, []);

  const selectedUser = useMemo(
    () => users.find((u) => u.id === selectedUserId) || null,
    [users, selectedUserId]
  );

  useEffect(() => {
    if (selectedUser) {
      setDraftLocks(selectedUser.locked_features || []);
    }
  }, [selectedUser?.id]);

  const filteredUsers = useMemo(() => {
    const q = userSearch.trim().toLowerCase();
    if (!q) return users;
    return users.filter(
      (u) =>
        (u.username || '').toLowerCase().includes(q) ||
        (u.full_name || '').toLowerCase().includes(q) ||
        (u.role || '').toLowerCase().includes(q)
    );
  }, [users, userSearch]);

  const groupedFeatures = useMemo(() => {
    const groups = {};
    featureCatalog.forEach((f) => {
      const cat = f.category || 'Other';
      if (!groups[cat]) groups[cat] = [];
      groups[cat].push(f);
    });
    return groups;
  }, [featureCatalog]);

  const hasUnsavedLockChanges = useMemo(() => {
    if (!selectedUser) return false;
    const a = [...(selectedUser.locked_features || [])].sort().join(',');
    const b = [...(draftLocks || [])].sort().join(',');
    return a !== b;
  }, [selectedUser, draftLocks]);

  const handleVerifyAdmin = async (e) => {
    e?.preventDefault();
    if (!adminPassword.trim()) {
      addNotification({ type: 'error', message: 'Enter existing admin verification password.' });
      return;
    }
    setVerifyingAdmin(true);
    try {
      await adminPanelService.verifyAdminPassword(adminPassword.trim());
      setAdminVerified(true);
      addNotification({ type: 'success', message: 'Existing Admin verified! You can now add users and lock/unlock features.' });
    } catch (err) {
      setAdminVerified(false);
      addNotification({
        type: 'error',
        message: err.response?.data?.detail || 'Invalid admin verification password.',
      });
    } finally {
      setVerifyingAdmin(false);
    }
  };

  const ensureAdminPassForAction = (inlinePass = '') => {
    const pass = (inlinePass || adminPassword || '').trim();
    if (!pass) {
      addNotification({
        type: 'error',
        title: 'Admin Verification Required',
        message: 'Please enter the existing Admin Password first.',
      });
      return null;
    }
    return pass;
  };

  const toggleFeatureLock = (key) => {
    if (!selectedUser || isUserAdmin(selectedUser)) return;
    setDraftLocks((prev) =>
      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]
    );
  };

  const handleSaveLocks = async () => {
    if (!selectedUser) return;
    const pass = ensureAdminPassForAction();
    if (!pass) return;
    setSavingLocks(true);
    try {
      const res = await adminPanelService.updateFeatureLocks(selectedUser.id, {
        locked_features: draftLocks,
        admin_password: pass,
      });
      setAdminVerified(true);
      setUsers((prev) => prev.map((u) => (u.id === res.user.id ? res.user : u)));
      setDraftLocks(res.user.locked_features || []);
      addNotification({ type: 'success', message: res.message });
    } catch (err) {
      if (err.response?.status === 403) setAdminVerified(false);
      addNotification({
        type: 'error',
        message: err.response?.data?.detail || 'Failed to update feature locks.',
      });
    } finally {
      setSavingLocks(false);
    }
  };

  const openCreateModal = () => {
    setNewUserForm({
      full_name: '',
      username: '',
      password: '',
      role: 'Cashier',
      company_ids: companies.map((c) => c.id),
      use_cashier_preset: true,
      admin_password: adminPassword || '',
    });
    setShowCreateModal(true);
  };

  const handleCreateUser = async (e) => {
    e.preventDefault();
    const pass = ensureAdminPassForAction(newUserForm.admin_password);
    if (!pass) return;
    setCreatingUser(true);
    try {
      const isCashier = (newUserForm.role || '').toUpperCase() === 'CASHIER';
      const payload = {
        full_name: newUserForm.full_name.trim(),
        username: newUserForm.username.trim().toLowerCase(),
        password: newUserForm.password,
        role: newUserForm.role,
        company_ids: newUserForm.company_ids,
        locked_features:
          isCashier && newUserForm.use_cashier_preset
            ? cashierDefaultLocks
            : [],
        admin_password: pass,
      };
      const res = await adminPanelService.createUser(payload);
      setAdminPassword(pass);
      setAdminVerified(true);
      setUsers((prev) => [...prev, res.user]);
      setSelectedUserId(res.user.id);
      setDraftLocks(res.user.locked_features || []);
      setShowCreateModal(false);
      addNotification({ type: 'success', message: res.message });
    } catch (err) {
      addNotification({
        type: 'error',
        message: err.response?.data?.detail || 'Failed to create user.',
      });
    } finally {
      setCreatingUser(false);
    }
  };

  const openEditUserModal = (u) => {
    setEditUserForm({
      full_name: u.full_name || '',
      role: u.role || 'Cashier',
      is_active: u.is_active !== false,
      company_ids: u.company_ids || [],
      new_password: '',
      admin_password: adminPassword || '',
    });
    setEditingUser(u);
  };

  const handleUpdateUser = async (e) => {
    e.preventDefault();
    if (!editingUser) return;
    const pass = ensureAdminPassForAction(editUserForm.admin_password);
    if (!pass) return;
    setSavingEditUser(true);
    try {
      const payload = {
        full_name: editUserForm.full_name.trim(),
        role: editUserForm.role,
        is_active: editUserForm.is_active,
        company_ids: editUserForm.company_ids,
        admin_password: pass,
      };
      if (editUserForm.new_password.trim()) {
        payload.new_password = editUserForm.new_password.trim();
      }
      const res = await adminPanelService.updateUser(editingUser.id, payload);
      setAdminPassword(pass);
      setAdminVerified(true);
      setUsers((prev) => prev.map((u) => (u.id === res.user.id ? res.user : u)));
      if (selectedUserId === res.user.id) {
        setDraftLocks(res.user.locked_features || []);
      }
      setEditingUser(null);
      addNotification({ type: 'success', message: res.message });
    } catch (err) {
      addNotification({
        type: 'error',
        message: err.response?.data?.detail || 'Failed to update user.',
      });
    } finally {
      setSavingEditUser(false);
    }
  };

  if (!isUserAdmin(currentUser)) {
    return (
      <PageContainer title="Admin Panel">
        <div className={styles.lockedCard}>
          <FiShield size={36} color="#dc2626" />
          <h2>Admin Access Only</h2>
          <p>Only Admin users can manage users and lock/unlock features.</p>
        </div>
      </PageContainer>
    );
  }

  return (
    <PageContainer
      title="Admin Panel — Users & Feature Access"
      actions={
        <div style={{ display: 'flex', gap: '10px' }}>
          <button type="button" className={styles.secondaryBtn} onClick={loadPanel} disabled={loading}>
            <FiRefreshCw size={14} /> Refresh
          </button>
          <button type="button" className={styles.primaryBtn} onClick={openCreateModal}>
            <FiUserPlus size={15} /> Add New User
          </button>
        </div>
      }
    >
      {/* Top Bar: Existing Admin Password Verification */}
      <form className={styles.verifyBar} onSubmit={handleVerifyAdmin}>
        <div className={styles.verifyInfo}>
          <FiShield size={18} color={adminVerified ? '#16a34a' : '#4f46e5'} />
          <div>
            <strong>Existing Admin Verification</strong>
            <span>
              {adminVerified
                ? 'Verified for this session — ready to create users and lock/unlock features.'
                : 'Enter the existing Admin Action Password before creating users or changing feature locks.'}
            </span>
          </div>
        </div>
        <div className={styles.verifyControls}>
          <div className={styles.passInputWrap}>
            <FiKey size={14} />
            <input
              type="password"
              placeholder="Existing Admin Password"
              value={adminPassword}
              onChange={(e) => {
                setAdminPassword(e.target.value);
                setAdminVerified(false);
              }}
              className={styles.passInput}
            />
          </div>
          <button type="submit" className={adminVerified ? styles.verifiedBtn : styles.verifyBtn} disabled={verifyingAdmin}>
            {adminVerified ? (
              <>
                <FiCheckCircle size={14} /> Verified
              </>
            ) : verifyingAdmin ? (
              'Verifying...'
            ) : (
              'Verify Admin'
            )}
          </button>
        </div>
      </form>

      <div className={styles.grid}>
        {/* Left: Users List */}
        <div className={styles.usersCol}>
          <div className={styles.panelCard}>
            <div className={styles.panelHeader}>
              <h3>Users ({users.length})</h3>
              <div className={styles.searchBox}>
                <FiSearch size={13} />
                <input
                  type="text"
                  placeholder="Search user or role..."
                  value={userSearch}
                  onChange={(e) => setUserSearch(e.target.value)}
                />
              </div>
            </div>

            {loading ? (
              <div className={styles.emptyMsg}>Loading users...</div>
            ) : filteredUsers.length === 0 ? (
              <div className={styles.emptyMsg}>No matching users found.</div>
            ) : (
              <div className={styles.userList}>
                {filteredUsers.map((u) => {
                  const isSel = u.id === selectedUserId;
                  const adminFlag = isUserAdmin(u);
                  return (
                    <div
                      key={u.id}
                      onClick={() => setSelectedUserId(u.id)}
                      className={`${styles.userItem} ${isSel ? styles.userItemActive : ''}`}
                    >
                      <div className={styles.userTop}>
                        <div>
                          <div className={styles.userName}>
                            {u.full_name || u.username}
                            {u.is_active === false && (
                              <span className={styles.disabledBadge}>Disabled</span>
                            )}
                          </div>
                          <div className={styles.userHandle}>@{u.username}</div>
                        </div>
                        <div className={styles.userBadges}>
                          <span className={adminFlag ? styles.roleAdmin : styles.roleUser}>
                            {u.role}
                          </span>
                          <button
                            type="button"
                            className={styles.iconEditBtn}
                            title="Edit user / Reset password"
                            onClick={(e) => {
                              e.stopPropagation();
                              openEditUserModal(u);
                            }}
                          >
                            <FiEdit2 size={13} />
                          </button>
                        </div>
                      </div>
                      <div className={styles.userMeta}>
                        <span>
                          {(u.companies || []).map((c) => c.code).join(', ') || 'No company'}
                        </span>
                        <span>
                          {adminFlag
                            ? 'Full Admin Access'
                            : `${(u.locked_features || []).length} locked`}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>

        {/* Right: Feature Lock / Unlock Matrix */}
        <div className={styles.featuresCol}>
          <div className={styles.panelCard}>
            {!selectedUser ? (
              <div className={styles.emptyMsg}>Select a user on the left to manage feature access.</div>
            ) : (
              <>
                <div className={styles.matrixHeader}>
                  <div>
                    <h3>
                      Feature Access: {selectedUser.full_name} (@{selectedUser.username})
                    </h3>
                    <p>
                      {isUserAdmin(selectedUser)
                        ? 'Admin users always have all features unlocked.'
                        : `${draftLocks.length} of ${featureCatalog.length} features locked for this ${selectedUser.role}.`}
                    </p>
                  </div>

                  {!isUserAdmin(selectedUser) && (
                    <div className={styles.matrixActions}>
                      <button
                        type="button"
                        className={styles.chipBtn}
                        onClick={() => setDraftLocks([...cashierDefaultLocks])}
                      >
                        Cashier Preset
                      </button>
                      <button
                        type="button"
                        className={styles.chipBtn}
                        onClick={() => setDraftLocks([])}
                      >
                        <FiUnlock size={12} /> Unlock All
                      </button>
                      <button
                        type="button"
                        className={styles.chipBtn}
                        onClick={() => setDraftLocks(featureCatalog.map((f) => f.key))}
                      >
                        <FiLock size={12} /> Lock All
                      </button>
                      <button
                        type="button"
                        className={styles.saveBtn}
                        disabled={!hasUnsavedLockChanges || savingLocks}
                        onClick={handleSaveLocks}
                      >
                        <FiSave size={14} /> {savingLocks ? 'Saving...' : 'Save Locks'}
                      </button>
                    </div>
                  )}
                </div>

                <div className={styles.categoriesWrap}>
                  {Object.entries(groupedFeatures).map(([category, items]) => (
                    <div key={category} className={styles.categoryBlock}>
                      <div className={styles.categoryTitle}>{category}</div>
                      <div className={styles.featureGrid}>
                        {items.map((feat) => {
                          const isLocked =
                            !isUserAdmin(selectedUser) && draftLocks.includes(feat.key);
                          return (
                            <button
                              key={feat.key}
                              type="button"
                              disabled={isUserAdmin(selectedUser)}
                              onClick={() => toggleFeatureLock(feat.key)}
                              className={`${styles.featureCard} ${
                                isLocked ? styles.featureLocked : styles.featureUnlocked
                              }`}
                            >
                              <div className={styles.featureTop}>
                                <span className={styles.featureLabel}>{feat.label}</span>
                                <span className={isLocked ? styles.pillLocked : styles.pillUnlocked}>
                                  {isLocked ? (
                                    <>
                                      <FiLock size={11} /> Locked
                                    </>
                                  ) : (
                                    <>
                                      <FiUnlock size={11} /> Unlocked
                                    </>
                                  )}
                                </span>
                              </div>
                              <div className={styles.featureDesc}>{feat.description}</div>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </div>
        </div>
      </div>

      {/* Add New User Modal */}
      {showCreateModal && (
        <div className={styles.modalBackdrop} onClick={() => setShowCreateModal(false)}>
          <div className={styles.modalBox} onClick={(e) => e.stopPropagation()}>
            <div className={styles.modalHead}>
              <h3><FiUserPlus /> Add New User</h3>
              <button type="button" onClick={() => setShowCreateModal(false)}>×</button>
            </div>
            <form onSubmit={handleCreateUser} className={styles.modalForm}>
              <div className={styles.formRow2}>
                <label>
                  Full Name *
                  <input
                    required
                    value={newUserForm.full_name}
                    onChange={(e) => {
                      const val = e.target.value;
                      setNewUserForm((p) => ({
                        ...p,
                        full_name: val,
                        username:
                          p.username === '' ||
                          p.username === p.full_name.trim().toLowerCase().replace(/\s+/g, '_')
                            ? val.trim().toLowerCase().replace(/\s+/g, '_')
                            : p.username,
                      }));
                    }}
                    placeholder="e.g. Rahul Cashier"
                  />
                </label>
                <label>
                  Username *
                  <input
                    required
                    value={newUserForm.username}
                    onChange={(e) =>
                      setNewUserForm((p) => ({
                        ...p,
                        username: e.target.value.toLowerCase().replace(/\s+/g, '_'),
                      }))
                    }
                    placeholder="e.g. rahul_cashier"
                  />
                </label>
              </div>

              <div className={styles.formRow2}>
                <label>
                  Login Password *
                  <input
                    type="password"
                    required
                    minLength={4}
                    value={newUserForm.password}
                    onChange={(e) => setNewUserForm((p) => ({ ...p, password: e.target.value }))}
                    placeholder="Minimum 4 characters"
                  />
                </label>
                <label>
                  Role *
                  <select
                    value={newUserForm.role}
                    onChange={(e) => setNewUserForm((p) => ({ ...p, role: e.target.value }))}
                  >
                    {roles.map((r) => (
                      <option key={r} value={r}>
                        {r}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <div className={styles.formBlock}>
                <span>Company Access *</span>
                <div className={styles.checkRow}>
                  {companies.map((c) => {
                    const checked = newUserForm.company_ids.includes(c.id);
                    return (
                      <label key={c.id} className={styles.checkPill}>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            setNewUserForm((p) => ({
                              ...p,
                              company_ids: e.target.checked
                                ? [...p.company_ids, c.id]
                                : p.company_ids.filter((id) => id !== c.id),
                            }));
                          }}
                        />
                        <span>{c.code} — {c.name}</span>
                      </label>
                    );
                  })}
                </div>
              </div>

              {(newUserForm.role || '').toUpperCase() === 'CASHIER' && (
                <label className={styles.checkPill}>
                  <input
                    type="checkbox"
                    checked={newUserForm.use_cashier_preset}
                    onChange={(e) =>
                      setNewUserForm((p) => ({ ...p, use_cashier_preset: e.target.checked }))
                    }
                  />
                  <span>
                    Apply Standard Cashier Locks (POS, Challans, Returns, Halte Orders, Inventory unlocked; Accounting, Purchases, Settings, Edit/Cancel Sales locked)
                  </span>
                </label>
              )}

              <label className={styles.adminPassHighlight}>
                Existing Admin Verification Password *
                <input
                  type="password"
                  required
                  value={newUserForm.admin_password}
                  onChange={(e) =>
                    setNewUserForm((p) => ({ ...p, admin_password: e.target.value }))
                  }
                  placeholder="Enter existing admin password (masteruser01)"
                />
              </label>

              <div className={styles.modalFoot}>
                <button
                  type="button"
                  className={styles.secondaryBtn}
                  onClick={() => setShowCreateModal(false)}
                >
                  Cancel
                </button>
                <button type="submit" className={styles.primaryBtn} disabled={creatingUser}>
                  {creatingUser ? 'Creating...' : 'Verify & Create User'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Edit User / Reset Password Modal */}
      {editingUser && (
        <div className={styles.modalBackdrop} onClick={() => setEditingUser(null)}>
          <div className={styles.modalBox} onClick={(e) => e.stopPropagation()}>
            <div className={styles.modalHead}>
              <h3>Edit User: @{editingUser.username}</h3>
              <button type="button" onClick={() => setEditingUser(null)}>×</button>
            </div>
            <form onSubmit={handleUpdateUser} className={styles.modalForm}>
              <div className={styles.formRow2}>
                <label>
                  Full Name
                  <input
                    value={editUserForm.full_name}
                    onChange={(e) =>
                      setEditUserForm((p) => ({ ...p, full_name: e.target.value }))
                    }
                  />
                </label>
                <label>
                  Role
                  <select
                    value={editUserForm.role}
                    onChange={(e) =>
                      setEditUserForm((p) => ({ ...p, role: e.target.value }))
                    }
                  >
                    {roles.map((r) => (
                      <option key={r} value={r}>
                        {r}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <div className={styles.formRow2}>
                <label>
                  Reset Password (leave blank to keep unchanged)
                  <input
                    type="password"
                    value={editUserForm.new_password}
                    onChange={(e) =>
                      setEditUserForm((p) => ({ ...p, new_password: e.target.value }))
                    }
                    placeholder="New password (optional)"
                  />
                </label>
                <label className={styles.statusToggleWrap}>
                  Account Status
                  <button
                    type="button"
                    className={
                      editUserForm.is_active ? styles.activeStateBtn : styles.disabledStateBtn
                    }
                    onClick={() =>
                      setEditUserForm((p) => ({ ...p, is_active: !p.is_active }))
                    }
                  >
                    {editUserForm.is_active ? (
                      <>
                        <FiUserCheck size={14} /> Active (Can Login)
                      </>
                    ) : (
                      <>
                        <FiUserX size={14} /> Disabled (Blocked)
                      </>
                    )}
                  </button>
                </label>
              </div>

              <div className={styles.formBlock}>
                <span>Company Access</span>
                <div className={styles.checkRow}>
                  {companies.map((c) => {
                    const checked = editUserForm.company_ids.includes(c.id);
                    return (
                      <label key={c.id} className={styles.checkPill}>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            setEditUserForm((p) => ({
                              ...p,
                              company_ids: e.target.checked
                                ? [...p.company_ids, c.id]
                                : p.company_ids.filter((id) => id !== c.id),
                            }));
                          }}
                        />
                        <span>{c.code} — {c.name}</span>
                      </label>
                    );
                  })}
                </div>
              </div>

              <label className={styles.adminPassHighlight}>
                Existing Admin Verification Password *
                <input
                  type="password"
                  required
                  value={editUserForm.admin_password}
                  onChange={(e) =>
                    setEditUserForm((p) => ({ ...p, admin_password: e.target.value }))
                  }
                  placeholder="Enter existing admin password"
                />
              </label>

              <div className={styles.modalFoot}>
                <button
                  type="button"
                  className={styles.secondaryBtn}
                  onClick={() => setEditingUser(null)}
                >
                  Cancel
                </button>
                <button type="submit" className={styles.primaryBtn} disabled={savingEditUser}>
                  {savingEditUser ? 'Saving...' : 'Verify & Save Changes'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </PageContainer>
  );
};

export default AdminPanel;
