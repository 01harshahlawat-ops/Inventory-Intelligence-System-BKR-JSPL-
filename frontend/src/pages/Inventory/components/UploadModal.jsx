import React, { useState } from 'react';
import { Modal } from '../../../components/Modal/Modal';
import { SmartInventoryUploader } from './SmartInventoryUploader';

export const UploadModal = ({ isOpen, onClose, warehouses = [] }) => {
  const [hasPreview, setHasPreview] = useState(false);

  return (
    <Modal
      isOpen={isOpen}
      onClose={() => {
        setHasPreview(false);
        onClose();
      }}
      title="Inventory Bot — Upload & Stock Verification"
      maxWidth={hasPreview ? '960px' : '900px'}
    >
      <SmartInventoryUploader
        warehouses={warehouses}
        isModal={true}
        inputId="modal-inventory-bot-upload"
        onCancel={() => {
          setHasPreview(false);
          onClose();
        }}
        onCompleted={() => {
          setHasPreview(false);
          onClose();
        }}
      />
    </Modal>
  );
};
