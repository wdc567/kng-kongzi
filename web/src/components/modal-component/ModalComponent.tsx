import React from 'react';
import { Modal, Button } from 'antd';
import { t } from '@/i18n';
import './ModalComponent.less';

interface ModalComponentProps {
  open: boolean;
  title: string;
  content: string;
  onClose: () => void;
  onOk?: () => void;
  okText?: string;
  cancelText?: string;
}

const ModalComponent: React.FC<ModalComponentProps> = ({
  open,
  title,
  content,
  onClose,
  onOk,
  okText = t('ok'),
  cancelText = t('cancel')
}) => {
  return (
    <Modal
      title={title}
      open={open}
      onCancel={onClose}
      footer={[
        <Button key="back" onClick={onClose}>
          {cancelText}
        </Button>,
        onOk && (
          <Button key="submit" type="primary" onClick={onOk}>
            {okText}
          </Button>
        )
      ].filter(Boolean)}
      className="modal-component"
      width={800}
      zIndex={9999}
      style={{ top: 100 }}
    >
      <div className="modal-content">
        <pre style={{ 
          whiteSpace: 'pre-wrap', 
          wordBreak: 'break-word', 
          fontFamily: 'monospace', 
          fontSize: '12px',
          backgroundColor: '#1e1e1e',
          color: '#d4d4d4',
          padding: '10px',
          borderRadius: '4px',
          maxHeight: '60vh',
          overflow: 'auto'
        }}>
          {content}
        </pre>
      </div>
    </Modal>
  );
};

export default ModalComponent;