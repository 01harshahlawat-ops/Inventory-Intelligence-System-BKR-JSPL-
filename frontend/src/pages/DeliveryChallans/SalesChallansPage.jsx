import React, { useState, useEffect, useMemo, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { FiPlus, FiPrinter, FiArrowRightCircle, FiTrash2, FiX, FiCheck, FiSearch, FiEdit2, FiDownload } from 'react-icons/fi';
import toast from 'react-hot-toast';
import useCompanyStore from '../../stores/useCompanyStore';
import { posService } from '../../services/pos';
import { warehouseService } from '../../services/warehouse';
import { deliveryChallanService } from '../../services/deliveryChallanService';
import { reportsService } from '../../services/reports';
import { downloadInvoicePdf } from '../../services/invoicePdfService';
import api from '../../services/api';
import { formatDate } from '../../utils/dateUtils';
import SalesChallanRenderer from '../../components/delivery-challans/SalesChallanRenderer';
import styles from './SalesChallansPage.module.css';

const INDIAN_STATES = [
  { code: '01', name: 'Jammu & Kashmir' }, { code: '02', name: 'Himachal Pradesh' },
  { code: '03', name: 'Punjab' }, { code: '04', name: 'Chandigarh' },
  { code: '05', name: 'Uttarakhand' }, { code: '06', name: 'Haryana' },
  { code: '07', name: 'Delhi' }, { code: '08', name: 'Rajasthan' },
  { code: '09', name: 'Uttar Pradesh' }, { code: '10', name: 'Bihar' },
  { code: '11', name: 'Sikkim' }, { code: '12', name: 'Arunachal Pradesh' },
  { code: '13', name: 'Nagaland' }, { code: '14', name: 'Manipur' },
  { code: '15', name: 'Mizoram' }, { code: '16', name: 'Tripura' },
  { code: '17', name: 'Meghalaya' }, { code: '18', name: 'Assam' },
  { code: '19', name: 'West Bengal' }, { code: '20', name: 'Jharkhand' },
  { code: '21', name: 'Odisha' }, { code: '22', name: 'Chhattisgarh' },
  { code: '23', name: 'Madhya Pradesh' }, { code: '24', name: 'Gujarat' },
  { code: '27', name: 'Maharashtra' }, { code: '29', name: 'Karnataka' },
  { code: '30', name: 'Goa' }, { code: '32', name: 'Kerala' },
  { code: '33', name: 'Tamil Nadu' }, { code: '34', name: 'Puducherry' },
  { code: '36', name: 'Telangana' }, { code: '37', name: 'Andhra Pradesh' },
];

export default function SalesChallansPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { currentCompany, companyCode } = useCompanyStore();
  const isBkr = (companyCode || '').toUpperCase() === 'BKR' || currentCompany?.id === 2;
  const isJspl = (companyCode || '').toUpperCase() === 'JSPL' || currentCompany?.id === 3;

  const [activeTab, setActiveTab] = useState('list'); // 'list' | 'create'
  const [listSearch, setListSearch] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [editingChallan, setEditingChallan] = useState(null);
  const [exportingFormat, setExportingFormat] = useState(null);
  const challanPrintRef = useRef(null);

  // Creator State
  const defaultChallanPrefix = isJspl ? 'CH' : 'SCH';
  const [challanPrefix, setChallanPrefix] = useState(defaultChallanPrefix);
  useEffect(() => {
    setChallanPrefix(isJspl ? 'CH' : 'SCH');
  }, [isJspl]);
  const [autoIncrement, setAutoIncrement] = useState(true);
  const [customChallanNo, setCustomChallanNo] = useState('');
  const [challanDate, setChallanDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [warehouseId, setWarehouseId] = useState('');
  const [godown, setGodown] = useState('');
  const [deductInventory, setDeductInventory] = useState(true);
  const [paymentTerms, setPaymentTerms] = useState('CREDIT');
  const [salesman, setSalesman] = useState('NIL');
  const [invoiceType, setInvoiceType] = useState('B2C');

  const [customer, setCustomer] = useState({
    name: '',
    mobile: '',
    phone: '',
    gstin: '',
    address: '',
    state: 'Chandigarh',
    state_code: '04',
  });
  const [showCustDropdown, setShowCustDropdown] = useState(false);

  const [productQuery, setProductQuery] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [cart, setCart] = useState([]);
  const [submitting, setSubmitting] = useState(false);

  // Preview & Convert Modals
  const [previewChallan, setPreviewChallan] = useState(null);
  const [convertChallan, setConvertChallan] = useState(null);
  const [convertPrefix, setConvertPrefix] = useState('GST');
  const [convertCustomNo, setConvertCustomNo] = useState('');
  const [convertPayMethod, setConvertPayMethod] = useState('Credit');
  const [convertInvType, setConvertInvType] = useState('B2C');
  const [priceIncreasePct, setPriceIncreasePct] = useState('0');
  const [convertItems, setConvertItems] = useState([]);
  const [converting, setConverting] = useState(false);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedQuery(productQuery), 250);
    return () => clearTimeout(t);
  }, [productQuery]);

  // Queries
  const { data: challans = [], isLoading: loadingList, refetch: refetchList } = useQuery({
    queryKey: ['salesChallans', currentCompany?.id, dateFrom, dateTo],
    queryFn: () =>
      deliveryChallanService.getSalesChallans({
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
      }),
    enabled: !!currentCompany?.id,
  });

  const { data: nextPreview, refetch: refetchNext } = useQuery({
    queryKey: ['salesChallanNext', currentCompany?.id, challanPrefix],
    queryFn: () => deliveryChallanService.getNextSalesChallanNumber(challanPrefix),
    enabled: !!currentCompany?.id && !!challanPrefix,
  });

  const { data: activeWarehouses = [] } = useQuery({
    queryKey: ['activeWarehouses', companyCode],
    queryFn: async () => {
      const all = await warehouseService.getWarehouses();
      return (all || []).filter((w) => (w.status || '').toUpperCase() === 'ACTIVE');
    },
  });

  useEffect(() => {
    if (activeWarehouses.length > 0 && !warehouseId) {
      const def =
        activeWarehouses.find((w) => {
          const c = (w.code || '').toUpperCase();
          const n = (w.name || '').toUpperCase();
          return c === 'CHD-24/9' || c.includes('24/9') || n.includes('24/9');
        }) ||
        activeWarehouses.find((w) => isBkr && (w.id === 39 || (w.code || '').toUpperCase().includes('CENTRAL'))) ||
        activeWarehouses.find((w) => isJspl && (w.code || '').toUpperCase() === 'VSHB') ||
        activeWarehouses.find((w) => w.warehouse_type === 'CENTRAL') ||
        activeWarehouses[0];
      if (def) {
        setWarehouseId(String(def.id));
        setGodown(def.address ? `${def.name}, ${def.address}` : def.name);
      }
    }
  }, [activeWarehouses, warehouseId, isBkr, isJspl]);

  const { data: savedCustomers = [] } = useQuery({
    queryKey: ['customers', currentCompany?.id],
    queryFn: async () => {
      const res = await api.get('/api/customers/');
      return res.data || [];
    },
    enabled: !!currentCompany?.id,
  });

  const filteredCustomers = useMemo(() => {
    const q = (customer.name || '').trim().toLowerCase();
    if (!q) return savedCustomers.slice(0, 12);
    return savedCustomers
      .filter(
        (c) =>
          (c.name || '').toLowerCase().includes(q) ||
          (c.mobile || '').includes(q) ||
          (c.phone || '').includes(q)
      )
      .slice(0, 12);
  }, [savedCustomers, customer.name]);

  const { data: searchProducts = [] } = useQuery({
    queryKey: ['posSearch', debouncedQuery, warehouseId],
    queryFn: () => posService.searchProducts(debouncedQuery, warehouseId),
    enabled: debouncedQuery.trim().length >= 2,
  });

  const { data: convertNextBill } = useQuery({
    queryKey: ['nextInvoiceNumber', currentCompany?.id, convertPrefix],
    queryFn: () => posService.getNextInvoiceNumber(convertPrefix),
    enabled: !!convertChallan && !!convertPrefix,
  });

  const addProduct = (p) => {
    setProductQuery('');
    setCart((prev) => {
      const idx = prev.findIndex((x) => x.product_id === p.id);
      if (idx >= 0) {
        const next = [...prev];
        next[idx] = { ...next[idx], quantity: Number(next[idx].quantity || 0) + 1 };
        return next;
      }
      return [
        ...prev,
        {
          product_id: p.id,
          sku: p.sku || '',
          product_name: p.name || p.product_name || p.sku || '',
          pack_grade: p.pack_grade || '',
          hsn_sac: p.hsn_sac || p.hsn || '',
          unit: p.unit || 'PCS',
          quantity: 1,
          free_qty: 0,
          selling_price: Number(p.default_price || p.item_rate || 0),
          purchase_rate: p.purchase_rate ?? null,
          cd_percent: 0,
          sch_value: '',
          gst_rate: Number(p.default_gst_rate ?? 18),
        },
      ];
    });
  };

  const updateCartRow = (idx, field, val) => {
    setCart((prev) => prev.map((row, i) => (i === idx ? { ...row, [field]: val } : row)));
  };

  const cartTotals = useMemo(() => {
    let taxable = 0;
    let tax = 0;
    let qty = 0;
    cart.forEach((row) => {
      const q = Number(row.quantity || 0);
      const r = Number(row.selling_price || 0);
      const cd = Number(row.cd_percent || 0);
      const g = Number(row.gst_rate || 0);
      const gross = q * r;
      const netLine = Math.max(0, gross - (gross * cd) / 100);
      taxable += netLine;
      tax += (netLine * g) / 100;
      qty += q;
    });
    const rawTotal = taxable + tax;
    const netAmount = Math.round(rawTotal);
    const roundOff = Number((netAmount - rawTotal).toFixed(2));
    return { qty, taxable, tax, rawTotal, roundOff, netAmount };
  }, [cart]);

  const handleSelectCustomer = (c) => {
    const stCode = c.state_code || (c.gstin && c.gstin.length >= 2 ? c.gstin.substring(0, 2) : '04');
    setCustomer({
      name: c.name || '',
      mobile: c.mobile || c.phone || '',
      phone: c.phone || c.mobile || '',
      gstin: c.gstin || '',
      address: c.address || '',
      state: c.state || 'Chandigarh',
      state_code: stCode || '04',
    });
    if (c.gstin) setInvoiceType('B2B');
    setShowCustDropdown(false);
  };

  const resetFormState = () => {
    setEditingChallan(null);
    setChallanPrefix(isJspl ? 'CH' : 'SCH');
    setAutoIncrement(true);
    setCustomChallanNo('');
    setChallanDate(new Date().toISOString().slice(0, 10));
    setPaymentTerms('CREDIT');
    setSalesman('NIL');
    setInvoiceType('B2C');
    setCustomer({
      name: '',
      mobile: '',
      phone: '',
      gstin: '',
      address: '',
      state: 'Chandigarh',
      state_code: '04',
    });
    setCart([]);
  };

  const startEditChallan = (challan) => {
    if (!challan) return;
    const shipMeta = challan.shipping_snapshot || {};
    const buyer = challan.buyer_snapshot || {};
    const seller = challan.seller_snapshot || {};
    const extrasByIdx = {};
    (shipMeta.item_extras || []).forEach((ex) => {
      if (ex && ex.index !== undefined) extrasByIdx[ex.index] = ex;
    });
    const prefFromNo =
      shipMeta.series_prefix ||
      (challan.challan_number && challan.challan_number.includes('-')
        ? challan.challan_number.split('-')[0]
        : isJspl
        ? 'CH'
        : 'SCH');

    setEditingChallan(challan);
    setChallanPrefix(prefFromNo.toUpperCase());
    setAutoIncrement(false);
    setCustomChallanNo(challan.challan_number || '');
    const rawDt = challan.challan_date || challan.created_at;
    setChallanDate(rawDt ? String(rawDt).slice(0, 10) : new Date().toISOString().slice(0, 10));
    if (shipMeta.warehouse_id) setWarehouseId(String(shipMeta.warehouse_id));
    if (seller.godown) setGodown(seller.godown);
    setDeductInventory(shipMeta.deducted_inventory !== undefined ? Boolean(shipMeta.deducted_inventory) : true);
    setPaymentTerms((buyer.payment_terms || challan.transport_mode || 'CREDIT').toUpperCase());
    setSalesman(buyer.salesman || 'NIL');
    setInvoiceType((buyer.invoice_type || (buyer.gstin ? 'B2B' : 'B2C')).toUpperCase());
    setCustomer({
      name: buyer.name || '',
      mobile: buyer.mobile || buyer.phone || '',
      phone: buyer.phone || buyer.mobile || '',
      gstin: buyer.gstin || '',
      address: buyer.address || '',
      state: buyer.state || 'Chandigarh',
      state_code: buyer.state_code || '04',
    });
    setCart(
      (challan.items || []).map((it, idx) => {
        const ext = extrasByIdx[idx] || {};
        return {
          product_id: it.product_id || null,
          sku: it.sku_snapshot || '',
          product_name: it.product_name_snapshot || it.sku_snapshot || '',
          pack_grade: ext.pack_grade || '',
          hsn_sac: it.hsn_snapshot || '',
          unit: it.unit_snapshot || 'PCS',
          quantity: Number(it.quantity || 1),
          free_qty: Number(ext.free_qty || 0),
          selling_price: Number(Number(it.unit_price || 0).toFixed(2)),
          cd_percent: Number(Number(ext.cd_percent || 0).toFixed(2)),
          sch_value: ext.sch_value || '',
          gst_rate: Number(Number(it.tax_rate || 0).toFixed(2)),
        };
      })
    );
    setActiveTab('create');
  };

  const handlePrintChallan = () => {
    const originalTitle = document.title;
    document.title = previewChallan?.challan_number || 'Sales_Challan';
    window.print();
    setTimeout(() => {
      document.title = originalTitle;
    }, 1000);
  };

  const handleDownloadChallanPdf = () => {
    if (challanPrintRef.current && previewChallan) {
      downloadInvoicePdf(challanPrintRef.current, previewChallan.challan_number || previewChallan.id);
    }
  };

  const handleCreateChallan = async (e) => {
    e.preventDefault();
    if (!customer.name.trim()) {
      toast.error('Please enter or select customer name.');
      return;
    }
    if (cart.length === 0) {
      toast.error('Please add at least one product.');
      return;
    }
    if (!editingChallan && !autoIncrement && !customChallanNo.trim()) {
      toast.error('Enter a Challan Number or enable Auto-Increment.');
      return;
    }

    setSubmitting(true);
    try {
      const payload = {
        challan_prefix: challanPrefix || 'SCH',
        custom_challan_number: customChallanNo.trim() || null,
        auto_increment: autoIncrement,
        challan_date: challanDate ? `${challanDate}T00:00:00` : null,
        warehouse_id: warehouseId ? parseInt(warehouseId, 10) : null,
        godown: godown.trim() || null,
        deduct_inventory: deductInventory,
        save_customer: true,
        customer_name: customer.name.trim(),
        customer_mobile: customer.mobile.trim() || null,
        customer_phone: (customer.phone || customer.mobile).trim() || null,
        customer_gstin: invoiceType === 'B2B' ? customer.gstin.trim().toUpperCase() || null : null,
        customer_address: customer.address.trim() || null,
        customer_state: customer.state,
        customer_state_code: customer.state_code || '04',
        invoice_type: invoiceType,
        payment_terms: paymentTerms,
        salesman: salesman.trim() || 'NIL',
        items: cart.map((row) => ({
          product_id: row.product_id || null,
          sku: row.sku,
          product_name: row.product_name,
          pack_grade: row.pack_grade,
          hsn_sac: row.hsn_sac,
          unit: row.unit || 'PCS',
          quantity: Number(row.quantity || 1),
          free_qty: Number(row.free_qty || 0),
          selling_price: Number(Number(row.selling_price || 0).toFixed(2)),
          cd_percent: Number(Number(row.cd_percent || 0).toFixed(2)),
          sch_value: row.sch_value || '',
          gst_rate: Number(Number(row.gst_rate || 0).toFixed(2)),
        })),
      };

      const saved = editingChallan
        ? await deliveryChallanService.updateSalesChallan(editingChallan.id, payload)
        : await deliveryChallanService.createSalesChallan(payload);
      toast.success(
        editingChallan
          ? `Sales Challan ${saved.challan_number} updated!`
          : `Sales Challan ${saved.challan_number} created & customer saved!`
      );
      resetFormState();
      setPreviewChallan(saved);
      setActiveTab('list');
      refetchList();
      refetchNext();
      queryClient.invalidateQueries({ queryKey: ['customers'] });
      queryClient.invalidateQueries({ queryKey: ['inventory'] });
    } catch (err) {
      toast.error(err.response?.data?.detail || err.message || 'Failed to save Sales Challan');
    } finally {
      setSubmitting(false);
    }
  };

  const openConvertModal = (challan) => {
    const shipMeta = challan.shipping_snapshot || {};
    const extras = {};
    (shipMeta.item_extras || []).forEach((ex) => {
      if (ex && ex.index !== undefined) extras[ex.index] = ex;
    });
    const buyer = challan.buyer_snapshot || {};
    setConvertChallan(challan);
    setConvertPrefix('GST');
    setConvertCustomNo('');
    setConvertPayMethod(buyer.payment_terms || 'Credit');
    setConvertInvType(buyer.invoice_type || (buyer.gstin ? 'B2B' : 'B2C'));
    setPriceIncreasePct('0');
    setConvertItems(
      (challan.items || []).map((it, idx) => {
        const ext = extras[idx] || {};
        const basePrice = Number(it.unit_price || 0);
        return {
          product_id: it.product_id,
          sku: it.sku_snapshot || '',
          product_name: it.product_name_snapshot || '',
          hsn_sac: it.hsn_snapshot || '',
          unit: it.unit_snapshot || 'PCS',
          pack_grade: ext.pack_grade || '',
          quantity: Number(it.quantity || 1),
          base_price: basePrice,
          selling_price: basePrice,
          discount_percent: Number(ext.cd_percent || 0),
          gst_rate: Number(it.tax_rate || 18),
        };
      })
    );
  };

  const applyBulkIncrease = (pctStr) => {
    setPriceIncreasePct(String(pctStr));
    const pct = Number(pctStr || 0);
    const factor = 1 + pct / 100;
    setConvertItems((prev) =>
      prev.map((row) => ({
        ...row,
        selling_price: Number((row.base_price * factor).toFixed(2)),
      }))
    );
  };

  const handleConfirmConvert = async () => {
    if (!convertChallan) return;
    setConverting(true);
    try {
      const res = await deliveryChallanService.convertChallanToBill(convertChallan.id, {
        invoice_prefix: convertPrefix,
        custom_invoice_number: convertCustomNo.trim() || null,
        invoice_type: convertInvType,
        payment_method: convertPayMethod,
        price_increase_percent: Number(priceIncreasePct || 0),
        items: convertItems.map((it) => ({
          product_id: it.product_id,
          sku: it.sku,
          product_name: it.product_name,
          hsn_sac: it.hsn_sac,
          unit: it.unit,
          pack_grade: it.pack_grade,
          quantity: Number(it.quantity || 1),
          selling_price: Number(it.selling_price || 0),
          discount_percent: Number(it.discount_percent || 0),
          gst_rate: Number(it.gst_rate || 0),
        })),
      });
      toast.success(`Converted ${res.challan_number} to Bill ${res.invoice_number}!`);
      setConvertChallan(null);
      refetchList();
      queryClient.invalidateQueries({ queryKey: ['nextInvoiceNumber'] });
      if (res.sale_id) {
        navigate(`/sales/${res.sale_id}/invoice`);
      }
    } catch (err) {
      toast.error(err.response?.data?.detail || err.message || 'Conversion failed');
    } finally {
      setConverting(false);
    }
  };

  const handleExportRegister = async (format) => {
    setExportingFormat(format);
    try {
      const response = await reportsService.downloadSeriesReport({
        reportType: 'sales_challans',
        series: 'SCH',
        dateFrom: dateFrom || undefined,
        dateTo: dateTo || undefined,
        format,
      });
      const contentDisposition = response.headers['content-disposition'] || '';
      let filename = `Sales_Challan_Register.${format === 'excel' ? 'xlsx' : 'csv'}`;
      const match = contentDisposition.match(/filename="?([^"]+)"?/);
      if (match && match[1]) filename = match[1];
      const blob = new Blob([response.data], {
        type:
          format === 'excel'
            ? 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            : 'text/csv;charset=utf-8;',
      });
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.setAttribute('download', filename);
      document.body.appendChild(link);
      link.click();
      link.parentNode.removeChild(link);
      window.URL.revokeObjectURL(url);
      toast.success(`Downloaded ${filename}`);
    } catch (err) {
      toast.error(err?.response?.data?.detail || 'Failed to export Sales Challan Register');
    } finally {
      setExportingFormat(null);
    }
  };

  const handleCancelChallan = async (challan) => {
    if (!window.confirm(`Cancel Sales Challan ${challan.challan_number}? Stock deductions will be reverted.`)) return;
    try {
      await deliveryChallanService.cancelChallan(challan.id);
      toast.success(`Cancelled ${challan.challan_number}`);
      refetchList();
      queryClient.invalidateQueries({ queryKey: ['inventory'] });
    } catch (err) {
      toast.error(err.response?.data?.detail || 'Cancel failed');
    }
  };

  const filteredChallans = useMemo(() => {
    const q = listSearch.trim().toLowerCase();
    return challans.filter((c) => {
      if (dateFrom || dateTo) {
        const rawDt = c.challan_date || c.created_at;
        const isoDay = rawDt ? String(rawDt).slice(0, 10) : '';
        if (dateFrom && isoDay && isoDay < dateFrom) return false;
        if (dateTo && isoDay && isoDay > dateTo) return false;
      }
      if (!q) return true;
      return (
        (c.challan_number || '').toLowerCase().includes(q) ||
        (c.buyer_snapshot?.name || '').toLowerCase().includes(q) ||
        (c.converted_invoice_number || '').toLowerCase().includes(q)
      );
    });
  }, [challans, listSearch, dateFrom, dateTo]);

  const registerNetTotal = useMemo(() => {
    return filteredChallans.reduce((sum, c) => {
      if (c.status === 'Cancelled') return sum;
      const shipMeta = c.shipping_snapshot || {};
      const netAmt =
        shipMeta.net_amount !== undefined
          ? Number(shipMeta.net_amount)
          : (c.items || []).reduce((acc, it) => acc + Number(it.total_price || 0), 0);
      return sum + Math.round(netAmt || 0);
    }, 0);
  }, [filteredChallans]);

  const seriesChoices = useMemo(() => {
    const list = ['GST', 'JGST', 'AFN', 'MFN'];
    if (!isBkr) list.push('SERVICE');
    if (!isJspl) list.push('BKR');
    return list;
  }, [isBkr, isJspl]);

  return (
    <div className={styles.container}>
      <div className={`${styles.header} ${styles.noPrint}`}>
        <div className={styles.titleGroup}>
          <h2>Sales Challan ({challanPrefix} Series)</h2>
          <p className={styles.subtitle}>
            Create POS-style Sales Challans with auto-increment ({nextPreview?.formatted_next_number || 'SCH-...'}), print in official format, and convert to Tax Invoice with optional price markup.
          </p>
        </div>
        <div className={styles.tabBar}>
          <button
            type="button"
            className={`${styles.tabBtn} ${activeTab === 'list' ? styles.tabBtnActive : ''}`}
            onClick={() => setActiveTab('list')}
          >
            Sales Challan Register ({challans.length})
          </button>
          <button
            type="button"
            className={`${styles.tabBtn} ${activeTab === 'create' ? styles.tabBtnActive : ''}`}
            onClick={() => {
              if (editingChallan) resetFormState();
              setActiveTab('create');
            }}
          >
            {editingChallan ? `Editing ${editingChallan.challan_number}` : '+ New Sales Challan'}
          </button>
        </div>
      </div>

      {activeTab === 'create' ? (
        <form onSubmit={handleCreateChallan} className={`${styles.creatorGrid} ${styles.noPrint}`}>
          {editingChallan && (
            <div
              style={{
                gridColumn: '1 / -1',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                background: '#eff6ff',
                border: '1px solid #93c5fd',
                color: '#1e3a8a',
                padding: '10px 14px',
                borderRadius: '8px',
                fontSize: '13.5px',
                fontWeight: 600,
              }}
            >
              <span>
                Editing Sales Challan: <strong>{editingChallan.challan_number}</strong> (Stock changes will reconcile automatically)
              </span>
              <button
                type="button"
                className={styles.secondaryBtn}
                onClick={() => {
                  resetFormState();
                  setActiveTab('list');
                }}
              >
                <FiX /> Cancel Edit
              </button>
            </div>
          )}
          {/* Left: Product Search & Cart */}
          <div>
            <div className={styles.card}>
              <h3 className={styles.cardTitle}>1. Add Products (by Name or SKU)</h3>
              <div className={styles.searchWrap}>
                <input
                  type="text"
                  className={styles.searchInput}
                  placeholder="Type product name or SKU (e.g. LG0971 or Lawns)..."
                  value={productQuery}
                  onChange={(e) => setProductQuery(e.target.value)}
                />
                {debouncedQuery.trim().length >= 2 && searchProducts.length > 0 && (
                  <div className={styles.dropdown}>
                    {searchProducts.map((p) => (
                      <div key={p.id} className={styles.dropdownItem} onClick={() => addProduct(p)}>
                        <div>
                          <strong>{p.sku}</strong> — {p.name}
                        </div>
                        <div style={{ color: '#475569', whiteSpace: 'nowrap' }}>
                          Stock: {p.available_stock ?? 0} | ₹{Number(p.default_price || 0).toFixed(2)}
                          {p.purchase_rate != null && (
                            <span style={{ marginLeft: '6px', color: '#64748b', fontSize: '11px' }} title="Cashier-only purchase rate (not on challan)">
                              (Buy: ₹{Number(p.purchase_rate).toFixed(2)})
                            </span>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className={styles.cartTableWrap}>
                <table className={styles.cartTable}>
                  <thead>
                    <tr>
                      <th>Item Name</th>
                      <th>Pack</th>
                      <th>HSN</th>
                      <th>Qty</th>
                      <th>Free</th>
                      <th>Rate</th>
                      <th>CD%</th>
                      <th>SCH</th>
                      <th>Tax%</th>
                      <th style={{ textAlign: 'right' }}>Amount</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {cart.length === 0 ? (
                      <tr>
                        <td colSpan="11" style={{ textAlign: 'center', padding: '24px', color: '#94a3b8' }}>
                          Search and select products above to build the Sales Challan.
                        </td>
                      </tr>
                    ) : (
                      cart.map((row, idx) => {
                        const gross = Number(row.quantity || 0) * Number(row.selling_price || 0);
                        const taxable = Math.max(0, gross - (gross * Number(row.cd_percent || 0)) / 100);
                        return (
                          <tr key={row.product_id || idx}>
                            <td style={{ minWidth: '170px' }}>
                              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                                <span style={{ fontSize: '11px', fontWeight: 700, color: '#2563eb' }}>{row.sku}</span>
                                {row.purchase_rate != null && (
                                  <span style={{ fontSize: '10px', color: '#475569', background: '#f1f5f9', padding: '1px 5px', borderRadius: '4px' }} title="Cashier only — not printed on challan">
                                    Buy: ₹{Number(row.purchase_rate).toFixed(2)}
                                  </span>
                                )}
                              </div>
                              <input
                                type="text"
                                className={styles.input}
                                value={row.product_name}
                                onChange={(e) => updateCartRow(idx, 'product_name', e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="text"
                                className={styles.textInputSm}
                                placeholder="540-20"
                                value={row.pack_grade}
                                onChange={(e) => updateCartRow(idx, 'pack_grade', e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="text"
                                className={styles.textInputSm}
                                value={row.hsn_sac}
                                onChange={(e) => updateCartRow(idx, 'hsn_sac', e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="number"
                                min="1"
                                className={styles.numInput}
                                value={row.quantity}
                                onChange={(e) => updateCartRow(idx, 'quantity', e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="number"
                                min="0"
                                className={styles.numInput}
                                style={{ width: '54px' }}
                                value={row.free_qty}
                                onChange={(e) => updateCartRow(idx, 'free_qty', e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="number"
                                step="0.01"
                                className={styles.numInput}
                                value={row.selling_price}
                                onChange={(e) => updateCartRow(idx, 'selling_price', e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="number"
                                step="0.01"
                                min="0"
                                max="100"
                                className={styles.numInput}
                                style={{ width: '56px' }}
                                value={row.cd_percent}
                                onChange={(e) => updateCartRow(idx, 'cd_percent', e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="text"
                                className={styles.textInputSm}
                                style={{ width: '54px' }}
                                value={row.sch_value}
                                onChange={(e) => updateCartRow(idx, 'sch_value', e.target.value)}
                              />
                            </td>
                            <td>
                              <input
                                type="number"
                                step="0.01"
                                className={styles.numInput}
                                style={{ width: '56px' }}
                                value={row.gst_rate}
                                onChange={(e) => updateCartRow(idx, 'gst_rate', e.target.value)}
                              />
                            </td>
                            <td style={{ textAlign: 'right', fontWeight: 700, whiteSpace: 'nowrap', paddingTop: '12px' }}>
                              ₹{taxable.toFixed(2)}
                            </td>
                            <td>
                              <button
                                type="button"
                                className={styles.dangerBtn}
                                onClick={() => setCart((prev) => prev.filter((_, i) => i !== idx))}
                              >
                                <FiTrash2 />
                              </button>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          {/* Right: Customer & Challan Series */}
          <div>
            <div className={styles.card}>
              <h3 className={styles.cardTitle}>2. Customer Details (Search & Auto-Save)</h3>
              <div className={styles.searchWrap}>
                <label style={{ display: 'block', fontSize: '12px', fontWeight: 600, color: '#475569', marginBottom: '4px' }}>
                  Party / Customer Name * (type to search saved customers or add new)
                </label>
                <input
                  type="text"
                  className={styles.searchInput}
                  placeholder="e.g. RAMAN SINGAL"
                  value={customer.name}
                  onFocus={() => setShowCustDropdown(true)}
                  onBlur={() => setTimeout(() => setShowCustDropdown(false), 180)}
                  onChange={(e) => {
                    setCustomer({ ...customer, name: e.target.value });
                    setShowCustDropdown(true);
                  }}
                />
                {showCustDropdown && filteredCustomers.length > 0 && (
                  <div className={styles.dropdown}>
                    {filteredCustomers.map((c) => (
                      <div key={c.id} className={styles.dropdownItem} onMouseDown={() => handleSelectCustomer(c)}>
                        <strong>{c.name}</strong>
                        <span style={{ color: '#64748b' }}>
                          {c.mobile || c.phone || ''} {c.gstin ? `• ${c.gstin}` : ''}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className={styles.formGrid}>
                <div className={styles.field}>
                  <label>Phone / Mobile</label>
                  <input
                    type="text"
                    className={styles.input}
                    value={customer.mobile}
                    onChange={(e) => setCustomer({ ...customer, mobile: e.target.value, phone: e.target.value })}
                    placeholder="Phone number"
                  />
                </div>
                <div className={styles.field}>
                  <label>Bill Type</label>
                  <select className={styles.select} value={invoiceType} onChange={(e) => setInvoiceType(e.target.value)}>
                    <option value="B2C">B2C</option>
                    <option value="B2B">B2B (GSTIN)</option>
                  </select>
                </div>
                {invoiceType === 'B2B' && (
                  <div className={`${styles.field} ${styles.fullWidth}`}>
                    <label>Party GSTIN</label>
                    <input
                      type="text"
                      className={styles.input}
                      value={customer.gstin}
                      onChange={(e) => {
                        const val = e.target.value.toUpperCase();
                        const sc = val.length >= 2 && /^\d{2}/.test(val) ? val.substring(0, 2) : customer.state_code;
                        const st = INDIAN_STATES.find((s) => s.code === sc);
                        setCustomer({
                          ...customer,
                          gstin: val,
                          state_code: sc,
                          state: st ? st.name : customer.state,
                        });
                      }}
                      placeholder="15-digit GSTIN"
                    />
                  </div>
                )}
                <div className={styles.field}>
                  <label>GST State</label>
                  <select
                    className={styles.select}
                    value={customer.state}
                    onChange={(e) => {
                      const st = INDIAN_STATES.find((s) => s.name === e.target.value);
                      setCustomer({
                        ...customer,
                        state: e.target.value,
                        state_code: st ? st.code : customer.state_code,
                      });
                    }}
                  >
                    {INDIAN_STATES.map((s) => (
                      <option key={s.code} value={s.name}>
                        {s.name} ({s.code})
                      </option>
                    ))}
                  </select>
                </div>
                <div className={styles.field}>
                  <label>State Code</label>
                  <input
                    type="text"
                    className={styles.input}
                    value={customer.state_code}
                    onChange={(e) => setCustomer({ ...customer, state_code: e.target.value })}
                  />
                </div>
                <div className={`${styles.field} ${styles.fullWidth}`}>
                  <label>Address</label>
                  <input
                    type="text"
                    className={styles.input}
                    value={customer.address}
                    onChange={(e) => setCustomer({ ...customer, address: e.target.value })}
                    placeholder="Optional party address"
                  />
                </div>
              </div>
            </div>

            <div className={styles.card}>
              <h3 className={styles.cardTitle}>3. Challan Series &amp; Auto-Increment</h3>
              <div className={styles.seriesPill}>
                Prev Challan: <strong>{nextPreview?.formatted_last_number || 'None'}</strong> &nbsp;|&nbsp; Next Auto:{' '}
                <strong style={{ color: '#15803d' }}>{nextPreview?.formatted_next_number || `${challanPrefix}-1`}</strong>
              </div>

              <div className={styles.formGrid}>
                <div className={styles.field}>
                  <label>Series Prefix</label>
                  <input
                    type="text"
                    className={styles.input}
                    value={challanPrefix}
                    onChange={(e) => setChallanPrefix(e.target.value.toUpperCase())}
                  />
                </div>
                <div className={styles.field}>
                  <label>Challan Date</label>
                  <input
                    type="date"
                    className={styles.input}
                    value={challanDate}
                    onChange={(e) => setChallanDate(e.target.value)}
                  />
                </div>
                <div className={`${styles.field} ${styles.fullWidth}`}>
                  <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={autoIncrement}
                      onChange={(e) => setAutoIncrement(e.target.checked)}
                    />
                    Auto-Increment Challan Number ({nextPreview?.formatted_next_number || 'SCH-...'})
                  </label>
                </div>
                <div className={`${styles.field} ${styles.fullWidth}`}>
                  <label>
                    {autoIncrement
                      ? 'Optional Override / Starting Number (syncs next to prev + 1)'
                      : 'Manual Challan Number *'}
                  </label>
                  <input
                    type="text"
                    className={styles.input}
                    value={customChallanNo}
                    onChange={(e) => setCustomChallanNo(e.target.value.toUpperCase())}
                    placeholder={
                      autoIncrement
                        ? `Leave blank for ${nextPreview?.formatted_next_number || `${challanPrefix}-...`}`
                        : `e.g. ${nextPreview?.formatted_next_number || `${challanPrefix}-1`}`
                    }
                  />
                </div>
                <div className={styles.field}>
                  <label>Warehouse / Godown</label>
                  <select
                    className={styles.select}
                    value={warehouseId}
                    onChange={(e) => {
                      setWarehouseId(e.target.value);
                      const wh = activeWarehouses.find((w) => String(w.id) === e.target.value);
                      if (wh) setGodown(wh.address ? `${wh.name}, ${wh.address}` : wh.name);
                    }}
                  >
                    {activeWarehouses.map((w) => (
                      <option key={w.id} value={w.id}>
                        {w.name} ({w.code})
                      </option>
                    ))}
                  </select>
                </div>
                <div className={styles.field}>
                  <label>Terms</label>
                  <select className={styles.select} value={paymentTerms} onChange={(e) => setPaymentTerms(e.target.value)}>
                    <option value="CREDIT">CREDIT</option>
                    <option value="CASH">CASH</option>
                  </select>
                </div>
                <div className={styles.field}>
                  <label>Godown Label on Print</label>
                  <input type="text" className={styles.input} value={godown} onChange={(e) => setGodown(e.target.value)} />
                </div>
                <div className={styles.field}>
                  <label>Salesman</label>
                  <input type="text" className={styles.input} value={salesman} onChange={(e) => setSalesman(e.target.value)} />
                </div>
                <div className={`${styles.field} ${styles.fullWidth}`}>
                  <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={deductInventory}
                      onChange={(e) => setDeductInventory(e.target.checked)}
                    />
                    Deduct warehouse inventory now (won&apos;t double-deduct when converted to Bill)
                  </label>
                </div>
              </div>

              <div style={{ marginTop: '14px', paddingTop: '12px', borderTop: '1px solid #e2e8f0', fontSize: '13px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
                  <span>Taxable Total ({cartTotals.qty} qty):</span>
                  <strong>₹{cartTotals.taxable.toFixed(2)}</strong>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
                  <span>GST Total:</span>
                  <strong>₹{cartTotals.tax.toFixed(2)}</strong>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
                  <span>Round Off:</span>
                  <span>{cartTotals.roundOff.toFixed(2)}</span>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '16px', fontWeight: 700, color: '#0f172a', marginTop: '6px' }}>
                  <span>Net Amount (Round Off):</span>
                  <span>₹{Math.round(cartTotals.netAmount).toLocaleString('en-IN')}</span>
                </div>
              </div>

              <button type="submit" className={styles.primaryBtn} style={{ width: '100%', justifyContent: 'center', marginTop: '14px' }} disabled={submitting}>
                <FiCheck /> {submitting ? 'Saving Challan...' : editingChallan ? `Save Changes (${editingChallan.challan_number})` : 'Generate Sales Challan'}
              </button>
            </div>
          </div>
        </form>
      ) : (
        <div className={`${styles.card} ${styles.noPrint}`}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '12px', marginBottom: '12px', flexWrap: 'wrap' }}>
            <div style={{ position: 'relative', flex: '1 1 260px', maxWidth: '380px' }}>
              <FiSearch style={{ position: 'absolute', left: '10px', top: '11px', color: '#94a3b8' }} />
              <input
                type="text"
                className={styles.searchInput}
                style={{ paddingLeft: '32px' }}
                placeholder="Search by Challan No (SCH-262), Customer Name, or Bill No..."
                value={listSearch}
                onChange={(e) => setListSearch(e.target.value)}
              />
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              <label style={{ fontSize: '12px', fontWeight: 600, color: '#475569' }}>From</label>
              <input
                type="date"
                className={styles.input}
                style={{ width: 'auto' }}
                value={dateFrom}
                onChange={(e) => setDateFrom(e.target.value)}
                title="From Date"
              />
              <span style={{ fontSize: '12.5px', color: '#64748b', fontWeight: 600 }}>to</span>
              <input
                type="date"
                className={styles.input}
                style={{ width: 'auto' }}
                value={dateTo}
                onChange={(e) => setDateTo(e.target.value)}
                title="To Date"
              />
              {(dateFrom || dateTo) && (
                <button
                  type="button"
                  className={styles.secondaryBtn}
                  onClick={() => {
                    setDateFrom('');
                    setDateTo('');
                  }}
                >
                  Clear
                </button>
              )}
              <button
                type="button"
                className={styles.secondaryBtn}
                disabled={Boolean(exportingFormat)}
                onClick={() => handleExportRegister('csv')}
                title="Download Sales Challan Register as CSV"
              >
                <FiDownload /> {exportingFormat === 'csv' ? 'Exporting...' : 'CSV'}
              </button>
              <button
                type="button"
                className={styles.secondaryBtn}
                disabled={Boolean(exportingFormat)}
                onClick={() => handleExportRegister('excel')}
                title="Download Sales Challan Register as Excel (.xlsx)"
              >
                <FiDownload /> {exportingFormat === 'excel' ? 'Exporting...' : 'Excel'}
              </button>
              <button
                type="button"
                className={styles.primaryBtn}
                onClick={() => {
                  resetFormState();
                  setActiveTab('create');
                }}
              >
                <FiPlus /> New Sales Challan
              </button>
            </div>
          </div>
          <div style={{ fontSize: '12.5px', color: '#475569', marginBottom: '10px', display: 'flex', gap: '16px', flexWrap: 'wrap' }}>
            <span>Showing <strong>{filteredChallans.length}</strong> challans</span>
            <span>Total Net Amount (Active + Converted): <strong>₹{registerNetTotal.toLocaleString('en-IN')}</strong></span>
          </div>

          <div className={styles.cartTableWrap}>
            <table className={styles.cartTable}>
              <thead>
                <tr>
                  <th>Challan No</th>
                  <th>Date</th>
                  <th>Customer</th>
                  <th>Items</th>
                  <th style={{ textAlign: 'right' }}>Net Amount</th>
                  <th>Status</th>
                  <th>Converted Bill</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {loadingList ? (
                  <tr>
                    <td colSpan="8" style={{ textAlign: 'center', padding: '24px' }}>Loading Sales Challans...</td>
                  </tr>
                ) : filteredChallans.length === 0 ? (
                  <tr>
                    <td colSpan="8" style={{ textAlign: 'center', padding: '24px', color: '#64748b' }}>
                      No Sales Challans yet. Click &quot;New Sales Challan&quot; to create your first {nextPreview?.formatted_next_number || 'SCH'} challan.
                    </td>
                  </tr>
                ) : (
                  filteredChallans.map((c) => {
                    const shipMeta = c.shipping_snapshot || {};
                    const netAmt =
                      shipMeta.net_amount !== undefined
                        ? Number(shipMeta.net_amount)
                        : (c.items || []).reduce((acc, it) => acc + Number(it.total_price || 0), 0);
                    const isConverted = Boolean(c.sale_id) || c.status === 'Converted';
                    const isCancelled = c.status === 'Cancelled';
                    return (
                      <tr key={c.id}>
                        <td><strong>{c.challan_number}</strong></td>
                        <td>{formatDate(c.challan_date || c.created_at)}</td>
                        <td>
                          <strong>{c.buyer_snapshot?.name || '-'}</strong>
                          {c.buyer_snapshot?.phone && (
                            <div style={{ fontSize: '11px', color: '#64748b' }}>{c.buyer_snapshot.phone}</div>
                          )}
                        </td>
                        <td>{(c.items || []).length} items</td>
                        <td style={{ textAlign: 'right', fontWeight: 700 }}>₹{Math.round(netAmt || 0).toLocaleString('en-IN')}</td>
                        <td>
                          <span
                            className={`${styles.badge} ${
                              isCancelled
                                ? styles.badgeCancelled
                                : isConverted
                                ? styles.badgeConverted
                                : styles.badgeActive
                            }`}
                          >
                            {isCancelled ? 'Cancelled' : isConverted ? 'Converted' : 'Active'}
                          </span>
                        </td>
                        <td>
                          {c.sale_id ? (
                            <button
                              type="button"
                              className={styles.secondaryBtn}
                              onClick={() => navigate(`/sales/${c.sale_id}/invoice`)}
                            >
                              {c.converted_invoice_number || `Bill #${c.sale_id}`}
                            </button>
                          ) : (
                            '-'
                          )}
                        </td>
                        <td>
                          <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                            <button type="button" className={styles.secondaryBtn} onClick={() => setPreviewChallan(c)}>
                              <FiPrinter /> View / Print
                            </button>
                            {!isConverted && !isCancelled && (
                              <>
                                <button type="button" className={styles.secondaryBtn} onClick={() => startEditChallan(c)}>
                                  <FiEdit2 /> Edit
                                </button>
                                <button type="button" className={styles.convertBtn} onClick={() => openConvertModal(c)}>
                                  <FiArrowRightCircle /> Convert to Bill
                                </button>
                                <button type="button" className={styles.dangerBtn} onClick={() => handleCancelChallan(c)}>
                                  Cancel
                                </button>
                              </>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Print / View Sales Challan Modal */}
      {previewChallan && (
        <div className={styles.modalOverlay}>
          <div className={styles.modalBox}>
            <div className={`${styles.modalHeader} ${styles.noPrint}`}>
              <h3 style={{ margin: 0 }}>Sales Challan: {previewChallan.challan_number}</h3>
              <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                {!previewChallan.sale_id && previewChallan.status !== 'Cancelled' && (
                  <>
                    <button
                      type="button"
                      className={styles.secondaryBtn}
                      onClick={() => {
                        const target = previewChallan;
                        setPreviewChallan(null);
                        startEditChallan(target);
                      }}
                    >
                      <FiEdit2 /> Edit
                    </button>
                    <button
                      type="button"
                      className={styles.convertBtn}
                      onClick={() => {
                        const target = previewChallan;
                        setPreviewChallan(null);
                        openConvertModal(target);
                      }}
                    >
                      <FiArrowRightCircle /> Convert to Bill
                    </button>
                  </>
                )}
                <button type="button" className={styles.primaryBtn} onClick={handlePrintChallan}>
                  <FiPrinter /> Print Challan
                </button>
                <button type="button" className={styles.secondaryBtn} onClick={handleDownloadChallanPdf}>
                  <FiDownload /> PDF
                </button>
                <button type="button" className={styles.secondaryBtn} onClick={() => setPreviewChallan(null)}>
                  <FiX /> Close
                </button>
              </div>
            </div>
            <div className="print-only">
              <SalesChallanRenderer challan={previewChallan} ref={challanPrintRef} />
            </div>
          </div>
        </div>
      )}

      {/* Convert to Bill Modal (with Price Increase % & Item Price Editing) */}
      {convertChallan && (
        <div className={`${styles.modalOverlay} ${styles.noPrint}`}>
          <div className={styles.modalBox}>
            <div className={styles.modalHeader}>
              <div>
                <h3 style={{ margin: 0 }}>Convert {convertChallan.challan_number} to Bill</h3>
                <div style={{ fontSize: '12.5px', color: '#64748b', marginTop: '2px' }}>
                  Customer: <strong>{convertChallan.buyer_snapshot?.name}</strong> • Adjust price markup or individual rates before generating final bill
                </div>
              </div>
              <button type="button" className={styles.secondaryBtn} onClick={() => setConvertChallan(null)}>
                <FiX />
              </button>
            </div>

            <div className={styles.formGrid} style={{ marginBottom: '14px' }}>
              <div className={styles.field}>
                <label>Bill Series</label>
                <select className={styles.select} value={convertPrefix} onChange={(e) => setConvertPrefix(e.target.value)}>
                  {seriesChoices.map((s) => (
                    <option key={s} value={s}>{s}-</option>
                  ))}
                  <option value="CUSTOM">Custom</option>
                </select>
              </div>
              <div className={styles.field}>
                <label>Bill Number (Next Auto: {convertNextBill?.formatted_next_number || `${convertPrefix}-...`})</label>
                <input
                  type="text"
                  className={styles.input}
                  value={convertCustomNo}
                  onChange={(e) => setConvertCustomNo(e.target.value.toUpperCase())}
                  placeholder={`Leave blank for ${convertNextBill?.formatted_next_number || 'auto'}`}
                />
              </div>
              <div className={styles.field}>
                <label>Invoice Type</label>
                <select className={styles.select} value={convertInvType} onChange={(e) => setConvertInvType(e.target.value)}>
                  <option value="B2C">B2C</option>
                  <option value="B2B">B2B</option>
                </select>
              </div>
              <div className={styles.field}>
                <label>Payment Method</label>
                <select className={styles.select} value={convertPayMethod} onChange={(e) => setConvertPayMethod(e.target.value)}>
                  <option value="Credit">Credit</option>
                  <option value="Cash">Cash</option>
                  <option value="UPI">UPI</option>
                  <option value="Card">Card</option>
                  <option value="Bank Transfer">Bank Transfer</option>
                </select>
              </div>
              <div className={`${styles.field} ${styles.fullWidth}`}>
                <label>Increase Price Markup (%)</label>
                <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
                  <input
                    type="number"
                    step="0.5"
                    className={styles.numInput}
                    style={{ width: '90px' }}
                    value={priceIncreasePct}
                    onChange={(e) => applyBulkIncrease(e.target.value)}
                  />
                  {[0, 5, 10, 15, 20].map((pct) => (
                    <button
                      key={pct}
                      type="button"
                      className={styles.secondaryBtn}
                      onClick={() => applyBulkIncrease(pct)}
                    >
                      +{pct}%
                    </button>
                  ))}
                </div>
              </div>
            </div>

            <div className={styles.cartTableWrap}>
              <table className={styles.cartTable}>
                <thead>
                  <tr>
                    <th>SKU / Item</th>
                    <th>Qty</th>
                    <th style={{ textAlign: 'right' }}>Challan Rate</th>
                    <th>New Bill Rate (₹)</th>
                    <th>CD%</th>
                    <th>GST%</th>
                    <th style={{ textAlign: 'right' }}>Line Total</th>
                  </tr>
                </thead>
                <tbody>
                  {convertItems.map((it, idx) => {
                    const gross = Number(it.quantity || 0) * Number(it.selling_price || 0);
                    const taxable = Math.max(0, gross - (gross * Number(it.discount_percent || 0)) / 100);
                    const lineTotal = taxable * (1 + Number(it.gst_rate || 0) / 100);
                    return (
                      <tr key={idx}>
                        <td>
                          <strong>{it.sku}</strong> — {it.product_name}
                        </td>
                        <td>{it.quantity}</td>
                        <td style={{ textAlign: 'right', color: '#64748b' }}>₹{it.base_price.toFixed(2)}</td>
                        <td>
                          <input
                            type="number"
                            step="0.01"
                            className={styles.numInput}
                            value={it.selling_price}
                            onChange={(e) =>
                              setConvertItems((prev) =>
                                prev.map((r, i) => (i === idx ? { ...r, selling_price: Number(e.target.value) } : r))
                              )
                            }
                          />
                        </td>
                        <td>{it.discount_percent}%</td>
                        <td>{it.gst_rate}%</td>
                        <td style={{ textAlign: 'right', fontWeight: 700 }}>₹{lineTotal.toFixed(2)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '10px', marginTop: '16px', paddingTop: '12px', borderTop: '1px solid #e2e8f0' }}>
              <button type="button" className={styles.secondaryBtn} onClick={() => setConvertChallan(null)}>
                Cancel
              </button>
              <button type="button" className={styles.convertBtn} style={{ padding: '10px 18px', fontSize: '14px' }} onClick={handleConfirmConvert} disabled={converting}>
                <FiCheck /> {converting ? 'Converting...' : 'Generate Final Bill'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
