import React, { useState } from 'react'
import { Modal, Input, InputNumber, Form, message, Spin } from 'antd'
import apiService from '@/services/apiService'
import { t } from '@/i18n'

interface RelationEditDialogProps {
  visible: boolean
  onClose: () => void
  onSuccess: () => void
  // For editing existing relation
  source?: string
  target?: string
  description?: string
  keywords?: string
  weight?: number
}

const { TextArea } = Input

const RelationEditDialog: React.FC<RelationEditDialogProps> = ({
  visible,
  onClose,
  onSuccess,
  source = '',
  target = '',
  description = '',
  keywords = '',
  weight = 1.0
}) => {
  const [form] = Form.useForm()
  const [loading, setLoading] = useState(false)
  const isEditMode = !!(source && target)

  const handleSubmit = async () => {
    try {
      const values = await form.validateFields()
      setLoading(true)

      if (isEditMode) {
        // Update existing relation
        await apiService.updateRelation(source, target, {
          description: values.description,
          keywords: values.keywords,
          weight: values.weight
        })
        message.success(t('relationUpdatedSuccess'))
      } else {
        // Create new relation
        await apiService.createRelation(
          values.source,
          values.target,
          values.description,
          values.keywords,
          values.weight
        )
        message.success(t('relationCreatedSuccess'))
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
      title={isEditMode ? t('editRelation') : t('createRelation')}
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
            source,
            target,
            description,
            keywords,
            weight
          }}
        >
          <Form.Item
            label={t('sourceEntity')}
            name="source"
            rules={[{ required: true, message: t('pleaseEnterSourceEntityName') }]}
          >
            <Input
              placeholder={t('placeholderEgGoogle')}
              disabled={isEditMode}
            />
          </Form.Item>

          <Form.Item
            label={t('targetEntity')}
            name="target"
            rules={[{ required: true, message: t('pleaseEnterTargetEntityName') }]}
          >
            <Input
              placeholder={t('placeholderEgGmail')}
              disabled={isEditMode}
            />
          </Form.Item>

          <Form.Item
            label={t('description')}
            name="description"
          >
            <TextArea
              rows={3}
              placeholder={t('enterRelationDescriptionOptional')}
            />
          </Form.Item>

          <Form.Item
            label="关键词"
            name="keywords"
          >
            <Input placeholder="例如：develops operates service" />
          </Form.Item>

          <Form.Item
            label="权重"
            name="weight"
            rules={[{ required: true, message: '请输入权重' }]}
          >
            <InputNumber
              min={0}
              max={10}
              step={0.1}
              style={{ width: '100%' }}
            />
          </Form.Item>
        </Form>
      </Spin>
    </Modal>
  )
}

export default RelationEditDialog
