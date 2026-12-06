import React, { useState } from 'react';
import { App as AntdApp, Button, Card, Form, Input, Modal, Segmented, Typography } from 'antd';
import { KeyOutlined, LockOutlined, UserOutlined } from '@ant-design/icons';
import { useAuth } from '@/contexts/AuthContext';
import { do_request } from '@/services/common';
import './LoginPage.less';

interface FormValues {
  username: string;
  password: string;
  confirmPassword?: string;
  displayName?: string;
  inviteCode?: string;
}

interface ResetFormValues {
  username: string;
  resetCode: string;
  newPassword: string;
  confirmPassword: string;
}

const LoginPage: React.FC = () => {
  const { message } = AntdApp.useApp();
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [submitting, setSubmitting] = useState(false);
  const [requiresInvite, setRequiresInvite] = useState(true);
  const [resetOpen, setResetOpen] = useState(false);
  const [resetSubmitting, setResetSubmitting] = useState(false);
  const [resetForm] = Form.useForm<ResetFormValues>();
  const { login, register } = useAuth();

  const submit = async (values: FormValues) => {
    if (mode === 'register' && values.password !== values.confirmPassword) {
      message.error('两次输入的密码不一致');
      return;
    }
    setSubmitting(true);
    try {
      if (mode === 'login') {
        await login(values.username, values.password);
      } else {
        await register(
          values.username,
          values.password,
          values.displayName || values.username,
          values.inviteCode || '',
        );
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : '操作失败');
    } finally {
      setSubmitting(false);
    }
  };

  const switchMode = (value: string | number) => {
    const nextMode = value as 'login' | 'register';
    setMode(nextMode);
    if (nextMode === 'register') {
      void do_request('/api/auth/registration-status')
        .then(async response => {
          if (response.ok) {
            const data = await response.json();
            setRequiresInvite(Boolean(data.requires_invite));
          }
        })
        .catch(() => setRequiresInvite(true));
    }
  };

  const submitPasswordReset = async (values: ResetFormValues) => {
    if (values.newPassword !== values.confirmPassword) {
      message.error('两次输入的新密码不一致');
      return;
    }
    setResetSubmitting(true);
    try {
      const response = await do_request('/api/auth/reset-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          username: values.username,
          reset_code: values.resetCode,
          new_password: values.newPassword,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || '密码重置失败');
      message.success(data.message || '密码重置成功，请使用新密码登录');
      setResetOpen(false);
      resetForm.resetFields();
    } catch (error) {
      message.error(error instanceof Error ? error.message : '密码重置失败');
    } finally {
      setResetSubmitting(false);
    }
  };

  return (
    <div className="login-page">
      <div className="login-brand">
        <div className="login-logo">航</div>
        <Typography.Title level={2}>孔子学院评估工作专项智能体</Typography.Title>
        <Typography.Text>登录后管理您的 AI 会话与文档标注</Typography.Text>
      </div>
      <Card className="login-card">
        <Segmented
          block
          value={mode}
          options={[
            { label: '登录', value: 'login' },
            { label: '注册', value: 'register' },
          ]}
          onChange={switchMode}
        />
        <Form<FormValues>
          key={mode}
          layout="vertical"
          onFinish={submit}
          requiredMark={false}
          autoComplete="on"
        >
          <Form.Item
            label="用户名"
            name="username"
            rules={[{ required: true, message: '请输入用户名' }, { min: 3, max: 64 }]}
          >
            <Input prefix={<UserOutlined />} autoComplete="username" />
          </Form.Item>
          {mode === 'register' && (
            <Form.Item label="显示名称" name="displayName">
              <Input placeholder="未填写时使用用户名" maxLength={100} />
            </Form.Item>
          )}
          {mode === 'register' && (
            <Form.Item
              label="邀请码"
              name="inviteCode"
              extra={requiresInvite
                ? '请向管理员获取，有效期为 24 小时'
                : '当前为首次注册，无需邀请码；该账号将成为管理员'}
              rules={requiresInvite
                ? [{ required: true, message: '请输入管理员提供的邀请码' }]
                : []}
            >
              <Input
                prefix={<KeyOutlined />}
                placeholder={requiresInvite ? '请输入邀请码' : '首次注册可留空'}
                autoComplete="off"
              />
            </Form.Item>
          )}
          <Form.Item
            label="密码"
            name="password"
            rules={[{ required: true, message: '请输入密码' }, { min: 8, message: '密码至少 8 位' }]}
          >
            <Input.Password
              key={`password-${mode}`}
              prefix={<LockOutlined />}
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
            />
          </Form.Item>
          {mode === 'register' && (
            <Form.Item label="确认密码" name="confirmPassword" rules={[{ required: true, message: '请再次输入密码' }]}>
              <Input.Password prefix={<LockOutlined />} autoComplete="new-password" />
            </Form.Item>
          )}
          <Button type="primary" htmlType="submit" block size="large" loading={submitting}>
            {mode === 'login' ? '登录' : '注册并登录'}
          </Button>
          {mode === 'login' && (
            <Button
              type="link"
              block
              onClick={() => setResetOpen(true)}
              style={{ marginTop: 8 }}
            >
              忘记密码？
            </Button>
          )}
        </Form>
      </Card>
      <Modal
        title="使用一次性重置码修改密码"
        open={resetOpen}
        onCancel={() => setResetOpen(false)}
        onOk={() => resetForm.submit()}
        okText="重置密码"
        cancelText="取消"
        confirmLoading={resetSubmitting}
        destroyOnHidden
      >
        <Typography.Paragraph type="secondary">
          请先联系管理员获取绑定您账号的一次性重置码。重置码有效期为 30 分钟，只能使用一次。
        </Typography.Paragraph>
        <Form<ResetFormValues>
          form={resetForm}
          layout="vertical"
          requiredMark={false}
          onFinish={submitPasswordReset}
        >
          <Form.Item
            label="用户名"
            name="username"
            rules={[{ required: true, message: '请输入用户名' }]}
          >
            <Input prefix={<UserOutlined />} autoComplete="username" />
          </Form.Item>
          <Form.Item
            label="一次性重置码"
            name="resetCode"
            rules={[{ required: true, message: '请输入管理员提供的重置码' }]}
          >
            <Input prefix={<KeyOutlined />} autoComplete="off" />
          </Form.Item>
          <Form.Item
            label="新密码"
            name="newPassword"
            rules={[{ required: true, message: '请输入新密码' }, { min: 8, message: '密码至少 8 位' }]}
          >
            <Input.Password prefix={<LockOutlined />} autoComplete="new-password" />
          </Form.Item>
          <Form.Item
            label="确认新密码"
            name="confirmPassword"
            dependencies={['newPassword']}
            rules={[
              { required: true, message: '请再次输入新密码' },
              ({ getFieldValue }) => ({
                validator(_, value) {
                  if (!value || getFieldValue('newPassword') === value) return Promise.resolve();
                  return Promise.reject(new Error('两次输入的新密码不一致'));
                },
              }),
            ]}
          >
            <Input.Password prefix={<LockOutlined />} autoComplete="new-password" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
};

export default LoginPage;
