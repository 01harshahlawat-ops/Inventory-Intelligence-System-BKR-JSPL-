import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Modal } from '../../../components/Modal/Modal';
import { ConfirmationDialog } from '../../../components/Modal/ConfirmationDialog';
import Button from '../../../components/forms/Button';
import { useOcrPreviewInventory, useOcrConfirmInventory } from '../../../hooks/useInventory';
import { ROUTES } from '../../../constants/routes';
import { useNotificationStore } from '../../../stores/notificationStore';
import useCompanyStore from '../../../stores/useCompanyStore';
import api from '../../../services/api';
import { FiUploadCloud, FiAlertCircle, FiCheckCircle, FiArrowLeft, FiClock, FiPlus, FiSearch, FiX } from 'react-icons/fi';
import styles from './UploadModal.module.css';

const ACCEPTED_TYPES =
  '.csv, .xlsx, .xls, .pdf, .png, .jpg, .jpeg, .webp, .gif, .bmp, .tif, .tiff, application/pdf, text/csv, application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, application/vnd.ms-excel, image/*';

const SkuSearchSelect = ({ value, selectedLabel, suggestions = [], catalog = [], onChange }) => {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [coords, setCoords] = useState({ top: 0, left: 0, width: 320 });
  const wrapRef = useRef(null);
  const inputRef = useRef(null);

  useEffect(() => {
    if (!open) return;
    const updatePosition = () => {
      if (!inputRef.current) return;
      const rect = inputRef.current.getBoundingClientRect();
      const spaceBelow = window.innerHeight - rect.bottom;
      const top = spaceBelow < 220 ? Math.max(8, rect.top - 264) : rect.bottom + 4;
      setCoords({ top, left: rect.left, width: Math.max(rect.width, 320) });
    };
    updatePosition();
    const handleOutside = (e) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target)) {
        setOpen(false);
      }
    };
    const handleKey = (e) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleKey);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleKey);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [open]);

  const filteredCatalog = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return catalog.slice(0, 50);
    const tokens = q.split(/\s+/).filter(Boolean);
    const out = [];
    for (let i = 0; i < catalog.length && out.length < 50; i += 1) {
      const p = catalog[i];
      const hay = `${p.sku || ''} ${p.name || ''} ${p.brand || ''} ${p.barcode || ''}`.toLowerCase();
      if (tokens.every((t) => hay.includes(t))) {
        out.push(p);
      }
    }
    return out;
  }, [catalog, query]);

  const filteredSuggestions = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return suggestions;
    const tokens = q.split(/\s+/).filter(Boolean);
    return suggestions.filter((s) => {
      const hay = `${s.sku || ''} ${s.name || ''}`.toLowerCase();
      return tokens.every((t) => hay.includes(t));
    });
  }, [suggestions, query]);

  const displayText = open ? query : selectedLabel || '';

  return (
    <div ref={wrapRef} className={styles.skuSearchWrap}>
      <div className={styles.skuSearchInputWrap}>
        <FiSearch className={styles.skuSearchIcon} />
        <input
          ref={inputRef}
          type="text"
          value={displayText}
          placeholder="Search SKU, name, brand, code..."
          onFocus={() => {
            setQuery('');
            setOpen(true);
          }}
          onChange={(e) => {
            setQuery(e.target.value);
            if (!open) setOpen(true);
          }}
          className={styles.skuSearchInput}
        />
        {value && !open && (
          <button
            type="button"
            title="Clear SKU mapping"
            onClick={() => {
              onChange('');
              setQuery('');
              setOpen(true);
              inputRef.current?.focus();
            }}
            className={styles.skuClearBtn}
          >
            <FiX />
          </button>
        )}
      </div>

      {open && (
        <div
          className={styles.skuDropdown}
          style={{ top: `${coords.top}px`, left: `${coords.left}px`, width: `${coords.width}px` }}
        >
          {filteredSuggestions.length > 0 && (
            <>
              <div className={styles.skuDropdownGroup}>Suggested Matches</div>
              {filteredSuggestions.map((s) => (
                <div
                  key={`sug-${s.sku}`}
                  className={styles.skuDropdownOption}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    onChange(s.sku);
                    setQuery('');
                    setOpen(false);
                  }}
                >
                  <strong>{s.sku}</strong> — {s.name}
                </div>
              ))}
            </>
          )}
          <div className={styles.skuDropdownGroup}>
            {query.trim() ? `Search Results (${filteredCatalog.length})` : 'Catalog Products (type to filter)'}
          </div>
          {filteredCatalog.length === 0 ? (
            <div className={styles.skuDropdownEmpty}>No matching products found. Click "+ Create" to add one.</div>
          ) : (
            filteredCatalog.map((p) => (
              <div
                key={`cat-${p.id}-${p.sku}`}
                className={styles.skuDropdownOption}
                onMouseDown={(e) => {
                  e.preventDefault();
                  onChange(p.sku);
                  setQuery('');
                  setOpen(false);
                }}
              >
                <strong>{p.sku}</strong> — {p.name}
                {(p.brand || p.barcode) && (
                  <span className={styles.subtext}>
                    {[p.brand, p.barcode ? `Code: ${p.barcode}` : ''].filter(Boolean).join(' · ')}
                  </span>
                )}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
};

export const SmartInventoryUploader = ({
  warehouses = [],
  onCancel,
  onCompleted,
  isModal = false,
  inputId = 'inventory-bot-file-upload',
}) => {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const companyId = useCompanyStore((state) => state.companyId);
  const { addNotification } = useNotificationStore.getState();

  const [file, setFile] = useState(null);
  const [userHint, setUserHint] = useState('');
  const [previewData, setPreviewData] = useState(null);
  const [rows, setRows] = useState([]);
  const [extraCatalog, setExtraCatalog] = useState([]);
  const [selectedWarehouseId, setSelectedWarehouseId] = useState('');
  const [uploadType, setUploadType] = useState('ADD');
  const [referenceId, setReferenceId] = useState('');
  const [submissionKey, setSubmissionKey] = useState('');
  const [notes, setNotes] = useState('');
  const [mergeDuplicates, setMergeDuplicates] = useState(true);
  const [confirmDialogOpen, setConfirmDialogOpen] = useState(false);
  const [completedResult, setCompletedResult] = useState(null);
  const [rowSearch, setRowSearch] = useState('');
  const [rowStatusFilter, setRowStatusFilter] = useState('ALL');
  const [createModalRowIdx, setCreateModalRowIdx] = useState(null);
  const [newProdForm, setNewProdForm] = useState({
    sku: '',
    name: '',
    brand: '',
    barcode: '',
    hsn: '',
    item_rate: '0',
    default_gst_rate: '18',
    unit: 'PIECE',
  });

  const previewMutation = useOcrPreviewInventory();
  const confirmMutation = useOcrConfirmInventory();

  const createProductMutation = useMutation({
    mutationFn: async (payload) => {
      const response = await api.post('/api/products/', payload);
      return response.data;
    },
    onSuccess: (created) => {
      const newEntry = {
        id: created.id,
        sku: created.sku,
        name: created.name,
        stock_by_warehouse: {},
      };
      setExtraCatalog((prev) => [...prev, newEntry]);
      setRows((prev) => {
        const targetRow = createModalRowIdx !== null ? prev[createModalRowIdx] : null;
        const targetExt = (targetRow?.extracted_sku || '').trim().toUpperCase();
        return prev.map((r, i) => {
          const sameUnmatched =
            !r.selectedSku && targetExt && (r.extracted_sku || '').trim().toUpperCase() === targetExt;
          if (i !== createModalRowIdx && !sameUnmatched) return r;
          const q = Number(r.editedQty);
          return {
            ...r,
            selectedSku: created.sku,
            matched_sku: created.sku,
            matched_product_id: created.id,
            matched_product_name: created.name,
            stock_by_warehouse: {},
            included: r.editedQty !== '' && !Number.isNaN(q) && q >= 0,
          };
        });
      });
      queryClient.invalidateQueries({ queryKey: ['products', companyId] });
      addNotification({
        type: 'success',
        title: 'Product Created',
        message: `Created ${created.sku} — ${created.name} and linked to upload.`,
      });
      setCreateModalRowIdx(null);
    },
    onError: (err) => {
      const detail = err?.response?.data?.detail || err.message || 'Failed to create product';
      addNotification({ type: 'error', title: 'Create Product Failed', message: String(detail) });
    },
  });

  const availableWarehouses = useMemo(() => {
    const fromPreview = previewData?.warehouses;
    return Array.isArray(fromPreview) && fromPreview.length > 0 ? fromPreview : warehouses;
  }, [previewData, warehouses]);

  const productCatalog = useMemo(() => {
    const base = Array.isArray(previewData?.products_catalog) ? previewData.products_catalog : [];
    return [...extraCatalog, ...base];
  }, [previewData, extraCatalog]);

  const productBySku = useMemo(() => {
    const map = new Map();
    productCatalog.forEach((p) => {
      if (p.sku) map.set(p.sku.trim().toUpperCase(), p);
    });
    return map;
  }, [productCatalog]);

  const resetAll = () => {
    setFile(null);
    setUserHint('');
    setPreviewData(null);
    setRows([]);
    setExtraCatalog([]);
    setRowSearch('');
    setRowStatusFilter('ALL');
    setCreateModalRowIdx(null);
    setSelectedWarehouseId('');
    setUploadType('ADD');
    setReferenceId('');
    setNotes('');
    setMergeDuplicates(true);
    setConfirmDialogOpen(false);
    setCompletedResult(null);
  };

  const handleFileChange = (e) => {
    if (e.target.files && e.target.files.length > 0) {
      setFile(e.target.files[0]);
      setPreviewData(null);
      setRows([]);
      setCompletedResult(null);
    }
  };

  const handleScanPreview = () => {
    if (!file) return;
    previewMutation.mutate(
      { file, userHint: userHint.trim() || undefined },
      {
        onSuccess: (data) => {
          setPreviewData(data);
          setCompletedResult(null);
          const meta = data?.document_meta || {};
          const whList = Array.isArray(data?.warehouses) && data.warehouses.length > 0 ? data.warehouses : warehouses;

          if (meta.suggested_warehouse_id) {
            setSelectedWarehouseId(String(meta.suggested_warehouse_id));
          } else if (whList.length === 1) {
            setSelectedWarehouseId(String(whList[0].id));
          } else {
            setSelectedWarehouseId('');
          }

          if (meta.detected_mode_hint && ['ADD', 'REPLACE', 'DEDUCT'].includes(meta.detected_mode_hint)) {
            setUploadType(meta.detected_mode_hint);
          } else {
            setUploadType('ADD');
          }

          setReferenceId(
            meta.detected_reference ||
              (data?.filename ? `BOT-${data.filename.replace(/\.[^/.]+$/, '').slice(0, 24)}` : '')
          );
          setSubmissionKey(
            typeof crypto !== 'undefined' && crypto.randomUUID
              ? crypto.randomUUID()
              : `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
          );
          setNotes(meta.summary_notes || userHint.trim() || '');

          const mappedRows = (data?.items || []).map((item) => ({
            ...item,
            included: Boolean(item.matched_sku) && item.quantity !== null && item.quantity >= 0,
            selectedSku: item.matched_sku || '',
            editedQty: item.quantity !== null && item.quantity !== undefined ? item.quantity : '',
          }));
          setRows(mappedRows);
        },
      }
    );
  };

  const updateRow = (idx, patch) => {
    setRows((prev) =>
      prev.map((r, i) => {
        if (i !== idx) return r;
        const next = { ...r, ...patch };
        if (patch.selectedSku !== undefined) {
          const prod = productBySku.get(String(patch.selectedSku || '').trim().toUpperCase());
          next.matched_sku = prod ? prod.sku : null;
          next.matched_product_id = prod ? prod.id : null;
          next.matched_product_name = prod ? prod.name : null;
          next.stock_by_warehouse = prod ? prod.stock_by_warehouse || {} : {};
          if (prod && next.editedQty !== '' && Number(next.editedQty) >= 0) {
            next.included = true;
          }
        }
        return next;
      })
    );
  };

  const selectedRows = useMemo(() => {
    return rows.filter((r) => {
      if (!r.included || !r.selectedSku) return false;
      const q = Number(r.editedQty);
      if (Number.isNaN(q)) return false;
      return uploadType === 'REPLACE' ? q >= 0 : q > 0;
    });
  }, [rows, uploadType]);

  const duplicateSelectedSkus = useMemo(() => {
    const counts = {};
    selectedRows.forEach((r) => {
      const k = r.selectedSku.trim().toUpperCase();
      counts[k] = (counts[k] || 0) + 1;
    });
    return Object.keys(counts).filter((k) => counts[k] > 1);
  }, [selectedRows]);

  const unmatchedCount = useMemo(() => rows.filter((r) => !r.selectedSku).length, [rows]);

  const canConfirm =
    Boolean(selectedWarehouseId) &&
    selectedRows.length > 0 &&
    !(uploadType === 'REPLACE' && duplicateSelectedSkus.length > 0);

  const executeConfirm = () => {
    setConfirmDialogOpen(false);
    confirmMutation.mutate(
      {
        warehouse_id: Number(selectedWarehouseId),
        upload_type: uploadType,
        reference_id: referenceId.trim() || undefined,
        idempotency_key: submissionKey || undefined,
        notes: notes.trim() || undefined,
        filename: previewData?.filename || file?.name,
        merge_duplicates: mergeDuplicates,
        items: selectedRows.map((r) => ({
          sku: r.selectedSku,
          quantity: Math.round(Number(r.editedQty)),
          notes: r.notes || undefined,
        })),
      },
      {
        onSuccess: (data) => {
          if (isModal && onCompleted) {
            resetAll();
            onCompleted(data);
          } else {
            setCompletedResult(data);
            setPreviewData(null);
            setRows([]);
            setFile(null);
          }
        },
      }
    );
  };

  const handleConfirmClick = () => {
    if (!canConfirm) return;
    if (uploadType === 'REPLACE') {
      setConfirmDialogOpen(true);
    } else {
      executeConfirm();
    }
  };

  const getStockNumbers = (row) => {
    if (!selectedWarehouseId || !row.selectedSku) {
      return { current: null, next: null };
    }
    const prod = productBySku.get(row.selectedSku.trim().toUpperCase());
    const stockMap = prod?.stock_by_warehouse || row.stock_by_warehouse || {};
    const cur = Number(stockMap[String(selectedWarehouseId)] ?? 0);
    const q = Number(row.editedQty);
    if (Number.isNaN(q)) return { current: cur, next: cur };
    let next = cur;
    if (uploadType === 'ADD') next = cur + q;
    else if (uploadType === 'REPLACE') next = q;
    else if (uploadType === 'DEDUCT') next = cur - q;
    return { current: cur, next };
  };

  const openCreateProductModal = (idx, row) => {
    const extSku = (row.extracted_sku || '').trim().toUpperCase();
    const looksLikeSku = /^[A-Z]{2}\d{4}/.test(extSku);
    const defaultName =
      row.product_name && row.product_name.trim()
        ? row.product_name.trim()
        : [row.brand, row.item_code || row.extracted_sku].filter(Boolean).join(' ') || extSku;
    setNewProdForm({
      sku: looksLikeSku ? extSku : '',
      name: defaultName,
      brand: row.brand || '',
      barcode: row.item_code || (!looksLikeSku ? row.extracted_sku || '' : ''),
      hsn: '',
      item_rate: '0',
      default_gst_rate: '18',
      unit: 'PIECE',
    });
    setCreateModalRowIdx(idx);
  };

  const handleCreateProductSubmit = (e) => {
    e.preventDefault();
    const skuClean = newProdForm.sku.trim().toUpperCase();
    const nameClean = newProdForm.name.trim();
    if (!skuClean || !nameClean) return;
    createProductMutation.mutate({
      sku: skuClean,
      name: nameClean,
      brand: newProdForm.brand.trim() || null,
      barcode: newProdForm.barcode.trim() || null,
      hsn: newProdForm.hsn.trim() || null,
      item_rate: Number(newProdForm.item_rate) || 0,
      default_gst_rate: newProdForm.default_gst_rate !== '' ? Number(newProdForm.default_gst_rate) : null,
      unit: newProdForm.unit.trim() || 'PIECE',
      status: 'Active',
    });
  };

  const selectedWarehouseObj = availableWarehouses.find((w) => String(w.id) === String(selectedWarehouseId));

  if (completedResult) {
    return (
      <div className={styles.container}>
        <div className={styles.metaBanner} style={{ borderColor: 'rgba(16, 185, 129, 0.35)', background: 'rgba(16, 185, 129, 0.08)' }}>
          <span style={{ display: 'flex', alignItems: 'center', gap: '8px', fontWeight: 600, color: '#047857' }}>
            <FiCheckCircle /> {completedResult.message || 'Inventory updated and logged in Inventory History.'}
          </span>
          {completedResult.reference_id && (
            <span><strong>Reference ID:</strong> {completedResult.reference_id}</span>
          )}
        </div>
        <div className={styles.actions}>
          <Button variant="secondary" onClick={() => navigate(ROUTES.INVENTORY_HISTORY)}>
            <FiClock style={{ marginRight: '6px' }} /> View in Inventory History
          </Button>
          <Button variant="primary" onClick={resetAll}>
            Upload Another File
          </Button>
        </div>
      </div>
    );
  }

  return (
    <>
      <div className={styles.container}>
        {!previewData ? (
          <>
            <div className={styles.fileUpload}>
              <input
                type="file"
                id={inputId}
                accept={ACCEPTED_TYPES}
                onChange={handleFileChange}
                className={styles.hiddenInput}
              />
              <label htmlFor={inputId} className={styles.dropzone}>
                <FiUploadCloud className={styles.uploadIcon} />
                <span className={styles.uploadText}>
                  {file ? file.name : 'Click to upload Excel (.xlsx), CSV, PDF, or Handwritten / Printed Photo'}
                </span>
                <span className={styles.subtext}>
                  Automatically extracts SKUs and quantities, checks current warehouse stock, and asks you to confirm before saving
                </span>
              </label>
            </div>

            <div className={styles.hintRow}>
              <label htmlFor={`${inputId}-hint`}>Optional Note about this File (helpful for handwritten sheets or custom columns)</label>
              <input
                id={`${inputId}-hint`}
                type="text"
                value={userHint}
                onChange={(e) => setUserHint(e.target.value)}
                placeholder="e.g., '2nd column is closing stock for Chandigarh warehouse' or 'handwritten inward slip'"
                className={styles.input}
              />
            </div>

            <div className={styles.actions}>
              {onCancel && (
                <Button variant="secondary" onClick={onCancel} disabled={previewMutation.isPending}>
                  Cancel
                </Button>
              )}
              <Button variant="primary" onClick={handleScanPreview} disabled={!file} isLoading={previewMutation.isPending}>
                {previewMutation.isPending ? 'Reading Inventory Document...' : 'Scan & Preview Inventory'}
              </Button>
            </div>
          </>
        ) : (
          <>
            <div className={styles.metaBanner}>
              <span><strong>File:</strong> {previewData.filename}</span>
              <span><strong>Parser:</strong> {previewData.source_method === 'document_scanner' ? 'Smart Document Reader' : 'Spreadsheet Parser'}</span>
              {previewData.document_meta?.detected_warehouse && (
                <span><strong>Detected Location Clue:</strong> {previewData.document_meta.detected_warehouse}</span>
              )}
              {previewData.document_meta?.detected_date && (
                <span><strong>Detected Date:</strong> {previewData.document_meta.detected_date}</span>
              )}
            </div>

            <div className={styles.previewStats}>
              <div className={styles.statBox}>
                <span className={styles.statLabel}>Extracted Lines</span>
                <span className={styles.statValue}>{rows.length}</span>
              </div>
              <div className={styles.statBox}>
                <span className={styles.statLabel}>Ready to Apply</span>
                <span className={`${styles.statValue} ${styles.success}`}>{selectedRows.length}</span>
              </div>
              <div className={styles.statBox}>
                <span className={styles.statLabel}>Needs SKU Mapping</span>
                <span className={`${styles.statValue} ${unmatchedCount > 0 ? styles.error : styles.success}`}>{unmatchedCount}</span>
              </div>
            </div>

            <div className={styles.questionsGrid}>
              <div className={styles.field}>
                <label htmlFor={`${inputId}-wh`}>1. Which warehouse should this inventory update apply to?</label>
                <select
                  id={`${inputId}-wh`}
                  value={selectedWarehouseId}
                  onChange={(e) => setSelectedWarehouseId(e.target.value)}
                  className={styles.input}
                >
                  <option value="">-- Select Warehouse --</option>
                  {availableWarehouses.map((wh) => (
                    <option key={wh.id} value={String(wh.id)}>
                      {wh.name} {wh.code ? `(${wh.code})` : ''}
                    </option>
                  ))}
                </select>
              </div>

              <div className={styles.field}>
                <label>2. How should these quantities be applied?</label>
                <div className={styles.radioGroup}>
                  <label className={styles.radio}>
                    <input type="radio" name={`${inputId}-type`} value="ADD" checked={uploadType === 'ADD'} onChange={() => setUploadType('ADD')} />
                    <span>Add to Existing Stock (Inward / Restock)</span>
                  </label>
                  <label className={styles.radio}>
                    <input type="radio" name={`${inputId}-type`} value="REPLACE" checked={uploadType === 'REPLACE'} onChange={() => setUploadType('REPLACE')} />
                    <span className={styles.warningText}>Replace On-Hand Count (Physical Stocktake)</span>
                  </label>
                  <label className={styles.radio}>
                    <input type="radio" name={`${inputId}-type`} value="DEDUCT" checked={uploadType === 'DEDUCT'} onChange={() => setUploadType('DEDUCT')} />
                    <span>Deduct from Stock (Dispatch / Write-off)</span>
                  </label>
                </div>
              </div>

              <div className={styles.field}>
                <label htmlFor={`${inputId}-ref`}>3. Reference ID & Notes (saved in Inventory History)</label>
                <input
                  id={`${inputId}-ref`}
                  type="text"
                  value={referenceId}
                  onChange={(e) => setReferenceId(e.target.value)}
                  placeholder="e.g., STOCKTAKE-DEC-05"
                  className={styles.input}
                />
                <input
                  type="text"
                  value={notes}
                  onChange={(e) => setNotes(e.target.value)}
                  placeholder="Optional notes for Inventory History..."
                  className={styles.input}
                />
              </div>
            </div>

            {duplicateSelectedSkus.length > 0 && (
              <div className={styles.errorsList}>
                <h5><FiAlertCircle /> Duplicate SKUs Found ({duplicateSelectedSkus.join(', ')})</h5>
                {uploadType === 'REPLACE' ? (
                  <p style={{ margin: 0, fontSize: '0.85rem' }}>
                    In <strong>Replace</strong> mode, please keep only one row per SKU before confirming.
                  </p>
                ) : (
                  <label className={styles.radio} style={{ marginTop: '4px' }}>
                    <input
                      type="checkbox"
                      checked={mergeDuplicates}
                      onChange={(e) => setMergeDuplicates(e.target.checked)}
                    />
                    <span>Combine (sum) duplicate SKU rows into one entry for {uploadType}</span>
                  </label>
                )}
              </div>
            )}

            <div className={styles.tableFilterBar}>
              <input
                type="text"
                value={rowSearch}
                onChange={(e) => setRowSearch(e.target.value)}
                placeholder="Search extracted rows by SKU, item code, name, or notes..."
                className={styles.input}
                style={{ flex: 1, minWidth: '220px' }}
              />
              <select
                value={rowStatusFilter}
                onChange={(e) => setRowStatusFilter(e.target.value)}
                className={styles.input}
              >
                <option value="ALL">All Rows ({rows.length})</option>
                <option value="UNMATCHED">Needs SKU Mapping ({unmatchedCount})</option>
                <option value="MATCHED">Ready / Mapped ({rows.length - unmatchedCount})</option>
              </select>
            </div>

            <div className={styles.tableWrapper}>
              <table className={styles.previewTable}>
                <thead>
                  <tr>
                    <th>Apply</th>
                    <th>Detected Text / Item</th>
                    <th>Matched System SKU (Strict Variant)</th>
                    <th>Qty</th>
                    <th>Warehouse Stock ({selectedWarehouseObj?.code || 'Select WH'})</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row, idx) => {
                    if (rowStatusFilter === 'UNMATCHED' && row.selectedSku) return null;
                    if (rowStatusFilter === 'MATCHED' && !row.selectedSku) return null;
                    if (rowSearch.trim()) {
                      const q = rowSearch.trim().toLowerCase();
                      const hay = `${row.raw_text || ''} ${row.extracted_sku || ''} ${row.selectedSku || ''} ${row.matched_product_name || ''} ${row.product_name || ''} ${row.notes || ''}`.toLowerCase();
                      if (!hay.includes(q)) return null;
                    }
                    const isUnmatched = !row.selectedSku;
                    const isDup = row.selectedSku && duplicateSelectedSkus.includes(row.selectedSku.trim().toUpperCase());
                    const { current, next } = getStockNumbers(row);
                    const matchedProd = row.selectedSku ? productBySku.get(row.selectedSku.trim().toUpperCase()) : null;
                    const selectedLabel = matchedProd
                      ? `${matchedProd.sku} — ${matchedProd.name}`
                      : row.selectedSku || '';
                    return (
                      <tr
                        key={row.row_index || idx}
                        className={isUnmatched ? styles.unmatchedRow : isDup ? styles.duplicateRow : ''}
                      >
                        <td>
                          <input
                            type="checkbox"
                            checked={Boolean(row.included)}
                            disabled={!row.selectedSku}
                            onChange={(e) => updateRow(idx, { included: e.target.checked })}
                          />
                        </td>
                        <td>
                          <div>{row.raw_text || row.extracted_sku || '—'}</div>
                          {(row.product_name || row.notes) && (
                            <span className={styles.subtext}>
                              {[row.product_name, row.notes].filter(Boolean).join(' · ')}
                            </span>
                          )}
                        </td>
                        <td>
                          <div style={{ display: 'flex', gap: '6px', alignItems: 'center' }}>
                            <SkuSearchSelect
                              value={row.selectedSku}
                              selectedLabel={selectedLabel}
                              suggestions={row.suggested_skus || []}
                              catalog={productCatalog}
                              onChange={(sku) => updateRow(idx, { selectedSku: sku })}
                            />
                            {isUnmatched && (
                              <button
                                type="button"
                                onClick={() => openCreateProductModal(idx, row)}
                                title="Create new product with this SKU without leaving this page"
                                style={{
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  gap: '4px',
                                  whiteSpace: 'nowrap',
                                  padding: '5px 9px',
                                  borderRadius: '6px',
                                  border: '1px solid #2563eb',
                                  background: '#eff6ff',
                                  color: '#1d4ed8',
                                  fontSize: '0.78rem',
                                  fontWeight: 600,
                                  cursor: 'pointer',
                                }}
                              >
                                <FiPlus /> Create
                              </button>
                            )}
                          </div>
                        </td>
                        <td>
                          <input
                            type="number"
                            min={uploadType === 'REPLACE' ? 0 : 1}
                            value={row.editedQty}
                            onChange={(e) => updateRow(idx, { editedQty: e.target.value })}
                            className={styles.qtyInput}
                          />
                        </td>
                        <td>
                          {current === null ? (
                            <span className={styles.subtext}>Select warehouse & SKU</span>
                          ) : (
                            <span>
                              {current} &rarr; <strong>{next}</strong>
                            </span>
                          )}
                        </td>
                        <td>
                          {isUnmatched ? (
                            <span className={`${styles.badge} ${styles.badgeWarn}`}>Map SKU</span>
                          ) : row.confidence === 'low' ? (
                            <span className={`${styles.badge} ${styles.badgeInfo}`}>Verify Qty</span>
                          ) : (
                            <span className={`${styles.badge} ${styles.badgeOk}`}>
                              <FiCheckCircle style={{ verticalAlign: 'middle', marginRight: '3px' }} />
                              Ready
                            </span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className={styles.actions}>
              <Button
                variant="secondary"
                onClick={() => {
                  setPreviewData(null);
                  setRows([]);
                }}
                disabled={confirmMutation.isPending}
              >
                <FiArrowLeft style={{ marginRight: '6px' }} /> Upload Different File
              </Button>
              <Button
                variant="primary"
                onClick={handleConfirmClick}
                disabled={!canConfirm}
                isLoading={confirmMutation.isPending}
              >
                Confirm & Update {selectedRows.length} SKU(s)
              </Button>
            </div>
          </>
        )}
      </div>

      <ConfirmationDialog
        isOpen={confirmDialogOpen}
        onClose={() => setConfirmDialogOpen(false)}
        onConfirm={executeConfirm}
        title="Confirm Stock Replacement"
        message={`You are about to set exact stock counts for ${selectedRows.length} SKU(s) in ${selectedWarehouseObj?.name || 'the selected warehouse'}. Confirm to proceed?`}
        confirmText="Yes, Update Stock"
        isDanger={true}
      />

      <Modal
        isOpen={createModalRowIdx !== null}
        onClose={() => setCreateModalRowIdx(null)}
        title="Create New Product Inline"
        maxWidth="520px"
      >
        <form onSubmit={handleCreateProductSubmit} className={styles.container}>
          <div className={styles.field}>
            <label htmlFor="inline-prod-sku">SKU Code *</label>
            <input
              id="inline-prod-sku"
              type="text"
              required
              value={newProdForm.sku}
              onChange={(e) => setNewProdForm((f) => ({ ...f, sku: e.target.value }))}
              placeholder="e.g., LG1195 or 18970"
              className={styles.input}
            />
          </div>

          <div className={styles.field}>
            <label htmlFor="inline-prod-name">Product Name *</label>
            <input
              id="inline-prod-name"
              type="text"
              required
              value={newProdForm.name}
              onChange={(e) => setNewProdForm((f) => ({ ...f, name: e.target.value }))}
              placeholder="e.g., GARDENA 18970 Hose Connector"
              className={styles.input}
            />
          </div>

          <div className={styles.options}>
            <div className={styles.field}>
              <label htmlFor="inline-prod-brand">Brand</label>
              <input
                id="inline-prod-brand"
                type="text"
                value={newProdForm.brand}
                onChange={(e) => setNewProdForm((f) => ({ ...f, brand: e.target.value }))}
                placeholder="e.g., GARDENA"
                className={styles.input}
              />
            </div>
            <div className={styles.field}>
              <label htmlFor="inline-prod-barcode">Item Code / Barcode</label>
              <input
                id="inline-prod-barcode"
                type="text"
                value={newProdForm.barcode}
                onChange={(e) => setNewProdForm((f) => ({ ...f, barcode: e.target.value }))}
                placeholder="Optional part/item code"
                className={styles.input}
              />
            </div>
            <div className={styles.field}>
              <label htmlFor="inline-prod-hsn">HSN Code</label>
              <input
                id="inline-prod-hsn"
                type="text"
                value={newProdForm.hsn}
                onChange={(e) => setNewProdForm((f) => ({ ...f, hsn: e.target.value }))}
                placeholder="e.g., 84248200"
                className={styles.input}
              />
            </div>
            <div className={styles.field}>
              <label htmlFor="inline-prod-gst">GST Rate (%)</label>
              <input
                id="inline-prod-gst"
                type="number"
                step="0.01"
                value={newProdForm.default_gst_rate}
                onChange={(e) => setNewProdForm((f) => ({ ...f, default_gst_rate: e.target.value }))}
                className={styles.input}
              />
            </div>
            <div className={styles.field}>
              <label htmlFor="inline-prod-rate">Item Rate</label>
              <input
                id="inline-prod-rate"
                type="number"
                step="0.01"
                value={newProdForm.item_rate}
                onChange={(e) => setNewProdForm((f) => ({ ...f, item_rate: e.target.value }))}
                className={styles.input}
              />
            </div>
            <div className={styles.field}>
              <label htmlFor="inline-prod-unit">Unit</label>
              <input
                id="inline-prod-unit"
                type="text"
                value={newProdForm.unit}
                onChange={(e) => setNewProdForm((f) => ({ ...f, unit: e.target.value }))}
                className={styles.input}
              />
            </div>
          </div>

          <div className={styles.actions}>
            <Button
              variant="secondary"
              type="button"
              onClick={() => setCreateModalRowIdx(null)}
              disabled={createProductMutation.isPending}
            >
              Cancel
            </Button>
            <Button
              variant="primary"
              type="submit"
              isLoading={createProductMutation.isPending}
            >
              Create & Map to Upload
            </Button>
          </div>
        </form>
      </Modal>
    </>
  );
};
