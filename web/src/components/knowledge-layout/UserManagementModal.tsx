import React, { useCallback, useEffect, useState } from 'react';
import {
  Alert, App as AntdApp, Button, Input, Modal, Popconfirm, Space, Table, Tag,
  Typography,
} from 'antd';
import type { TableColumnsType } from 'antd';
import { CopyOutlined, KeyOutlined, ReloadOutlined } from '@ant-design/icons';
import { do_request } from '@/services/common';
import { copyTextToClipboard } from '@/utils/clipboard';

type ManagedUser = {
  id: string;
  username: string;
  display_name: string;
  role: 'admin' | 'user';
  created_at: string | null;
};

type GeneratedReset = {
  code: string;
  expires_at: string;
  user: ManagedUser;
};

type UserManagementModalProps = {
  open: boolean;
  onClose: () => void;
};

const formatTime = (value: string | null) => value ? value.replace('T', ' ').slice(0, 19) : '-';

const UserManagementModal: React.FC<UserManagementModalProps> = ({ open, onClose }) => {
  const { message } = AntdApp.useApp();
  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [loading, setLoading] = useState(false);
  const [generatingUserId, setGeneratingUserId] = useState<string | null>(null);
  const [generatedReset, setGeneratedReset] = useState<GeneratedReset | null>(null);

  const loadUsers = useCallback(async () => {
    if (!open) return;
    setLoading(true);
    try {
      const response = await do_request('/api/admin/users');
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.detail || '读取用户列表失败');
      }
      const data = await response.json();
      setUsers(Array.isArray(data.users) ? data.users : []);
    } catch (error) {
      message.error(error instanceof Error ? error.message : '读取用户列表失败');
    } finally {
      setLoading(false);
    }
  }, [message, open]);

  useEffect(() => {
    void loadUsers();
  }, [loadUsers]);

  const generateResetCode = async (user: ManagedUser) => {
    setGeneratingUserId(user.id);
    try {
      const response = await do_request(
        `/api/admin/users/${encodeURIComponent(user.id)}/password-reset-code`,
        { method: 'POST' },
      );
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.detail || '生成重置码失败');
      }
      const data = await response.json();
      setGeneratedReset(data.reset);
      message.success('一次性重置码已生成');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '生成重置码失败');
    } finally {
      setGeneratingUserId(null);
    }
  };

  const closeModal = () => {
    setGeneratedReset(null);
    onClose();
  };

  const columns: TableColumnsType<ManagedUser> = [
    { title: '用户名', dataIndex: 'username', width: 150 },
    { title: '显示名称', dataIndex: 'display_name', width: 180 },
    {
      title: '角色',
      dataIndex: 'role',
      width: 100,
      render: (role: ManagedUser['role']) => (
        <Tag color={role === 'admin' ? 'gold' : 'blue'}>
          {role === 'admin' ? '管理员' : '普通用户'}
        </Tag>
      ),
    },
    {
      title: '注册时间',
      dataIndex: 'created_at',
      width: 170,
      render: (value: string | null) => formatTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 150,
      render: (_value, user) => (
        <Popconfirm
          title={`为 ${user.username} 生成密码重置码？`}
          description="生成后，该用户之前未使用的重置码会立即失效。"
          okText="生成"
          cancelText="取消"
          onConfirm={() => void generateResetCode(user)}
          zIndex={2100}
        >
          <Button
            icon={<KeyOutlined />}
            loading={generatingUserId === user.id}
          >
            生成重置码
          </Button>
        </Popconfirm>
      ),
    },
  ];

  return (
    <Modal
      title="用户管理"
      open={open}
      onCancel={closeModal}
      footer={null}
      width={900}
      destroyOnHidden
      mask={false}
    >
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        {generatedReset && (
          <Alert
            type="warning"
            showIcon
            message={`请将一次性重置码提供给 ${generatedReset.user.username}`}
            description={(
              <Space direction="vertical" style={{ width: '100%' }}>
                <Input
                  value={generatedReset.code}
                  readOnly
                  addonAfter={(
                    <Button
                      type="text"
                      size="small"
                      icon={<CopyOutlined />}
                      onClick={() => void copyTextToClipboard(generatedReset.code)
                        .then(() => message.success('重置码已复制'))
                        .catch(() => message.error('复制失败，请手动复制'))}
                    >
                      复制
                    </Button>
                  )}
                />
                <Typography.Text type="secondary">
                  有效期至 {formatTime(generatedReset.expires_at)}，使用一次后立即失效。关闭后请重新生成，系统不会再次展示该明文重置码。
                </Typography.Text>
              </Space>
            )}
          />
        )}
        <Button icon={<ReloadOutlined />} onClick={() => void loadUsers()} loading={loading}>
          刷新用户
        </Button>
        <Table<ManagedUser>
          rowKey="id"
          columns={columns}
          dataSource={users}
          loading={loading}
          pagination={{ pageSize: 10, showSizeChanger: false }}
          size="small"
          scroll={{ x: 760 }}
          locale={{ emptyText: '暂无用户' }}
        />
      </Space>
    </Modal>
  );
};

export default UserManagementModal;
