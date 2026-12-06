import React, { useState } from 'react'
import { Modal, Input, Select, Form, message, Spin } from 'antd'
import apiService from '@/services/apiService'
import { t } from '@/i18n'

interface EntityEditDialogProps {
  visible: boolean
  onClose: () => void
  onSuccess: () => void
  // For editing existing entity
  entityName?: string
  entityType?: string
  description?: string
}

const { TextArea } = Input

const EntityEditDialog: React.FC<EntityEditDialogProps> = ({
  visible,
  onClose,
  onSuccess,
  entityName = '',
  entityType = 'concept',
  description = ''
}) => {
  const [form] = Form.useForm()
  const [loading, setLoading] = useState(false)
  const isEditMode = !!entityName

  const handleSubmit = async () => {
    try {
      const values = await form.validateFields()
      setLoading(true)

      if (isEditMode) {
        // Update existing entity
        await apiService.updateEntity(entityName, {
          entity_name: values.entity_name !== entityName ? values.entity_name : undefined,
          entity_type: values.entity_type,
          description: values.description
        })
        message.success(t('entityUpdatedSuccess'))
      } else {
        // Create new entity
        await apiService.createEntity(
          values.entity_name,
          values.entity_type,
          values.description
        )
        message.success(t('entityCreatedSuccess'))
      }

      onSuccess()
      handleClose()
    } catch (error: any) {
      message.error(t('operationFailed', { message: error.message || t('unknownError') }))
    } finally {
      setLoading(false)
    }
  }

  const handleClose = () => {
    form.resetFields()
    onClose()
  }

  return (
    <Modal
      title={isEditMode ? t('editEntity') : t('createEntity')}
      open={visible}
      onOk={handleSubmit}
      onCancel={handleClose}
      confirmLoading={loading}
      width={500}
      destroyOnHidden
    >
      <Spin spinning={loading}>
        <Form
          form={form}
          layout="vertical"
          initialValues={{
            entity_name: entityName,
            entity_type: entityType,
            description: description
          }}
        >
          <Form.Item
            label={t('entityName')}
            name="entity_name"
            rules={[{ required: true, message: t('pleaseEnterEntityName') }]}
          >
            <Input placeholder={t('placeholderEgGoogle')} />
          </Form.Item>

          <Form.Item
            label={t('entityType')}
            name="entity_type"
            rules={[{ required: true, message: t('pleaseSelectEntityType') }]}
          >
            <Select placeholder={t('selectType')}>
              <Select.Option value="concept">{t('concept')}</Select.Option>
              <Select.Option value="person">{t('person')}</Select.Option>
              <Select.Option value="organization">{t('organization')}</Select.Option>
              <Select.Option value="location">{t('location')}</Select.Option>
              <Select.Option value="event">{t('event')}</Select.Option>
              <Select.Option value="artifact">{t('artifact')}</Select.Option>
              <Select.Option value="method">{t('method')}</Select.Option>
              <Select.Option value="other">{t('other')}</Select.Option>
            </Select>
          </Form.Item>

          <Form.Item
            label={t('description')}
            name="description"
          >
            <TextArea
              rows={4}
              placeholder={t('enterEntityDescriptionOptional')}
            />
          </Form.Item>
        </Form>
      </Spin>
    </Modal>
  )
}

export default EntityEditDialog
