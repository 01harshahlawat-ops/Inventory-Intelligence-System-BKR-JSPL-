import React, { useEffect, useRef } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import PageContainer from '../../components/layout/PageContainer';
import { Card } from '../../components/Card/Card';
import { warehouseService } from '../../services/warehouse';
import useCompanyStore from '../../stores/useCompanyStore';
import { SmartInventoryUploader } from '../Inventory/components/SmartInventoryUploader';
import { MtrBotUploader } from '../Inventory/components/MtrBotUploader';

const InventoryBotPage = () => {
  const companyId = useCompanyStore((state) => state.companyId);
  const [searchParams] = useSearchParams();
  const mtrSectionRef = useRef(null);

  const { data: warehouses = [] } = useQuery({
    queryKey: ['warehouses', companyId],
    queryFn: () => warehouseService.getWarehouses(),
    enabled: !!companyId,
  });

  useEffect(() => {
    if (searchParams.get('tab') === 'mtr' && mtrSectionRef.current) {
      mtrSectionRef.current.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, [searchParams]);

  return (
    <PageContainer title="Inventory Bot">
      <Card>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: '0.75rem', marginBottom: '1rem' }}>
          <div>
            <h3 style={{ margin: '0 0 0.35rem 0', fontSize: '1.05rem' }}>Automated Inventory Sheet &amp; Document Assistant</h3>
            <p style={{ margin: 0, fontSize: '0.88rem', color: 'var(--color-neutral-600)' }}>
              Upload Excel, CSV, PDF, or handwritten stock slips. Inventory Bot reads the quantities against your SKUs, checks current warehouse stock, and confirms warehouse &amp; movement details with you before updating Inventory History.
            </p>
          </div>
          <button
            type="button"
            onClick={() => mtrSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })}
            style={{
              padding: '6px 12px',
              borderRadius: '6px',
              border: '1px solid #93c5fd',
              background: '#eff6ff',
              color: '#1e40af',
              fontWeight: 600,
              fontSize: '0.82rem',
              cursor: 'pointer',
              whiteSpace: 'nowrap',
            }}
          >
            Jump to Upload MTR (Bot) ↓
          </button>
        </div>
        <SmartInventoryUploader warehouses={Array.isArray(warehouses) ? warehouses : []} isModal={false} inputId="page-inventory-bot-upload" />
      </Card>

      <div ref={mtrSectionRef} id="upload-mtr-bot-section" style={{ marginTop: '1.5rem' }}>
        <Card>
          <div style={{ marginBottom: '1rem' }}>
            <h3 style={{ margin: '0 0 0.35rem 0', fontSize: '1.05rem' }}>Upload Amazon Orders Excel or MTR (Inventory &amp; Reports Bot)</h3>
            <p style={{ margin: 0, fontSize: '0.88rem', color: 'var(--color-neutral-600)' }}>
              Upload Seller Central GST MTR (B2C / B2B CSV/Excel) OR an Amazon All Orders / Order Report (Excel, CSV, TSV, TXT) anytime — ideal for BKR before SP-API is active or month-end reconciliation. The Bot marks Shipped/Cancelled orders, deducts warehouse/FC inventory without double-deducting, and updates Sales, 86-Col MTR, and Return reports.
            </p>
          </div>
          <MtrBotUploader inputId="page-inventory-bot-mtr-upload" />
        </Card>
      </div>
    </PageContainer>
  );
};

export default InventoryBotPage;
