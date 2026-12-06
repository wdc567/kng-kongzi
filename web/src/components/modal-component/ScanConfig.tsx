import React, { useState, useEffect } from 'react';
import { Modal, Switch, Select, Input, Divider, Radio, Button, message } from 'antd';
import { t } from '@/i18n';
import { useScanStatus } from '@/contexts/ScanStatusContext';
import { do_request } from '@/services/common';
import './ModelConfig.less';

interface ScanConfigProps {
  open: boolean;
  onClose: () => void;
  disabled?: boolean;
}

const ScanConfig: React.FC<ScanConfigProps> = ({ open, onClose, disabled }) => {
  const { refreshStatus } = useScanStatus();
  const [loading, setLoading] = useState(false);

  // Local editable state
  const [enableImage, setEnableImage] = useState(true);
  const [enableTable, setEnableTable] = useState(true);
  const [enableEquation, setEnableEquation] = useState(true);
  const [parser, setParser] = useState('hybrid');
  const [mineruApiUrl, setMineruApiUrl] = useState('');
  const [doclingApiUrl, setDoclingApiUrl] = useState('');
  const [skipEntityExtraction, setSkipEntityExtraction] = useState(false);

  // Fetch from dedicated API on open
  useEffect(() => {
    if (open) {
      fetchScanConfig();
    }
  }, [open]);

  const fetchScanConfig = async () => {
    try {
      setLoading(true);
      const response = await do_request('/api/config/scan');
      if (!response.ok) {
        throw new Error('Failed to fetch scan configuration');
      }
      const data = await response.json();
      setEnableImage(data.enable_image);
      setEnableTable(data.enable_table);
      setEnableEquation(data.enable_equation);
      if (data.parser !== null) setParser(data.parser);
      if (data.mineru_api_url !== null) setMineruApiUrl(data.mineru_api_url);
      if (data.docling_api_url !== null) setDoclingApiUrl(data.docling_api_url);
      setSkipEntityExtraction(data.skip_entity_extraction);
    } catch (error) {
      console.error('Error fetching scan config:', error);
      message.error(t('failedFetchScanConfiguration'));
    } finally {
      setLoading(false);
    }
  };

  const handleSave = async () => {
    try {
      setLoading(true);
      const config = {
        enable_image: enableImage,
        enable_table: enableTable,
        enable_equation: enableEquation,
        parser: parser,
        mineru_api_url: mineruApiUrl || null,
        docling_api_url: doclingApiUrl || null,
        skip_entity_extraction: skipEntityExtraction,
      };
      const response = await do_request('/api/config/scan', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(config),
      });
      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || 'Failed to save scan configuration');
      }
      message.success(t('scanConfigSaved'));
      await refreshStatus();
    } catch (error) {
      console.error('Error saving scan config:', error);
      message.error(error instanceof Error ? error.message : t('failedSaveScanConfiguration'));
    } finally {
      setLoading(false);
    }
  };

  const handleResetToDefault = async () => {
    try {
      setLoading(true);
      const response = await do_request('/api/config/scan/reset', {
        method: 'POST',
      });
      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || 'Failed to reset scan configuration');
      }
      const data = await response.json();
      if (data.scan_config) {
        setEnableImage(data.scan_config.enable_image);
        setEnableTable(data.scan_config.enable_table);
        setEnableEquation(data.scan_config.enable_equation);
        setParser(data.scan_config.parser || 'hybrid');
        setMineruApiUrl(data.scan_config.mineru_api_url || '');
        setDoclingApiUrl(data.scan_config.docling_api_url || '');
        setSkipEntityExtraction(data.scan_config.skip_entity_extraction);
      }
      message.success(t('scanConfigResetToDefault'));
      await refreshStatus();
    } catch (error) {
      console.error('Error resetting scan config:', error);
      message.error(error instanceof Error ? error.message : t('failedResetScanConfiguration'));
    } finally {
      setLoading(false);
    }
  };

  const inputDisabled = loading || disabled;

  return (
    <Modal
      title={t('scanConfiguration')}
      open={open}
      onCancel={onClose}
      width={600}
      zIndex={1050}
      footer={[
        <Button key="reset" onClick={handleResetToDefault} danger loading={loading}>
          {t('resetToDefault')}
        </Button>,
        <Button key="cancel" onClick={onClose} disabled={loading}>
          {t('cancel')}
        </Button>,
        <Button key="save" type="primary" onClick={handleSave} loading={loading}>
          {t('saveConfiguration')}
        </Button>,
      ]}
    >
      <div className="model-config-modal">
        <Divider orientation="left" orientationMargin="0">
          {t('scanMode')}
        </Divider>
        <div style={{ marginBottom: '24px' }}>
          <Radio.Group
            value={skipEntityExtraction ? 'chunk' : 'graph'}
            onChange={(e) => setSkipEntityExtraction(e.target.value === 'chunk')}
            disabled={inputDisabled}
          >
            <Radio value="graph">{t('generateKnowledgeGraph')}</Radio>
            <Radio value="chunk">{t('chunkOnly')}</Radio>
          </Radio.Group>
        </div>

        <Divider orientation="left" orientationMargin="0">
          {t('parseOptions')}
        </Divider>
        <div style={{ display: 'flex', gap: '24px', marginBottom: '24px', alignItems: 'center' }}>
          <span style={{ fontSize: '12px', display: 'flex', alignItems: 'center', gap: '8px' }}>
            {t('enableImage')}
            <Switch size="small" checked={enableImage} onChange={setEnableImage} disabled={inputDisabled} />
          </span>
          <span style={{ fontSize: '12px', display: 'flex', alignItems: 'center', gap: '8px' }}>
            {t('enableTable')}
            <Switch size="small" checked={enableTable} onChange={setEnableTable} disabled={inputDisabled} />
          </span>
          <span style={{ fontSize: '12px', display: 'flex', alignItems: 'center', gap: '8px' }}>
            {t('enableEquation')}
            <Switch size="small" checked={enableEquation} onChange={setEnableEquation} disabled={inputDisabled} />
          </span>
          <span style={{ fontSize: '12px', display: 'flex', alignItems: 'center', gap: '8px' }}>
            {t('parser')}
            <Select
              size="small"
              value={parser}
              onChange={setParser}
              style={{ width: 110 }}
              disabled={inputDisabled}
              options={[
                { value: 'hybrid', label: 'Hybrid' },
                { value: 'mineru', label: 'MinerU' },
                { value: 'docling', label: 'Docling' },
              ]}
            />
          </span>
        </div>

        <Divider orientation="left" orientationMargin="0">
          {t('remoteService')}
        </Divider>
        <div style={{ display: 'flex', gap: '12px', marginBottom: '16px', alignItems: 'center' }}>
          <span style={{ fontSize: '12px', whiteSpace: 'nowrap', width: 120 }}>{t('mineruApiUrl')}</span>
          <Input
            size="small"
            value={mineruApiUrl}
            onChange={(e) => setMineruApiUrl(e.target.value)}
            placeholder="http://host:port"
            style={{ flex: 1 }}
            disabled={inputDisabled}
          />
        </div>
        <div style={{ display: 'flex', gap: '12px', marginBottom: '24px', alignItems: 'center' }}>
          <span style={{ fontSize: '12px', whiteSpace: 'nowrap', width: 120 }}>{t('doclingApiUrl')}</span>
          <Input
            size="small"
            value={doclingApiUrl}
            onChange={(e) => setDoclingApiUrl(e.target.value)}
            placeholder="http://host:port"
            style={{ flex: 1 }}
            disabled={inputDisabled}
          />
        </div>
      </div>
    </Modal>
  );
};

export default ScanConfig;
