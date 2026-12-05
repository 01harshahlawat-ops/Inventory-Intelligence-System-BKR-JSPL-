import React from 'react';
import { useQuery } from '@tanstack/react-query';
import PageContainer from '../../components/layout/PageContainer';
import { Card } from '../../components/Card/Card';
import { warehouseService } from '../../services/warehouse';
import useCompanyStore from '../../stores/useCompanyStore';
import { SmartInventoryUploader } from '../Inventory/components/SmartInventoryUploader';

const InventoryBotPage = () => {
  const companyId = useCompanyStore((state) => state.companyId);

  const { data: warehouses = [] } = useQuery({
    queryKey: ['warehouses', companyId],
    queryFn: () => warehouseService.getWarehouses(),
    enabled: !!companyId,
  });

  return (
    <PageContainer title="Inventory Bot">
      <Card>
        <div style={{ marginBottom: '1rem' }}>
          <h3 style={{ margin: '0 0 0.35rem 0', fontSize: '1.05rem' }}>Automated Inventory Sheet & Document Assistant</h3>
          <p style={{ margin: 0, fontSize: '0.88rem', color: 'var(--color-neutral-600)' }}>
            Upload Excel, CSV, PDF, or handwritten stock slips. Inventory Bot reads the quantities against your SKUs, checks current warehouse stock, and confirms warehouse & movement details with you before updating Inventory History.
          </p>
        </div>
        <SmartInventoryUploader warehouses={Array.isArray(warehouses) ? warehouses : []} isModal={false} inputId="page-inventory-bot-upload" />
      </Card>
    </PageContainer>
  );
};

export default InventoryBotPage;
