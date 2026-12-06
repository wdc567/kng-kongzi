import React, { useState, useEffect } from 'react';
import { Modal, Form, Input, InputNumber, message, Space, Divider, Alert, Button } from 'antd';
import { SettingOutlined } from '@ant-design/icons';
import { t } from '@/i18n';
import './ModelConfig.less';
import { do_request } from '@/services/common';

interface ModelConfigData {
  llm: {
    model?: string;
    base_url?: string;
    api_key?: string;
    max_tokens?: number | null;
  };
  vision: {
    model?: string;
    base_url?: string;
    api_key?: string;
    max_tokens?: number | null;
  };
  embedding: {
    model?: string;
    base_url?: string;
    api_key?: string;
    max_token_size?: number | null;
  };
}

interface ParameterFlags {
  model: boolean;
  api_key: boolean;
  base_url: boolean;
  max_tokens?: boolean;
  max_token_size?: boolean;
}

interface ModelFlags {
  llm: ParameterFlags;
  vision: ParameterFlags;
  embedding: ParameterFlags;
}

interface ModelConfigProps {
  open: boolean;
  onClose: () => void;
  disabled?: boolean;
}

const ModelConfig: React.FC<ModelConfigProps> = ({ open, onClose, disabled }) => {
  const [form] = Form.useForm();
  const [loading, setLoading] = useState(false);
  const [maskedParams, setMaskedParams] = useState<ModelFlags>({
    llm: { model: true, api_key: true, base_url: true, max_tokens: true },
    vision: { model: true, api_key: true, base_url: true, max_tokens: true },
    embedding: { model: true, api_key: true, base_url: true, max_token_size: true },
  });

  // Fetch current configuration when modal opens
  useEffect(() => {
    if (open) {
      fetchModelConfig();
    }
  }, [open]);

  const fetchModelConfig = async () => {
    try {
      setLoading(true);
      const response = await do_request('/api/config/model');
      if (!response.ok) {
        throw new Error(t('failedFetchModelConfiguration'));
      }
      const data: ModelConfigData = await response.json();

      // Check which parameters are masked (default config) vs visible (user config)
      // Model is masked when it's empty (default)
      setMaskedParams({
        llm: {
          model: data.llm?.model === '',
          api_key: data.llm?.api_key === '***',
          base_url: data.llm?.base_url === '',
          max_tokens: data.llm?.max_tokens === null || data.llm?.max_tokens === undefined,
        },
        vision: {
          model: data.vision?.model === '',
          api_key: data.vision?.api_key === '***',
          base_url: data.vision?.base_url === '',
          max_tokens: data.vision?.max_tokens === null || data.vision?.max_tokens === undefined,
        },
        embedding: {
          model: data.embedding?.model === '',
          api_key: data.embedding?.api_key === '***',
          base_url: data.embedding?.base_url === '',
          max_token_size: data.embedding?.max_token_size === null || data.embedding?.max_token_size === undefined,
        },
      });

      // Set form values
      form.setFieldsValue({
        llmModel: data.llm?.model || '',
        llmBaseUrl: data.llm?.base_url || '',
        llmApiKey: data.llm?.api_key === '***' ? '' : data.llm?.api_key,
        llmMaxTokens: data.llm?.max_tokens ?? undefined,
        visionModel: data.vision?.model || '',
        visionBaseUrl: data.vision?.base_url || '',
        visionApiKey: data.vision?.api_key === '***' ? '' : data.vision?.api_key,
        visionMaxTokens: data.vision?.max_tokens ?? undefined,
        embedModel: data.embedding?.model || '',
        embedBaseUrl: data.embedding?.base_url || '',
        embedApiKey: data.embedding?.api_key === '***' ? '' : data.embedding?.api_key,
        embedMaxTokenSize: data.embedding?.max_token_size ?? undefined,
      });
    } catch (error) {
      console.error('Error fetching model config:', error);
      message.error(t('failedLoadModelConfiguration'));
    } finally {
      setLoading(false);
    }
  };

  const handleResetParameter = async (modelType: 'llm' | 'vision' | 'embedding', paramName: 'model' | 'api_key' | 'base_url' | 'max_tokens' | 'max_token_size') => {
    try {
      setLoading(true);

      const response = await do_request(`/api/config/model/reset/${modelType}/${paramName}`, {
        method: 'POST',
      });

      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || t('failedResetParameter'));
      }

      message.success(t('parameterResetToDefaultSuccess', { modelType, paramName }));
      
      // Refresh the form to show updated values
      await fetchModelConfig();
    } catch (error) {
      console.error('Error resetting parameter:', error);
      message.error(error instanceof Error ? error.message : t('failedResetParameter'));
    } finally {
      setLoading(false);
    }
  };

  const handleSave = async () => {
    try {
      const values = await form.validateFields();
      setLoading(true);

      const config = {
        llm: {
          model: values.llmModel,
          base_url: values.llmBaseUrl,
          api_key: values.llmApiKey,
          max_tokens: values.llmMaxTokens || null,
        },
        vision: {
          model: values.visionModel,
          base_url: values.visionBaseUrl,
          api_key: values.visionApiKey,
          max_tokens: values.visionMaxTokens || null,
        },
        embedding: {
          model: values.embedModel,
          base_url: values.embedBaseUrl,
          api_key: values.embedApiKey,
          max_token_size: values.embedMaxTokenSize || null,
        },
      };

      const response = await do_request('/api/config/model', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(config),
      });

      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || t('failedSaveModelConfiguration'));
      }

      message.success(t('modelConfigurationUpdatedSuccess'));
      
      // Refresh the form to show updated values (now visible)
      await fetchModelConfig();
      // Don't close the modal, allow user to continue editing
    } catch (error) {
      console.error('Error saving model config:', error);
      message.error(error instanceof Error ? error.message : t('failedSaveModelConfiguration'));
    } finally {
      setLoading(false);
    }
  };

  const handleResetToDefault = async () => {
    try {
      setLoading(true);

      const response = await do_request('/api/config/model/reset', {
        method: 'POST',
      });

      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || t('failedResetModelConfiguration'));
      }

      message.success(t('modelConfigurationResetToDefaultSuccess'));

      // Refresh the form to show updated values (now masked)
      await fetchModelConfig();
      // Don't close the modal, allow user to continue editing
    } catch (error) {
      console.error('Error resetting model config:', error);
      message.error(error instanceof Error ? error.message : t('failedResetModelConfiguration'));
    } finally {
      setLoading(false);
    }
  };

  return (
    <Modal
      title={
        <Space>
          <SettingOutlined />
          <span>{t('modelConfiguration')}</span>
        </Space>
      }
      open={open}
      onCancel={onClose}
      onOk={handleSave}
      confirmLoading={loading}
      width={700}
      zIndex={1050}
      okText={t('saveConfiguration')}
      cancelText={t('cancel')}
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
        {(() => {
          const allMasked = maskedParams.llm.model && maskedParams.llm.api_key && maskedParams.llm.base_url && maskedParams.llm.max_tokens &&
            maskedParams.vision.model && maskedParams.vision.api_key && maskedParams.vision.base_url && maskedParams.vision.max_tokens &&
            maskedParams.embedding.model && maskedParams.embedding.api_key && maskedParams.embedding.base_url && maskedParams.embedding.max_token_size;
          const allVisible = !maskedParams.llm.model && !maskedParams.llm.api_key && !maskedParams.llm.base_url && !maskedParams.llm.max_tokens &&
            !maskedParams.vision.model && !maskedParams.vision.api_key && !maskedParams.vision.base_url && !maskedParams.vision.max_tokens &&
            !maskedParams.embedding.model && !maskedParams.embedding.api_key && !maskedParams.embedding.base_url && !maskedParams.embedding.max_token_size;
          return (
            <Alert
              message={allMasked ? t('defaultConfigurationAllHidden') : allVisible ? t('userConfigurationAllVisible') : t('mixedConfiguration')}
              description={allMasked ? t('allValuesFromServerStartupHidden') : allVisible ? t('allValuesConfiguredClickReset') : t('someValuesHiddenClickResetHidden')}
              type={allMasked ? "warning" : allVisible ? "success" : "info"}
              showIcon
              style={{ marginBottom: 24 }}
            />
          );
        })()}

        <Form
          form={form}
          layout="vertical"
          disabled={loading || disabled}
          initialValues={{
            llmModel: '',
            llmBaseUrl: '',
            llmApiKey: '',
            visionModel: '',
            visionBaseUrl: '',
            visionApiKey: '',
            embedModel: '',
            embedBaseUrl: '',
            embedApiKey: '',
            llmMaxTokens: undefined,
            visionMaxTokens: undefined,
            embedMaxTokenSize: undefined,
          }}
        >
          <Divider orientation="left" orientationMargin="0">
            {t('llmLargeLanguageModel')}
          </Divider>
          <Form.Item
            name="llmModel"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('modelName')} {maskedParams.llm.model && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('llm', 'model')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.llm.model}
                >
                  {maskedParams.llm.model ? t('locked') : t('reset')}
                </Button>
              </div>
            }
          >
            <Input placeholder={t('placeholderEgGpt4')} />
          </Form.Item>
          <Form.Item
            name="llmApiKey"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('apiKey')} {maskedParams.llm.api_key && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('llm', 'api_key')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.llm.api_key}
                >
                  {maskedParams.llm.api_key ? t('locked') : t('reset')}
                </Button>
              </div>
            }
            tooltip={maskedParams.llm.api_key ? t('defaultFromServerHiddenEnterOverride') : t('leaveEmptyKeepCurrentOrReset')}
          >
            <Input.Password placeholder={maskedParams.llm.api_key ? t('enterNewApiKeyOverrideDefault') : t('enterNewApiKeyOrLeaveEmpty')} />
          </Form.Item>
          <Form.Item
            name="llmBaseUrl"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('baseUrl')} {maskedParams.llm.base_url && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('llm', 'base_url')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.llm.base_url}
                >
                  {maskedParams.llm.base_url ? t('locked') : t('reset')}
                </Button>
              </div>
            }
            tooltip={maskedParams.llm.base_url ? t('defaultFromServerHiddenEnterOverride') : t('leaveEmptyKeepCurrentOrReset')}
          >
            <Input placeholder={t('placeholderEgOpenaiBaseUrl')} />
          </Form.Item>
          <Form.Item
            name="llmMaxTokens"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('maxTokens')} {maskedParams.llm.max_tokens && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('llm', 'max_tokens')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.llm.max_tokens}
                >
                  {maskedParams.llm.max_tokens ? t('locked') : t('reset')}
                </Button>
              </div>
            }
            tooltip={t('maxTokensTooltip')}
          >
            <InputNumber min={0} style={{ width: '100%' }} placeholder={t('placeholderMaxTokens')} />
          </Form.Item>

          <Divider orientation="left" orientationMargin="0">
            {t('visionModelVlm')}
          </Divider>
          <Form.Item
            name="visionModel"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('modelName')} {maskedParams.vision.model && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('vision', 'model')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.vision.model}
                >
                  {maskedParams.vision.model ? t('locked') : t('reset')}
                </Button>
              </div>
            }
          >
            <Input placeholder={t('placeholderEgGpt4VisionPreview')} />
          </Form.Item>
          <Form.Item
            name="visionApiKey"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('apiKey')} {maskedParams.vision.api_key && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('vision', 'api_key')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.vision.api_key}
                >
                  {maskedParams.vision.api_key ? t('locked') : t('reset')}
                </Button>
              </div>
            }
            tooltip={maskedParams.vision.api_key ? t('defaultFromServerHiddenEnterOverride') : t('leaveEmptyKeepCurrentOrReset')}
          >
            <Input.Password placeholder={maskedParams.vision.api_key ? t('enterNewApiKeyOverrideDefault') : t('enterNewApiKeyOrLeaveEmpty')} />
          </Form.Item>
          <Form.Item
            name="visionBaseUrl"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('baseUrl')} {maskedParams.vision.base_url && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('vision', 'base_url')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.vision.base_url}
                >
                  {maskedParams.vision.base_url ? t('locked') : t('reset')}
                </Button>
              </div>
            }
            tooltip={maskedParams.vision.base_url ? t('defaultFromServerHiddenEnterOverride') : t('leaveEmptyKeepCurrentOrReset')}
          >
            <Input placeholder={t('placeholderEgOpenaiBaseUrl')} />
          </Form.Item>
          <Form.Item
            name="visionMaxTokens"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('maxTokens')} {maskedParams.vision.max_tokens && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('vision', 'max_tokens')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.vision.max_tokens}
                >
                  {maskedParams.vision.max_tokens ? t('locked') : t('reset')}
                </Button>
              </div>
            }
            tooltip={t('maxTokensTooltip')}
          >
            <InputNumber min={0} style={{ width: '100%' }} placeholder={t('placeholderMaxTokens')} />
          </Form.Item>

          <Divider orientation="left" orientationMargin="0">
            {t('embeddingModel')}
          </Divider>
          <Form.Item
            name="embedModel"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('modelName')} {maskedParams.embedding.model && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('embedding', 'model')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.embedding.model}
                >
                  {maskedParams.embedding.model ? t('locked') : t('reset')}
                </Button>
              </div>
            }
          >
            <Input placeholder={t('placeholderEgTextEmbedding3Small')} />
          </Form.Item>
          <Form.Item
            name="embedApiKey"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('apiKey')} {maskedParams.embedding.api_key && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('embedding', 'api_key')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.embedding.api_key}
                >
                  {maskedParams.embedding.api_key ? t('locked') : t('reset')}
                </Button>
              </div>
            }
            tooltip={maskedParams.embedding.api_key ? t('defaultFromServerHiddenEnterOverride') : t('leaveEmptyKeepCurrentOrReset')}
          >
            <Input.Password placeholder={maskedParams.embedding.api_key ? t('enterNewApiKeyOverrideDefault') : t('enterNewApiKeyOrLeaveEmpty')} />
          </Form.Item>
          <Form.Item
            name="embedBaseUrl"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('baseUrl')} {maskedParams.embedding.base_url && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('embedding', 'base_url')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.embedding.base_url}
                >
                  {maskedParams.embedding.base_url ? t('locked') : t('reset')}
                </Button>
              </div>
            }
            tooltip={maskedParams.embedding.base_url ? t('defaultFromServerHiddenEnterOverride') : t('leaveEmptyKeepCurrentOrReset')}
          >
            <Input placeholder={t('placeholderEgOpenaiBaseUrl')} />
          </Form.Item>
          <Form.Item
            name="embedMaxTokenSize"
            label={
              <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                <span>{t('maxTokenSize')} {maskedParams.embedding.max_token_size && <span style={{color: '#faad14', fontSize: '12px'}}>🔒 {t('hidden')}</span>}</span>
                <Button
                  type="link"
                  size="small"
                  onClick={() => handleResetParameter('embedding', 'max_token_size')}
                  icon={<span>🔄</span>}
                  loading={loading}
                  disabled={maskedParams.embedding.max_token_size}
                >
                  {maskedParams.embedding.max_token_size ? t('locked') : t('reset')}
                </Button>
              </div>
            }
            tooltip={t('maxTokenSizeTooltip')}
          >
            <InputNumber min={1} style={{ width: '100%' }} placeholder={t('placeholderMaxTokenSize')} />
          </Form.Item>
        </Form>
      </div>
    </Modal>
  );
};

export default ModelConfig;
