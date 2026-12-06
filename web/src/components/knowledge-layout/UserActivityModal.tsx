import React, { useCallback, useEffect, useState } from 'react';
import {
  App as AntdApp, Button, Modal, Select, Space, Table, Tag, Typography,
} from 'antd';
import type { TableColumnsType } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import { do_request } from '@/services/common';

type ActivityContent = {
  text?: string;
  question?: string;
  annotation_count?: number;
  annotation_id?: string;
  added_count?: number;
  removed_count?: number;
  updated_count?: number;
  current_count?: number;
  target_username?: string;
  source?: string;
  file_paths?: string[];
  analysis_type?: string;
};

type ActivityLog = {
  id: number;
  user_id: string | null;
  username: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  content: ActivityContent | null;
  created_at: string;
};

type UserActivityModalProps = {
  open: boolean;
  onClose: () => void;
};

const actionLabels: Record<string, { label: string; color: string }> = {
  login: { label: '登录', color: 'green' },
  logout: { label: '退出', color: 'default' },
  question: { label: '提问', color: 'blue' },
  answer: { label: '回答', color: 'cyan' },
  bot_question: { label: 'Bot 提问', color: 'geekblue' },
  annotation_save: { label: '标注变化', color: 'purple' },
  annotation_delete: { label: '删除标注', color: 'red' },
  password_reset_code_created: { label: '生成重置码', color: 'gold' },
  password_reset: { label: '重置密码', color: 'orange' },
  admin_emergency_password_reset: { label: '管理员应急重置', color: 'red' },
};

const formatCreatedAt = (value: string) => value.replace('T', ' ').slice(0, 19);

const renderContent = (content: ActivityContent | null) => {
  if (!content) return '-';
  const mainText = content.text || content.question;
  if (mainText) {
    return (
      <Typography.Paragraph
        style={{ margin: 0, minWidth: 240 }}
        ellipsis={{ rows: 2, expandable: true, symbol: '展开' }}
        copyable
      >
        {mainText}
      </Typography.Paragraph>
    );
  }
  if (
    typeof content.added_count === 'number'
    || typeof content.removed_count === 'number'
    || typeof content.updated_count === 'number'
  ) {
    const parts: string[] = [];
    if ((content.added_count || 0) > 0) parts.push(`新增 ${content.added_count} 条`);
    if ((content.removed_count || 0) > 0) parts.push(`减少 ${content.removed_count} 条`);
    if ((content.updated_count || 0) > 0) parts.push(`修改 ${content.updated_count} 条`);
    if (typeof content.current_count === 'number') {
      parts.push(`当前 ${content.current_count} 条`);
    }
    return parts.join('，');
  }
  if (typeof content.annotation_count === 'number') {
    return `标注数量：${content.annotation_count}`;
  }
  if (content.annotation_id) return `标注 ID：${content.annotation_id}`;
  if (content.source === 'register') return '注册后自动登录';
  if (content.source === 'password') return '密码登录';
  if (content.target_username) return `目标用户：${content.target_username}`;
  return JSON.stringify(content);
};

const UserActivityModal: React.FC<UserActivityModalProps> = ({ open, onClose }) => {
  const { message } = AntdApp.useApp();
  const [logs, setLogs] = useState<ActivityLog[]>([]);
  const [loading, setLoading] = useState(false);
  const [recordLimit, setRecordLimit] = useState(100);
  const [currentPage, setCurrentPage] = useState(1);

  const loadLogs = useCallback(async () => {
    if (!open) return;
    setLoading(true);
    try {
      const response = await do_request(`/api/admin/activity-logs?limit=${recordLimit}`);
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.detail || '读取用户行为失败');
      }
      const data = await response.json();
      setLogs(Array.isArray(data.logs) ? data.logs : []);
    } catch (error) {
      message.error(error instanceof Error ? error.message : '读取用户行为失败');
    } finally {
      setLoading(false);
    }
  }, [message, open, recordLimit]);

  useEffect(() => {
    void loadLogs();
  }, [loadLogs]);

  const columns: TableColumnsType<ActivityLog> = [
    {
      title: '时间',
      dataIndex: 'created_at',
      width: 165,
      render: (value: string) => formatCreatedAt(value),
    },
    {
      title: '用户',
      dataIndex: 'username',
      width: 130,
      render: (value: string | null) => value || '已删除用户',
    },
    {
      title: '行为',
      dataIndex: 'action',
      width: 105,
      render: (value: string) => {
        const action = actionLabels[value] || { label: value, color: 'default' };
        return <Tag color={action.color}>{action.label}</Tag>;
      },
    },
    {
      title: '对象',
      dataIndex: 'target_id',
      width: 220,
      ellipsis: true,
      render: (value: string | null) => value || '-',
    },
    {
      title: '内容',
      dataIndex: 'content',
      render: (value: ActivityContent | null) => renderContent(value),
    },
  ];

  return (
    <Modal
      title="最近用户行为"
      open={open}
      onCancel={onClose}
      footer={null}
      width={1080}
      destroyOnHidden
      mask={false}
    >
      <Space style={{ marginBottom: 16 }}>
        <span>显示最近</span>
        <Select
          value={recordLimit}
          onChange={(value) => {
            setCurrentPage(1);
            setRecordLimit(value);
          }}
          options={[50, 100, 500].map(value => ({ value, label: `${value} 条` }))}
          style={{ width: 100 }}
        />
        <span>记录，每页固定 10 条</span>
        <Button icon={<ReloadOutlined />} onClick={() => void loadLogs()} loading={loading}>
          刷新
        </Button>
      </Space>
      <Table<ActivityLog>
        rowKey="id"
        columns={columns}
        dataSource={logs}
        loading={loading}
        pagination={{
          current: currentPage,
          pageSize: 10,
          total: logs.length,
          showSizeChanger: false,
          simple: true,
          position: ['bottomCenter'],
          onChange: setCurrentPage,
        }}
        size="small"
        scroll={{ x: 900 }}
        locale={{ emptyText: '暂无用户行为记录' }}
      />
    </Modal>
  );
};

export default UserActivityModal;
