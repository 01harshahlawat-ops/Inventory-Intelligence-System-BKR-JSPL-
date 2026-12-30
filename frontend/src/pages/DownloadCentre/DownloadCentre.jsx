import React, { useState, useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import PageContainer from '../../components/layout/PageContainer';
import { Card } from '../../components/Card/Card';
import { DataTable, TablePagination } from '../../components/DataTable';
import { StatusBadge } from '../../components/StatusBadge/StatusBadge';
import { SearchBar } from '../../components/forms/SearchBar';
import Button from '../../components/forms/Button';
import { ConfirmationDialog } from '../../components/Modal/ConfirmationDialog';
import { DownloadHistoryModal } from './components/DownloadHistoryModal';
import { useDownloadHistory, saveDownloadMetadata } from '../../hooks/useDownloadHistory';
import useCompanyStore from '../../stores/useCompanyStore';
import { reportsService } from '../../services/reports';
import { ROUTES } from '../../constants/routes';
import api from '../../services/api';
import { 
  FiRefreshCw, FiTrash2, FiEye, FiDownload, FiFileText, 
  FiCheck, FiShoppingBag, FiTruck, FiRotateCcw, FiLayers, FiUpload, FiChevronDown, FiEdit3
} from 'react-icons/fi';
import styles from './DownloadCentre.module.css';

const REPORTS = [
  { id: 'ACCOUNTANT_SALES', label: 'Accountant Sales (Series-Wise)' },
  { id: 'ACCOUNTANT_SALES_CHALLANS', label: 'Sales Challan Register' },
  { id: 'ACCOUNTANT_PURCHASES', label: 'Accountant Purchase Register' },
  { id: 'ACCOUNTANT_INVENTORY', label: 'Closing Stock Register (21-Col)' },
  { id: 'ACCOUNTANT_AMAZON_RETURNS', label: 'Accountant Amazon Returns' },
  { id: 'ACCOUNTANT_SALES_RETURNS', label: 'Accountant POS Returns' },
  { id: 'LOW_STOCK', label: 'Low Stock' },
  { id: 'NEGATIVE_STOCK', label: 'Negative Stock' },
  { id: 'DAILY_REPLENISHMENT', label: 'Daily Replenishment' },
  { id: 'WAREHOUSE_SUMMARY', label: 'Warehouse Summary' },
  { id: 'INVENTORY_VALUATION', label: 'Inventory Valuation' }
];

const REPORT_CATEGORIES = [
  { 
    id: 'sales', 
    label: 'Sales (Series-Wise)', 
    icon: FiFileText,
    title: 'Series-Wise Sales Reports (Accountant 47-Column Format)',
    desc: 'Official tax-formatted sales reports for GST series, Amazon series, and retail series with automatic bill subtotals and grand totals.'
  },
  { 
    id: 'purchases', 
    label: 'Purchase Register', 
    icon: FiShoppingBag,
    title: 'Vendor Purchase Register (Accountant 15-Column HSN Format)',
    desc: 'Comprehensive vendor purchase register with bill-wise GST split (CGST/SGST/IGST), unit costs, payment status, and bill subtotals.'
  },
  { 
    id: 'inventory', 
    label: 'Closing Stock Register', 
    icon: FiLayers,
    title: 'Closing Stock / Inventory Register (Accountant 21-Column Format)',
    desc: 'Official 21-column inventory register with opening stock, purchases, sales, issues, and closing stock valuation at purchase rate.'
  },
  { 
    id: 'amazon_returns', 
    label: 'Amazon Returns', 
    icon: FiTruck,
    title: 'Amazon Customer Returns Register (Accountant 47-Column Format)',
    desc: 'Amazon SP-API return shipments, FC inspection reports, and reverse logistics in official accountant 47-column format.'
  },
  { 
    id: 'amazon_mtr', 
    label: 'Amazon MTR (86-Col)', 
    icon: FiShoppingBag,
    title: 'Amazon Merchant Tax Report (MTR / Logic ERP 86-Column Format)',
    desc: 'Official 86-column Merchant Tax Report filterable by Warehouse/FC series (VSHB, IN, KWZ2, BLR4, BOM5, etc.) with exact Logic ERP account codes and tax breakdown.'
  },
  { 
    id: 'sales_returns', 
    label: 'POS Sales Returns', 
    icon: FiRotateCcw,
    title: 'Offline POS & Website Returns (Accountant 35-Column Format)',
    desc: 'Retail counter and Halte.in website sales returns (SR series), credit notes, and tax reversals formatted for your accountant (excludes Amazon GGSR returns).'
  },
  { 
    id: 'sales_challans', 
    label: 'Sales Challan Register', 
    icon: FiFileText,
    title: 'Sales Challan Register (SCH / CH Series · 45-Column Accountant Format)',
    desc: 'Complete Sales Challan register with customer details, GST split, bill-wise totals, converted invoice references, and grand totals.'
  }
];

const DownloadCentre = () => {
  const navigate = useNavigate();
  const { currentCompany, companyId } = useCompanyStore();
  const companyCode = (currentCompany?.code || '').toUpperCase();
  const isBkr = companyCode === 'BKR' || companyId === 2;
  const isJspl = companyCode === 'JSPL' || companyId === 3;

  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [reportTypeFilter, setReportTypeFilter] = useState('');
  
  const [selectedRecord, setSelectedRecord] = useState(null);
  const [isConfirmClearOpen, setIsConfirmClearOpen] = useState(false);

  // Active Category State
  const [selectedCategory, setSelectedCategory] = useState('sales');

  // Series Report Generator State
  const [selectedSeries, setSelectedSeries] = useState('GST');
  const [customSeries, setCustomSeries] = useState('');
  const [dateFrom, setDateFrom] = useState('2026-10-01');
  const [dateTo, setDateTo] = useState('2027-03-31');
  const [isExporting, setIsExporting] = useState(false);
  const [exportFormat, setExportFormat] = useState(null);
  const [detectedSeriesList, setDetectedSeriesList] = useState([]);

  useEffect(() => {
    reportsService.getSeriesList().then(res => {
      const list = res?.data || (Array.isArray(res) ? res : []);
      if (list && list.length > 0) {
        setDetectedSeriesList(list);
      }
    }).catch(err => console.error('Failed to load detected series:', err));
  }, [companyId]);

  const seriesPresets = React.useMemo(() => {
    if (detectedSeriesList && detectedSeriesList.length > 0) {
      const mapped = detectedSeriesList.map(s => ({
        id: s.id || s.value,
        label: s.label || s.name || s.id
      }));
      if (!mapped.some(p => p.id === 'CUSTOM')) {
        mapped.push({ id: 'CUSTOM', label: 'Custom Series...' });
      }
      return mapped;
    }
    if (isJspl) {
      return [
        { id: 'GST', label: 'GST Series (GST-)' },
        { id: 'JGST', label: 'JSPL GST Series (JGST-)' },
        { id: 'IN', label: 'IN Series (IN-)' },
        { id: 'VSHB', label: 'VSHB Series (JSPL Central / VSHB)' },
        { id: 'KWZ2', label: 'KWZ2 Series (JSPL KWZ2 FC)' },
        { id: 'BLR4', label: 'BLR4 Series (JSPL BLR4 FC)' },
        { id: 'BLR8', label: 'BLR8 Series (JSPL BLR8 FC)' },
        { id: 'BOM5', label: 'BOM5 Series (JSPL BOM5 FC)' },
        { id: 'PNQ3', label: 'PNQ3 Series (JSPL PNQ3 FC)' },
        { id: 'CCX2', label: 'CCX2 Series (JSPL CCX2 FC)' },
        { id: 'CJB1', label: 'CJB1 Series (JSPL CJB1 FC)' },
        { id: 'LKO1', label: 'LKO1 Series (JSPL LKO1 FC)' },
        { id: 'AMD2', label: 'AMD2 Series (JSPL AMD2 FC)' },
        { id: 'AFN', label: 'Amazon AFN (FBA Orders)' },
        { id: 'MFN', label: 'Amazon MFN (Merchant Orders)' },
        { id: 'AMAZON', label: 'Amazon All (AFN & MFN)' },
        { id: 'SERVICE', label: 'Service Series (SERVICE-)' },
        { id: 'ALL', label: 'All Series (Excl. Amazon)' },
        { id: 'CUSTOM', label: 'Custom Series...' }
      ];
    }
    if (isBkr) {
      return [
        { id: 'GST', label: 'GST Series (GST- / BKR-GST-)' },
        { id: 'BKR', label: 'BKR Retail Series (BKR-)' },
        { id: 'KARNATAKA', label: 'Karnataka Series' },
        { id: 'BKR_CENTRAL', label: 'Central Series' },
        { id: 'AFN', label: 'Amazon AFN (FBA Orders)' },
        { id: 'MFN', label: 'Amazon MFN (Merchant Orders)' },
        { id: 'AMAZON', label: 'Amazon All (AFN & MFN)' },
        { id: 'ALL', label: 'All Series (Excl. Amazon)' },
        { id: 'CUSTOM', label: 'Custom Series...' }
      ];
    }
    return [
      { id: 'GST', label: 'GST Series (GST-)' },
      { id: 'AFN', label: 'Amazon AFN (FBA Orders)' },
      { id: 'MFN', label: 'Amazon MFN (Merchant Orders)' },
      { id: 'AMAZON', label: 'Amazon All (AFN & MFN)' },
      { id: 'ALL', label: 'All Series (Excl. Amazon)' },
      { id: 'CUSTOM', label: 'Custom Series...' }
    ];
  }, [detectedSeriesList, isJspl, isBkr]);

  useEffect(() => {
    if (isJspl && selectedSeries === 'BKR') {
      setSelectedSeries('GST');
    } else if (isBkr && (selectedSeries === 'JGST' || selectedSeries === 'SERVICE')) {
      setSelectedSeries('GST');
    }
  }, [isJspl, isBkr, selectedSeries]);

  // Vendor list for Purchases category
  const [vendors, setVendors] = useState([]);
  const [selectedVendorId, setSelectedVendorId] = useState('');

  // Warehouses multi-select for Closing Stock (inventory category)
  const [warehouses, setWarehouses] = useState([]);
  const [selectedWarehouseIds, setSelectedWarehouseIds] = useState([]);
  const [isWarehouseDropdownOpen, setIsWarehouseDropdownOpen] = useState(false);
  const [warehouseSearch, setWarehouseSearch] = useState('');
  const warehouseDropdownRef = useRef(null);

  // MTR Warehouse List
  const [mtrWarehouses, setMtrWarehouses] = useState([]);
  const [isUploading, setIsUploading] = useState(false);
  const [isSyncingMtr, setIsSyncingMtr] = useState(false);
  const [isSyncingEmailMtr, setIsSyncingEmailMtr] = useState(false);
  const [emailMtrStatus, setEmailMtrStatus] = useState(null);
  const [uploadResult, setUploadResult] = useState(null);
  const [mtrSyncError, setMtrSyncError] = useState('');

  const handleSyncMtrFromEmail = async () => {
    setIsSyncingEmailMtr(true);
    setMtrSyncError('');
    setUploadResult(null);
    try {
      const res = await reportsService.syncAmazonMtrFromEmail({ includeSeen: false, lookbackDays: 14 });
      const data = res?.data || res || {};
      setUploadResult({
        total_rows_parsed: data.total_rows_parsed || 0,
        shipments: data.shipments || { count: 0, net_amount: 0 },
        refunds: data.refunds || { count: 0, net_amount: 0 },
        email_meta: {
          emails_scanned: data.emails_scanned || 0,
          files_processed: data.files_processed || 0,
          files_skipped_duplicate: data.files_skipped_duplicate || 0,
        },
      });
      reportsService.getAmazonMtrWarehouses().then(wRes => {
        const list = wRes?.data || (Array.isArray(wRes) ? wRes : []);
        setMtrWarehouses(list);
      });
      reportsService.getAmazonMtrEmailStatus().then(sRes => {
        setEmailMtrStatus(sRes?.data || sRes || null);
      }).catch(() => {});
      loadHistory();
    } catch (err) {
      setMtrSyncError(err.response?.data?.detail || err.message || 'Email MTR sync failed');
    } finally {
      setIsSyncingEmailMtr(false);
    }
  };

  const handleSyncMtrFromSpapi = async () => {
    setIsSyncingMtr(true);
    setMtrSyncError('');
    setUploadResult(null);
    try {
      const res = await reportsService.syncAmazonMtrFromSpapi(30);
      const data = res?.data || res || {};
      const b2c = data.GET_GST_MTR_B2C_CUSTOM || {};
      const b2b = data.GET_GST_MTR_B2B_CUSTOM || {};
      const totalRows = (b2c.total_rows_parsed || 0) + (b2b.total_rows_parsed || 0);
      const shipCount = (b2c.shipments?.count || 0) + (b2b.shipments?.count || 0);
      const shipNet = (b2c.shipments?.net_amount || 0) + (b2b.shipments?.net_amount || 0);
      const refCount = (b2c.refunds?.count || 0) + (b2b.refunds?.count || 0);
      const refNet = (b2c.refunds?.net_amount || 0) + (b2b.refunds?.net_amount || 0);
      setUploadResult({
        total_rows_parsed: totalRows,
        shipments: { count: shipCount, net_amount: shipNet },
        refunds: { count: refCount, net_amount: refNet },
      });
      reportsService.getAmazonMtrWarehouses().then(wRes => {
        const list = wRes?.data || (Array.isArray(wRes) ? wRes : []);
        setMtrWarehouses(list);
      });
      loadHistory();
    } catch (err) {
      setMtrSyncError(err.response?.data?.detail || err.message || 'SP-API MTR sync failed');
    } finally {
      setIsSyncingMtr(false);
    }
  };

  const handleUploadMtr = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setIsUploading(true);
    setUploadResult(null);
    try {
      const res = await reportsService.uploadAmazonMtrReport(file);
      const data = res?.data || res;
      setUploadResult(data);
      // Reload warehouses and counts
      reportsService.getAmazonMtrWarehouses().then(wRes => {
        const list = wRes?.data || (Array.isArray(wRes) ? wRes : []);
        setMtrWarehouses(list);
      });
      loadHistory();
    } catch (err) {
      console.error('Failed to upload Amazon MTR:', err);
      alert('Failed to upload Amazon MTR: ' + (err.response?.data?.detail || err.message));
    } finally {
      setIsUploading(false);
      e.target.value = '';
    }
  };

  useEffect(() => {
    reportsService.getAmazonMtrWarehouses().then(res => {
      const list = res?.data || (Array.isArray(res) ? res : []);
      setMtrWarehouses(list);
    }).catch(err => console.error('Failed to load MTR warehouses:', err));
    reportsService.getAmazonMtrEmailStatus().then(res => {
      setEmailMtrStatus(res?.data || res || null);
    }).catch(() => {});
  }, [companyId]);

  useEffect(() => {
    if (selectedCategory === 'amazon_mtr') {
      setSelectedSeries('ALL');
    } else if (selectedCategory === 'sales') {
      setSelectedSeries('GST');
    }
  }, [selectedCategory, isJspl]);

  useEffect(() => {
    api.get('/api/vendors/').then(res => setVendors(res.data || [])).catch(() => {});
  }, []);

  useEffect(() => {
    api.get('/api/warehouses/').then(res => {
      const list = Array.isArray(res.data) ? res.data : (res.data?.data || []);
      setWarehouses(list);
      setSelectedWarehouseIds(list.map(w => w.id));
    }).catch(() => {
      setWarehouses([]);
      setSelectedWarehouseIds([]);
    });
  }, [companyId]);

  useEffect(() => {
    const handleClickOutside = (e) => {
      if (warehouseDropdownRef.current && !warehouseDropdownRef.current.contains(e.target)) {
        setIsWarehouseDropdownOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  const filteredWarehouses = React.useMemo(() => {
    const q = warehouseSearch.trim().toLowerCase();
    if (!q) return warehouses;
    return warehouses.filter(w =>
      (w.code || '').toLowerCase().includes(q) ||
      (w.name || '').toLowerCase().includes(q) ||
      (w.warehouse_type || '').toLowerCase().includes(q)
    );
  }, [warehouses, warehouseSearch]);

  const toggleWarehouseId = (id) => {
    setSelectedWarehouseIds(prev =>
      prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]
    );
  };

  const warehouseSummaryLabel = React.useMemo(() => {
    if (warehouses.length === 0) return 'Loading warehouses...';
    if (selectedWarehouseIds.length === 0) return 'Select warehouses...';
    if (selectedWarehouseIds.length === warehouses.length) return `All Warehouses (${warehouses.length})`;
    const selectedObjs = warehouses.filter(w => selectedWarehouseIds.includes(w.id));
    if (selectedObjs.length === 1) return `${selectedObjs[0].code} — ${selectedObjs[0].name}`;
    const preview = selectedObjs.slice(0, 3).map(w => w.code).join(', ');
    return selectedObjs.length > 3 ? `${selectedObjs.length} selected (${preview}, +${selectedObjs.length - 3})` : `${selectedObjs.length} selected (${preview})`;
  }, [warehouses, selectedWarehouseIds]);

  const { 
    data: rawData = [], 
    totalPages = 1, 
    isError, 
    loadHistory, 
    clearHistory, 
    removeHistoryItem,
    resetCorruptedHistory
  } = useDownloadHistory({ search, reportTypeFilter, page, limit: 15 });

  const historyList = Array.isArray(rawData) ? rawData : [];

  const handleSearch = (val) => { setSearch(val); setPage(1); };

  const handleDownloadReport = async (format) => {
    if (warehouses.length > 0 && selectedWarehouseIds.length === 0) {
      alert('Please select at least one warehouse.');
      return;
    }
    setIsExporting(true);
    setExportFormat(format);
    try {
      const finalSeries = selectedSeries === 'CUSTOM' ? (customSeries.trim() || 'GST') : selectedSeries;
      const response = await reportsService.downloadSeriesReport({
        reportType: selectedCategory,
        series: finalSeries,
        vendorId: selectedVendorId ? parseInt(selectedVendorId) : undefined,
        warehouseIds: selectedWarehouseIds,
        dateFrom: dateFrom || undefined,
        dateTo: dateTo || undefined,
        format
      });

      const contentDisposition = response.headers['content-disposition'] || '';
      let filename = `Accountant_${selectedCategory}_${format === 'excel' ? 'xlsx' : 'csv'}`;
      const match = contentDisposition.match(/filename="?([^"]+)"?/);
      if (match && match[1]) {
        filename = match[1];
      }

      const blob = new Blob([response.data], {
        type: format === 'excel' 
          ? 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
          : 'text/csv;charset=utf-8;'
      });
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.setAttribute('download', filename);
      document.body.appendChild(link);
      link.click();
      link.parentNode.removeChild(link);

      const whSuffix = selectedWarehouseIds.length > 0 && selectedWarehouseIds.length < warehouses.length
        ? `_${selectedWarehouseIds.length}_WH`
        : '';
      const typeLabel = `ACCOUNTANT_${selectedCategory.toUpperCase()}${selectedCategory === 'sales' ? `_${finalSeries}` : ''}${whSuffix}`;
      saveDownloadMetadata({
        reportType: typeLabel,
        filename,
        rowCount: response.headers['x-row-count'] ? parseInt(response.headers['x-row-count']) : undefined,
        fileFormat: format.toUpperCase(),
        status: 'Completed'
      });

      loadHistory();
    } catch (err) {
      console.error('Export failed:', err);
      let errorMsg = err.message;
      if (err.response?.data instanceof Blob) {
        try {
          const text = await err.response.data.text();
          const parsed = JSON.parse(text);
          errorMsg = parsed.detail || parsed.message || text;
        } catch {
          // ignore
        }
      } else if (err.response?.data?.detail) {
        errorMsg = err.response.data.detail;
      }
      alert('Failed to generate report: ' + errorMsg);
    } finally {
      setIsExporting(false);
      setExportFormat(null);
    }
  };

  const setPresetRange = (preset) => {
    const now = new Date();
    const currentYear = now.getFullYear();
    const currentMonth = now.getMonth();

    if (preset === 'FY26') {
      setDateFrom('2026-10-01');
      setDateTo('2027-03-31');
    } else if (preset === 'THIS_MONTH') {
      const firstDay = new Date(currentYear, currentMonth, 1);
      const lastDay = new Date(currentYear, currentMonth + 1, 0);
      const pad = (n) => String(n).padStart(2, '0');
      setDateFrom(`${firstDay.getFullYear()}-${pad(firstDay.getMonth() + 1)}-${pad(firstDay.getDate())}`);
      setDateTo(`${lastDay.getFullYear()}-${pad(lastDay.getMonth() + 1)}-${pad(lastDay.getDate())}`);
    } else if (preset === 'PREV_MONTH') {
      const firstDay = new Date(currentYear, currentMonth - 1, 1);
      const lastDay = new Date(currentYear, currentMonth, 0);
      const pad = (n) => String(n).padStart(2, '0');
      setDateFrom(`${firstDay.getFullYear()}-${pad(firstDay.getMonth() + 1)}-${pad(firstDay.getDate())}`);
      setDateTo(`${lastDay.getFullYear()}-${pad(lastDay.getMonth() + 1)}-${pad(lastDay.getDate())}`);
    } else if (preset === 'ALL_TIME') {
      setDateFrom('');
      setDateTo('');
    }
  };

  const currentCategoryObj = REPORT_CATEGORIES.find(c => c.id === selectedCategory) || REPORT_CATEGORIES[0];
  const CategoryIcon = currentCategoryObj.icon;

  const columns = [
    { key: 'reportType', label: 'Report Type', render: (val) => <span className={styles.typeText}>{val ? String(val).replace(/_/g, ' ') : '-'}</span> },
    { key: 'filename', label: 'Filename', render: (val) => <span className={styles.filename}>{val || '-'}</span> },
    { key: 'generatedAt', label: 'Generated At', render: (val) => val ? new Date(val).toLocaleString() : '-' },
    { key: 'rowCount', label: 'Rows', render: (val) => val != null ? val : '-' },
    { key: 'fileFormat', label: 'Format', render: (val) => val || '-' },
    { key: 'status', label: 'Status', render: (val) => <StatusBadge status={val || 'Completed'} /> },
    {
      key: 'actions',
      label: 'Actions',
      render: (_, row) => (
        <div className={styles.actionsGroup}>
          <button className={styles.iconBtn} title="View Metadata" onClick={() => setSelectedRecord(row)}><FiEye /></button>
          <button className={`${styles.iconBtn} ${styles.dangerBtn}`} title="Remove from History" onClick={() => removeHistoryItem(row.id)}><FiTrash2 /></button>
        </div>
      )
    }
  ];

  if (isError) {
    return (
      <PageContainer title="Download Centre">
        <Card>
          <div className={styles.errorState}>
            <h3>Storage Error</h3>
            <p>Your download history appears to be corrupted and cannot be loaded.</p>
            <Button variant="primary" onClick={resetCorruptedHistory}>Reset History</Button>
          </div>
        </Card>
      </PageContainer>
    );
  }

  return (
    <PageContainer 
      title="Download Centre"
      actions={
        <>
          <Button variant="secondary" onClick={loadHistory}>
            <FiRefreshCw style={{ marginRight: '8px' }} /> Refresh
          </Button>
          <Button variant="secondary" onClick={() => setIsConfirmClearOpen(true)} disabled={historyList.length === 0}>
            <FiTrash2 style={{ marginRight: '8px' }} /> Clear History
          </Button>
        </>
      }
    >
      {/* Universal Accountant Report Hub */}
      <Card className={styles.reportCardVisible}>
        <div className={styles.seriesSection}>
          
          {/* Category Tabs */}
          <div className={styles.categoryTabs}>
            {REPORT_CATEGORIES.map(cat => {
              const Icon = cat.icon;
              const isActive = selectedCategory === cat.id;
              return (
                <button
                  key={cat.id}
                  type="button"
                  className={`${styles.categoryTab} ${isActive ? styles.categoryTabActive : ''}`}
                  onClick={() => setSelectedCategory(cat.id)}
                >
                  <Icon size={16} />
                  {cat.label}
                </button>
              );
            })}
          </div>

          {/* Header with Title and Export Buttons */}
          <div className={styles.seriesHeader}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
              <div style={{ background: '#dbeafe', color: '#1d4ed8', padding: '10px', borderRadius: '8px', display: 'flex' }}>
                <CategoryIcon size={22} />
              </div>
              <div>
                <h3 style={{ margin: 0, fontSize: '16px', fontWeight: 600, color: '#0f172a' }}>
                  {currentCategoryObj.title}
                </h3>
                <p style={{ margin: '2px 0 0 0', fontSize: '13px', color: '#64748b' }}>
                  {currentCategoryObj.desc}
                </p>
              </div>
            </div>

            <div style={{ display: 'flex', gap: '8px' }}>
              <button 
                type="button"
                className={styles.btnDownloadCsv}
                onClick={() => handleDownloadReport('csv')}
                disabled={isExporting}
                title="Download in standard 47-column CSV format with bill totals"
              >
                <FiDownload className={isExporting && exportFormat === 'csv' ? styles.spin : ''} />
                {isExporting && exportFormat === 'csv' ? 'Generating CSV...' : 'Download CSV'}
              </button>
              <button 
                type="button"
                className={styles.btnDownloadExcel}
                onClick={() => handleDownloadReport('excel')}
                disabled={isExporting}
                title="Download styled Microsoft Excel workbook with formulas and bill totals"
              >
                <FiFileText className={isExporting && exportFormat === 'excel' ? styles.spin : ''} />
                {isExporting && exportFormat === 'excel' ? 'Generating Excel...' : 'Download Excel (.xlsx)'}
              </button>
            </div>
          </div>

          {/* Conditional Options: Series Pills for Sales, or Vendor Select for Purchases */}
          {selectedCategory === 'sales' && (
            <div>
              <div style={{ fontSize: '12px', fontWeight: 600, color: '#475569', marginBottom: '8px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>
                Select Invoice / Order Series
              </div>
              <div className={styles.seriesPills}>
                {seriesPresets.map((preset) => (
                  <button
                    key={preset.id}
                    type="button"
                    className={`${styles.pillBtn} ${selectedSeries === preset.id ? styles.pillBtnActive : ''}`}
                    onClick={() => setSelectedSeries(preset.id)}
                  >
                    {selectedSeries === preset.id && <FiCheck style={{ marginRight: '4px', verticalAlign: 'middle' }} />}
                    {preset.label}
                  </button>
                ))}
                {selectedSeries === 'CUSTOM' && (
                  <input
                    type="text"
                    className={styles.customInput}
                    placeholder="Enter prefix (e.g. GST-)"
                    value={customSeries}
                    onChange={(e) => setCustomSeries(e.target.value)}
                    autoFocus
                  />
                )}
              </div>
            </div>
          )}

          {/* Universal Multi-Select Warehouses Dropdown across ALL report tabs */}
          <div ref={warehouseDropdownRef} style={{ position: 'relative', maxWidth: '640px' }}>
            <div style={{ fontSize: '12px', fontWeight: 600, color: '#475569', marginBottom: '6px', textTransform: 'uppercase', letterSpacing: '0.5px' }}>
              Select Warehouses
            </div>
            <button
              type="button"
              className={styles.multiSelectTrigger}
              onClick={() => setIsWarehouseDropdownOpen(o => !o)}
            >
              <span className={styles.multiSelectText}>{warehouseSummaryLabel}</span>
              <FiChevronDown style={{ flexShrink: 0, transform: isWarehouseDropdownOpen ? 'rotate(180deg)' : 'none', transition: 'transform 0.15s' }} />
            </button>
            {isWarehouseDropdownOpen && (
              <div className={styles.multiSelectMenu}>
                <div className={styles.multiSelectHeader}>
                  <input
                    type="text"
                    className={styles.multiSelectSearch}
                    placeholder="Search warehouse code or name..."
                    value={warehouseSearch}
                    onChange={(e) => setWarehouseSearch(e.target.value)}
                    autoFocus
                  />
                  <div className={styles.multiSelectActions}>
                    <button
                      type="button"
                      className={styles.multiSelectActionBtn}
                      onClick={() => setSelectedWarehouseIds(warehouses.map(w => w.id))}
                    >
                      Select All
                    </button>
                    <button
                      type="button"
                      className={styles.multiSelectActionBtn}
                      onClick={() => setSelectedWarehouseIds([])}
                    >
                      Clear
                    </button>
                    <span className={styles.multiSelectCount}>
                      {selectedWarehouseIds.length}/{warehouses.length}
                    </span>
                  </div>
                </div>
                <div className={styles.multiSelectList}>
                  {filteredWarehouses.length === 0 ? (
                    <div style={{ padding: '12px', textAlign: 'center', fontSize: '13px', color: '#64748b' }}>
                      No warehouses found
                    </div>
                  ) : (
                    filteredWarehouses.map((wh) => {
                      const checked = selectedWarehouseIds.includes(wh.id);
                      const isFc = String(wh.warehouse_type || '').toUpperCase() === 'FULFILLMENT_CENTER';
                      return (
                        <label key={wh.id} className={`${styles.multiSelectItem} ${checked ? styles.multiSelectItemChecked : ''}`}>
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleWarehouseId(wh.id)}
                          />
                          <span className={styles.multiSelectCode}>{wh.code}</span>
                          <span className={styles.multiSelectName}>{wh.name}</span>
                          <span className={`${styles.whTypeBadge} ${isFc ? styles.whTypeBadgeFc : ''}`}>
                            {isFc ? 'FC' : 'WH'}
                          </span>
                        </label>
                      );
                    })
                  )}
                </div>
              </div>
            )}
          </div>

          {selectedCategory === 'amazon_mtr' && (
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px', flexWrap: 'wrap', gap: '8px' }}>
                <div style={{ fontSize: '12px', fontWeight: 600, color: '#475569', textTransform: 'uppercase', letterSpacing: '0.5px' }}>
                  Amazon MTR Actions
                </div>
                <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    className={styles.pillBtn}
                    style={{ background: '#eff6ff', border: '1px solid #93c5fd', color: '#1e40af', fontWeight: 600 }}
                    disabled={isSyncingMtr || isUploading || isSyncingEmailMtr}
                    onClick={handleSyncMtrFromSpapi}
                    title="Pull last 30 days of GST MTR (B2C + B2B) directly from Amazon SP-API"
                  >
                    <FiRefreshCw style={{ marginRight: '6px', verticalAlign: 'middle' }} />
                    {isSyncingMtr ? 'Pulling SP-API MTR...' : 'Sync MTR via SP-API (30d)'}
                  </button>
                  <button
                    type="button"
                    className={styles.pillBtn}
                    style={{ background: '#f5f3ff', border: '1px solid #c4b5fd', color: '#5b21b6', fontWeight: 600 }}
                    disabled={isSyncingEmailMtr || isSyncingMtr || isUploading}
                    onClick={handleSyncMtrFromEmail}
                    title={emailMtrStatus?.configured
                      ? `Auto-polls ${emailMtrStatus.masked_email || 'inbox'} every ${emailMtrStatus.poll_interval_minutes || 15} min for JSPL & BKR MTR files`
                      : 'Configure MTR_IMAP_EMAIL & MTR_IMAP_PASSWORD on Render to auto-ingest MTR emails every 15 min'}
                  >
                    <FiRefreshCw style={{ marginRight: '6px', verticalAlign: 'middle' }} />
                    {isSyncingEmailMtr ? 'Checking Email Inbox...' : 'Sync MTR from Email'}
                  </button>
                  <input
                    type="file"
                    id="mtr-upload-input"
                    accept=".xlsx,.xls,.csv,.zip"
                    style={{ display: 'none' }}
                    onChange={handleUploadMtr}
                  />
                  <button
                    type="button"
                    className={styles.pillBtn}
                    style={{ background: '#f8fafc', border: '1px solid #cbd5e1', color: '#0f172a', fontWeight: 500 }}
                    disabled={isUploading || isSyncingMtr || isSyncingEmailMtr}
                    onClick={() => document.getElementById('mtr-upload-input')?.click()}
                  >
                    <FiUpload style={{ marginRight: '6px', verticalAlign: 'middle' }} />
                    {isUploading ? 'Ingesting MTR Records...' : 'Upload Monthly Amazon MTR (.xlsx / .csv / .zip)'}
                  </button>
                  <button
                    type="button"
                    className={styles.pillBtn}
                    style={{ background: '#f0fdf4', border: '1px solid #86efac', color: '#166534', fontWeight: 600 }}
                    onClick={() => navigate(ROUTES.AMAZON_ORDERS)}
                    title="Edit report fields, add missing Amazon orders, or delete entries — changes reflect in all reports"
                  >
                    <FiEdit3 style={{ marginRight: '6px', verticalAlign: 'middle' }} />
                    Add / Edit / Delete Amazon Orders →
                  </button>
                </div>
              </div>

              {mtrSyncError && (
                <div style={{ background: '#fef2f2', border: '1px solid #fecaca', color: '#991b1b', padding: '10px 14px', borderRadius: '6px', fontSize: '13px', marginBottom: '12px' }}>
                  <strong>SP-API MTR Sync Blocked:</strong> {mtrSyncError}
                  <div style={{ marginTop: '4px', color: '#7f1d1d' }}>
                    Tip: While Amazon approves the Restricted Tax Invoicing role, download B2C &amp; B2B MTR from Seller Central → Reports → Tax Document Library and click <strong>Upload Monthly Amazon MTR</strong> above to backfill exact VSHB-/IN-/FC invoice numbers immediately.
                  </div>
                </div>
              )}

              {emailMtrStatus && (
                <div style={{
                  background: emailMtrStatus.configured ? '#f5f3ff' : '#fffbeb',
                  border: `1px solid ${emailMtrStatus.configured ? '#ddd6fe' : '#fde68a'}`,
                  color: emailMtrStatus.configured ? '#4c1d95' : '#92400e',
                  padding: '8px 12px', borderRadius: '6px', fontSize: '12.5px', marginBottom: '12px'
                }}>
                  {emailMtrStatus.configured ? (
                    <>
                      <strong>Email Auto-MTR Active:</strong> Polling <code>{emailMtrStatus.masked_email}</code> every {emailMtrStatus.poll_interval_minutes} min (auto-detects JSPL &amp; BKR by Seller GSTIN).
                      {emailMtrStatus.recent_ingests?.[0]?.details?.filename && (
                        <span> Latest file: <strong>{emailMtrStatus.recent_ingests[0].details.filename}</strong> ({emailMtrStatus.recent_ingests[0].details.total_rows_parsed || 0} rows).</span>
                      )}
                    </>
                  ) : (
                    <>
                      <strong>Email Auto-MTR Ready (Not Configured Yet):</strong> Set <code>MTR_IMAP_EMAIL</code> and <code>MTR_IMAP_PASSWORD</code> (Gmail App Password) on Render to automatically ingest JSPL &amp; BKR MTR attachments every {emailMtrStatus.poll_interval_minutes || 15} min.
                    </>
                  )}
                </div>
              )}

              {uploadResult && (
                <div style={{ background: '#f0fdf4', border: '1px solid #bbf7d0', color: '#166534', padding: '10px 14px', borderRadius: '6px', fontSize: '13px', marginBottom: '12px' }}>
                  <strong>MTR Sync Success:</strong> Processed {uploadResult.total_rows_parsed} rows ({uploadResult.shipments?.count} shipments, Net Rs. {Number(uploadResult.shipments?.net_amount || 0).toLocaleString('en-IN')}; {uploadResult.refunds?.count} refunds, Net Rs. {Number(uploadResult.refunds?.net_amount || 0).toLocaleString('en-IN')}).
                  {uploadResult.email_meta && (
                    <span> ({uploadResult.email_meta.emails_scanned} emails checked, {uploadResult.email_meta.files_processed} new file(s), {uploadResult.email_meta.files_skipped_duplicate} already synced)</span>
                  )}
                </div>
              )}
            </div>
          )}

          {(selectedCategory === 'sales' || selectedCategory === 'amazon_returns') && (
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 12px', background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: '6px', marginBottom: '12px', flexWrap: 'wrap', gap: '8px' }}>
              <span style={{ fontSize: '12.5px', color: '#475569' }}>
                Need to edit an Amazon invoice number, amount, GSTIN, state, or add/delete an order row before downloading?
              </span>
              <button
                type="button"
                className={styles.pillBtn}
                style={{ background: '#f0fdf4', border: '1px solid #86efac', color: '#166534', fontWeight: 600 }}
                onClick={() => navigate(ROUTES.AMAZON_ORDERS)}
              >
                <FiEdit3 style={{ marginRight: '6px', verticalAlign: 'middle' }} />
                Add / Edit / Delete Amazon Orders →
              </button>
            </div>
          )}

          {selectedCategory === 'purchases' && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
              <span className={styles.label}>Filter by Vendor:</span>
              <select 
                className={styles.vendorSelect}
                value={selectedVendorId}
                onChange={e => setSelectedVendorId(e.target.value)}
              >
                <option value="">All Vendors (Consolidated Register)</option>
                {vendors.map(v => (
                  <option key={v.id} value={v.id}>{v.name}</option>
                ))}
              </select>
            </div>
          )}

          {/* Controls: Date Range & Presets */}
          <div className={styles.controlsRow}>
            <div className={styles.filterGroup}>
              <span className={styles.label}>Date Range:</span>
              <input 
                type="date"
                className={styles.dateInput}
                value={dateFrom}
                onChange={(e) => setDateFrom(e.target.value)}
                title="From Date"
              />
              <span style={{ color: '#94a3b8', fontSize: '13px' }}>to</span>
              <input 
                type="date"
                className={styles.dateInput}
                value={dateTo}
                onChange={(e) => setDateTo(e.target.value)}
                title="To Date"
              />
            </div>

            <div className={styles.filterGroup}>
              <span className={styles.label}>Quick Presets:</span>
              <button 
                type="button"
                className={styles.pillBtn} 
                style={{ fontSize: '11px', padding: '2px 8px' }}
                onClick={() => setPresetRange('FY26')}
              >
                FY 2026-27 (01/10/26 – 31/03/27)
              </button>
              <button 
                type="button"
                className={styles.pillBtn} 
                style={{ fontSize: '11px', padding: '2px 8px' }}
                onClick={() => setPresetRange('THIS_MONTH')}
              >
                This Month
              </button>
              <button 
                type="button"
                className={styles.pillBtn} 
                style={{ fontSize: '11px', padding: '2px 8px' }}
                onClick={() => setPresetRange('PREV_MONTH')}
              >
                Last Month
              </button>
              <button 
                type="button"
                className={styles.pillBtn} 
                style={{ fontSize: '11px', padding: '2px 8px' }}
                onClick={() => setPresetRange('ALL_TIME')}
              >
                All Time
              </button>
            </div>
          </div>
        </div>
      </Card>

      {/* Download History Card */}
      <Card noPadding>
        <div style={{ padding: '16px 20px', borderBottom: '1px solid #e2e8f0' }}>
          <h3 style={{ margin: 0, fontSize: '15px', fontWeight: 600, color: '#1e293b' }}>
            Generated Reports & Download History
          </h3>
        </div>
        <div className={styles.toolbar}>
          <SearchBar onSearch={handleSearch} placeholder="Search by filename..." />
          <select 
            className={styles.filter} 
            value={reportTypeFilter} 
            onChange={e => { setReportTypeFilter(e.target.value); setPage(1); }}
          >
            <option value="">All Report Types</option>
            {REPORTS.map(r => (
              <option key={r.id} value={r.id}>{r.label}</option>
            ))}
          </select>
        </div>

        <div className={styles.tableWrapper}>
          <DataTable
            columns={columns}
            data={historyList}
            emptyMessage="No reports downloaded yet. Generate one above to track it here."
          />
        </div>

        {totalPages > 1 && (
          <TablePagination 
            currentPage={page}
            totalPages={totalPages}
            onPageChange={setPage}
          />
        )}
      </Card>

      {/* View Metadata Modal */}
      {selectedRecord && (
        <DownloadHistoryModal
          record={selectedRecord}
          onClose={() => setSelectedRecord(null)}
        />
      )}

      {/* Confirm Clear Modal */}
      <ConfirmationDialog
        isOpen={isConfirmClearOpen}
        title="Clear Download History"
        message="Are you sure you want to clear your local download history? This action cannot be undone."
        confirmLabel="Clear All"
        cancelLabel="Cancel"
        onConfirm={() => {
          clearHistory();
          setIsConfirmClearOpen(false);
        }}
        onCancel={() => setIsConfirmClearOpen(false)}
      />
    </PageContainer>
  );
};

export default DownloadCentre;
