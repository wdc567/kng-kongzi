import React, { useEffect, useRef, useState } from 'react';
import Split from 'split.js';
import {
  DashboardOutlined, EditOutlined, CloseOutlined, SwapOutlined,
  UserOutlined, SettingOutlined, LogoutOutlined, LockOutlined,
  LayoutOutlined, IdcardOutlined, KeyOutlined, HistoryOutlined, TeamOutlined,
} from '@ant-design/icons';
import {
  Alert, App as AntdApp, Avatar, Button, Divider, Dropdown, Form, Input, InputNumber,
  Modal, Select, Space, Switch, Tabs, Typography,
} from 'antd';
import FilePreview from '../file-preview/FilePreview';
import ChatPane from '../chat-pane/ChatPane';
import ChunkEditor from '../chunk-editor/ChunkEditor';
import SystemStatus from '../system-status/SystemStatus';
import FileTree from '../file-tree/FileTree';
import FileItemList from '../file-item-list/FileItemList';
import ReportPreview from '../report-preview/ReportPreview';
import { t } from '@/i18n';
import useGraphStore from '@/stores/graphStore';
import './KnowledgeLayout.less';
import type { FileInfo } from '@/services/apiService';
import { useAuth } from '@/contexts/AuthContext';
import { do_request } from '@/services/common';
import { copyTextToClipboard } from '@/utils/clipboard';
import UserActivityModal from './UserActivityModal';
import UserManagementModal from './UserManagementModal';

type PreviewLayout = 'vertical' | 'horizontal';
type RegistrationInvite = {
  code?: string;
  expires_at: string;
  created_at?: string;
};

const KnowledgeLayout: React.FC<Record<string, never>> = () => {
  const { message } = AntdApp.useApp();
  const graphStore = useGraphStore();
  const { user, logout, updateSettings, changePassword } = useAuth();
  const isAdmin = user?.role === 'admin';
  const containerRef = useRef<HTMLDivElement>(null);
  const centerColumnRef = useRef<HTMLDivElement>(null);
  const [chunkEditorOpen, setChunkEditorOpen] = useState(false);
  const [statusPanelOpen, setStatusPanelOpen] = useState(false);
  const [userActivityOpen, setUserActivityOpen] = useState(false);
  const [userManagementOpen, setUserManagementOpen] = useState(false);
  const [openFiles, setOpenFiles] = useState<FileInfo[]>([]);
  const [activeFilePath, setActiveFilePath] = useState<string | null>(null);
  const [targetPageNumber, setTargetPageNumber] = useState<number | null>(null);
  const [targetPageFilePath, setTargetPageFilePath] = useState<string | null>(null);
  const [targetChunkContent, setTargetChunkContent] = useState<string | null>(null);
  const [targetPageRequestId, setTargetPageRequestId] = useState(0);
  const [virtualDirectoryFiles, setVirtualDirectoryFiles] = useState<FileInfo[]>([]);
  const [selectedSchoolPath, setSelectedSchoolPath] = useState<string | null>(null);
  const [previewLayout, setPreviewLayout] = useState<PreviewLayout>(
    user?.default_preview_layout || 'vertical'
  );
  const [userSettingsOpen, setUserSettingsOpen] = useState(false);
  const [savingUserSettings, setSavingUserSettings] = useState(false);
  const [changingPassword, setChangingPassword] = useState(false);
  const [registrationInvite, setRegistrationInvite] =
    useState<RegistrationInvite | null>(null);
  const [inviteLoading, setInviteLoading] = useState(false);
  const [userForm] = Form.useForm();
  const [preferencesForm] = Form.useForm();
  const [passwordForm] = Form.useForm();

  const selectedFile = openFiles.find(f => f.path === activeFilePath) || null;

  const openOrActivateFile = (file: FileInfo) => {
    setOpenFiles(prev => {
      if (prev.some(f => f.path === file.path)) return prev;
      return [...prev, file];
    });
    setActiveFilePath(file.path);
  };

  const handleTabClose = (path: string) => {
    const idx = openFiles.findIndex(f => f.path === path);
    const next = openFiles.filter(f => f.path !== path);
    setOpenFiles(next);
    if (path === activeFilePath) {
      if (next.length === 0) {
        setActiveFilePath(null);
      } else {
        const activate = next[Math.min(idx, next.length - 1)];
        setActiveFilePath(activate.path);
      }
    }
  };

  const handleTabClick = (path: string) => {
    setActiveFilePath(path);
  };

  useEffect(() => {
    const handler = (e: MessageEvent) => {
      if (e.data?.type === 'selectFile' && e.data.filePath) {
        const p = e.data.filePath as string;
        openOrActivateFile({ path: p, name: p.split('/').pop() || p, is_dir: false, files_count: 0, last_modified_timestamp: 0, size: 0, doc_status: null });
      }
    };
    window.addEventListener('message', handler);
    return () => window.removeEventListener('message', handler);
  }, []);

  useEffect(() => {
    let splitInstance: Split.Instance | null = null;

    const timer = setTimeout(() => {
      if (containerRef.current) {
        try {
          splitInstance = Split(['.left-column', '.center-column', '.right-column'], {
            sizes: [25, 50, 25],
            minSize: [200, 300, 250],
            gutterSize: 10,
            direction: 'horizontal',
            cursor: 'col-resize',
            snapOffset: 0,
            dragInterval: 1,
            elementStyle: (_dimension, size, gutterSize) => ({
              'flex-basis': `calc(${size}% - ${gutterSize}px)`,
            }),
            gutterStyle: (_dimension, gutterSize) => ({
              'flex-basis': `${gutterSize}px`,
            }),
          });
        } catch (error) {
          console.error('[KnowledgeLayout] Split.js initialization error:', error);
        }
      }
    }, 100);

    return () => {
      clearTimeout(timer);
      if (splitInstance) {
        splitInstance.destroy();
      }
    };
  }, []);

  // Split for center column (file preview + report preview)
  useEffect(() => {
    let centerSplitInstance: Split.Instance | null = null;

    const timer = setTimeout(() => {
      if (centerColumnRef.current) {
        try {
          centerSplitInstance = Split(['.center-top-half', '.center-bottom-half'], {
            sizes: previewLayout === 'vertical' ? [55, 45] : [60, 40],
            minSize: previewLayout === 'vertical' ? [200, 150] : [320, 320],
            gutterSize: 8,
            direction: previewLayout === 'vertical' ? 'vertical' : 'horizontal',
            cursor: previewLayout === 'vertical' ? 'row-resize' : 'col-resize',
            snapOffset: 0,
            dragInterval: 1,
            elementStyle: (_dimension, size, gutterSize) => ({
              'flex-basis': `calc(${size}% - ${gutterSize}px)`,
            }),
            gutterStyle: (_dimension, gutterSize) => ({
              'flex-basis': `${gutterSize}px`,
            }),
          });
        } catch (error) {
          console.error('[KnowledgeLayout] Center split initialization error:', error);
        }
      }
    }, 150);

    return () => {
      clearTimeout(timer);
      if (centerSplitInstance) {
        centerSplitInstance.destroy();
      }
    };
  }, [previewLayout]);

  const handleFileSelect = (file: FileInfo) => {
    openOrActivateFile(file);
  };

  const handleDirectorySelect = (files: FileInfo[], schoolPath: string | null) => {
    setVirtualDirectoryFiles(files);
    setSelectedSchoolPath(schoolPath);
  };

  const handleStatusFileClick = (filePath: string) => {
    const fileName = filePath.split('/').pop() || filePath;
    const normalizedPath = filePath.startsWith('/') ? filePath : '/' + filePath;
    openOrActivateFile({ path: normalizedPath, name: fileName, is_dir: false, files_count: 0, last_modified_timestamp: 0, size: 0, doc_status: null });
  };

  const handleNavigateToEntity = (entityName: string) => {
    graphStore.setSelectedNode(entityName, true);
  };

  const handleNavigateToFile = (
    filePath: string,
    _chunkId?: string,
    pageNumber?: number,
    chunkContent?: string,
  ) => {
    const fileName = filePath.split('/').pop() || filePath;
    openOrActivateFile({ path: filePath, name: fileName, is_dir: false, files_count: 0, last_modified_timestamp: 0, size: 0, doc_status: null });
    setTargetPageFilePath(filePath);
    setTargetPageNumber(pageNumber && pageNumber > 0 ? pageNumber : null);
    setTargetChunkContent(chunkContent || null);
    setTargetPageRequestId(requestId => requestId + 1);
  };

  const anyPanelOpen = statusPanelOpen || chunkEditorOpen;

  const toggleStatusPanel = () => {
    const nextOpen = !statusPanelOpen;
    setStatusPanelOpen(nextOpen);
    if (nextOpen) {
      setChunkEditorOpen(false);
      setUserActivityOpen(false);
      setUserManagementOpen(false);
    }
  };

  const toggleChunkEditor = () => {
    const nextOpen = !chunkEditorOpen;
    setChunkEditorOpen(nextOpen);
    if (nextOpen) {
      setStatusPanelOpen(false);
      setUserActivityOpen(false);
      setUserManagementOpen(false);
    }
  };

  const toggleUserActivity = () => {
    const nextOpen = !userActivityOpen;
    setUserActivityOpen(nextOpen);
    if (nextOpen) {
      setStatusPanelOpen(false);
      setChunkEditorOpen(false);
      setUserManagementOpen(false);
    }
  };

  const toggleUserManagement = () => {
    const nextOpen = !userManagementOpen;
    setUserManagementOpen(nextOpen);
    if (nextOpen) {
      setStatusPanelOpen(false);
      setChunkEditorOpen(false);
      setUserActivityOpen(false);
    }
  };

  const loadRegistrationInvite = async () => {
    if (!isAdmin) return;
    try {
      const response = await do_request('/api/admin/registration-invite');
      if (!response.ok) throw new Error('读取邀请码状态失败');
      const data = await response.json();
      setRegistrationInvite(data.invite);
    } catch (error) {
      message.error(error instanceof Error ? error.message : '读取邀请码状态失败');
    }
  };

  const openUserSettings = () => {
    userForm.setFieldsValue({
      display_name: user?.display_name,
      show_other_annotations: user?.show_other_annotations,
    });
    preferencesForm.setFieldsValue({
      default_preview_layout: user?.default_preview_layout || 'vertical',
      interface_density: user?.interface_density || 'comfortable',
      default_top_k: user?.default_top_k || 10,
      default_response_type: user?.default_response_type || 'Multiple Paragraphs',
    });
    passwordForm.resetFields();
    setUserSettingsOpen(true);
    void loadRegistrationInvite();
  };

  const generateRegistrationInvite = async () => {
    setInviteLoading(true);
    try {
      const response = await do_request('/api/admin/registration-invite', {
        method: 'POST',
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.detail || '生成邀请码失败');
      }
      const data = await response.json();
      setRegistrationInvite(data.invite);
      message.success('新邀请码已生成，旧邀请码已失效');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '生成邀请码失败');
    } finally {
      setInviteLoading(false);
    }
  };

  const revokeRegistrationInvite = async () => {
    setInviteLoading(true);
    try {
      const response = await do_request('/api/admin/registration-invite', {
        method: 'DELETE',
      });
      if (!response.ok) throw new Error('停用邀请码失败');
      setRegistrationInvite(null);
      message.success('邀请码已停用');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '停用邀请码失败');
    } finally {
      setInviteLoading(false);
    }
  };

  const saveUserSettings = async () => {
    const [profileValues, preferenceValues] = await Promise.all([
      userForm.validateFields(),
      preferencesForm.validateFields(),
    ]);
    const values = { ...profileValues, ...preferenceValues };
    setSavingUserSettings(true);
    try {
      await updateSettings(values);
      setPreviewLayout(values.default_preview_layout);
      setUserSettingsOpen(false);
      message.success('用户设置已保存');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存失败');
    } finally {
      setSavingUserSettings(false);
    }
  };

  const savePassword = async () => {
    const values = await passwordForm.validateFields();
    setChangingPassword(true);
    try {
      await changePassword(values.current_password, values.new_password);
      passwordForm.resetFields();
      message.success('密码已更新');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '密码修改失败');
    } finally {
      setChangingPassword(false);
    }
  };

  const registrationInvitePanel = isAdmin ? (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Alert
        type="info"
        showIcon
        message="邀请码在 24 小时内可以供多位用户重复使用"
        description="生成新邀请码会立即停用旧邀请码。邀请码明文只在生成后显示，请及时复制并通过内部渠道发送。"
      />
      {registrationInvite ? (
        <>
          {registrationInvite.code ? (
            <Input
              readOnly
              value={registrationInvite.code}
              addonAfter={
                <Button
                  type="link"
                  size="small"
                  onClick={() => {
                    void copyTextToClipboard(registrationInvite.code || '')
                      .then(() => message.success('邀请码已复制'))
                      .catch(() => message.error('复制失败，请手动复制'));
                  }}
                >
                  复制
                </Button>
              }
            />
          ) : (
            <Typography.Text type="secondary">
              当前已有有效邀请码。出于安全考虑，刷新后不再显示明文；
              如已遗失，请重新生成。
            </Typography.Text>
          )}
          <Typography.Text>
            有效期至：
            {new Date(registrationInvite.expires_at).toLocaleString()}
          </Typography.Text>
        </>
      ) : (
        <Typography.Text type="secondary">
          当前没有有效邀请码。
        </Typography.Text>
      )}
      <Space>
        <Button
          type="primary"
          icon={<KeyOutlined />}
          loading={inviteLoading}
          onClick={() => void generateRegistrationInvite()}
        >
          {registrationInvite ? '重新生成邀请码' : '生成邀请码'}
        </Button>
        {registrationInvite && (
          <Button
            danger
            loading={inviteLoading}
            onClick={() => void revokeRegistrationInvite()}
          >
            停用邀请码
          </Button>
        )}
      </Space>
    </Space>
  ) : null;

  return (
    <div
      id="container"
      className={`knowledge-layout-container density-${user?.interface_density || 'comfortable'}`}
    >
      {/* Top Banner Bar */}
      <div className="top-banner">
        <div className="banner-left-actions">
          {isAdmin && (
            <Space size="small">
              <Button
                type={statusPanelOpen ? "primary" : "text"}
                icon={<DashboardOutlined style={{ fontSize: '18px' }} />}
                onClick={toggleStatusPanel}
                size="large"
                className="sidebar-toggle-btn"
                title={t('status')}
              />
              <Button
                type={chunkEditorOpen ? "primary" : "text"}
                icon={<EditOutlined style={{ fontSize: '18px' }} />}
                onClick={toggleChunkEditor}
                size="large"
                className="sidebar-toggle-btn"
                title={t('chunkEditor')}
              />
              <Button
                type={userActivityOpen ? "primary" : "text"}
                icon={<HistoryOutlined style={{ fontSize: '18px' }} />}
                onClick={toggleUserActivity}
                size="large"
                className="sidebar-toggle-btn"
                title="用户行为"
                aria-label="查看用户行为"
              />
              <Button
                type={userManagementOpen ? "primary" : "text"}
                icon={<TeamOutlined style={{ fontSize: '18px' }} />}
                onClick={toggleUserManagement}
                size="large"
                className="sidebar-toggle-btn"
                title="用户管理"
                aria-label="打开用户管理"
              />
            </Space>
          )}
        </div>
        <div className="banner-title">孔子学院评估工作专项智能体</div>
        <div className="banner-right-actions">
          <Space size="small">
            <Button
              type="text"
              icon={<SwapOutlined style={{ fontSize: '18px' }} />}
              onClick={() => setPreviewLayout(layout => layout === 'vertical' ? 'horizontal' : 'vertical')}
              size="large"
              className="sidebar-toggle-btn"
              title={previewLayout === 'vertical' ? '切换为左右预览' : '切换为上下预览'}
              aria-label={previewLayout === 'vertical' ? '切换为左右预览' : '切换为上下预览'}
            />
            <Dropdown
              trigger={['click']}
              menu={{
                items: [
                  {
                    key: 'identity',
                    disabled: true,
                    label: (
                      <span>
                        {user?.username}（{isAdmin ? '管理员' : '普通用户'}）
                      </span>
                    ),
                  },
                  {
                    key: 'settings',
                    icon: <SettingOutlined />,
                    label: '用户设置',
                    onClick: openUserSettings,
                  },
                  { type: 'divider' },
                  {
                    key: 'logout',
                    icon: <LogoutOutlined />,
                    label: '退出登录',
                    danger: true,
                    onClick: () => void logout(),
                  },
                ],
              }}
            >
              <Button type="text" className="user-menu-button">
                <Space size={6}>
                  <Avatar size="small" icon={<UserOutlined />} />
                  <span>{user?.display_name}</span>
                </Space>
              </Button>
            </Dropdown>
          </Space>
        </div>
      </div>

      {isAdmin && userActivityOpen && (
        <UserActivityModal
          open={userActivityOpen}
          onClose={() => setUserActivityOpen(false)}
        />
      )}
      {isAdmin && userManagementOpen && (
        <UserManagementModal
          open={userManagementOpen}
          onClose={() => setUserManagementOpen(false)}
        />
      )}

      {/* Main content area - Three column layout */}
      <div ref={containerRef} className="main-content-area">
        {/* Left Column - File Tree + File Item List */}
        <div className="left-column">
          <div className="file-tree-section">
            <FileTree
              onDirectorySelect={handleDirectorySelect}
            />
          </div>
          <div className="file-item-list-section">
            <FileItemList
              onFileSelect={handleFileSelect}
              selectedFilePath={selectedFile?.path}
              virtualFiles={virtualDirectoryFiles}
            />
          </div>
        </div>

        {/* Center Column - file preview + report preview */}
        <div ref={centerColumnRef} className={`center-column preview-layout-${previewLayout}`}>
          <div className="center-top-half">
            <FilePreview
              selectedFile={selectedFile}
              openFiles={openFiles}
              activeFilePath={activeFilePath}
              onTabClick={handleTabClick}
              onTabClose={handleTabClose}
              targetPageNumber={targetPageNumber}
              targetPageFilePath={targetPageFilePath}
              targetChunkContent={targetChunkContent}
              targetPageRequestId={targetPageRequestId}
            />
          </div>
          <div className="center-bottom-half">
            <ReportPreview schoolPath={selectedSchoolPath} treePosition={previewLayout === 'horizontal' ? 'top' : 'left'} />
          </div>
        </div>

        {/* Right Column - Chat Pane */}
        <div className="right-column">
          <ChatPane
            onNavigateToEntity={handleNavigateToEntity}
            onNavigateToFile={handleNavigateToFile}
            previewFilePath={activeFilePath}
          />
        </div>

        {/* Slide-in overlay panels from left side */}
        {anyPanelOpen && (
          <div className="slide-overlay-backdrop" onClick={() => {
            setStatusPanelOpen(false);
            setChunkEditorOpen(false);
          }} />
        )}

        {isAdmin && statusPanelOpen && (
          <div className="slide-panel slide-panel-left">
            <div className="slide-panel-header">
              <span>{t('systemStatus')}</span>
              <Button type="text" icon={<CloseOutlined />} onClick={() => setStatusPanelOpen(false)} />
            </div>
            <div className="slide-panel-body">
              <SystemStatus onFileClick={handleStatusFileClick} />
            </div>
          </div>
        )}

        {isAdmin && chunkEditorOpen && (
          <div className="slide-panel slide-panel-left">
            <div className="slide-panel-header">
              <span>{t('chunkEditor')}</span>
              <Button type="text" icon={<CloseOutlined />} onClick={() => setChunkEditorOpen(false)} />
            </div>
            <div className="slide-panel-body">
              <ChunkEditor open={true} selectedFile={selectedFile} />
            </div>
          </div>
        )}

      </div>
      <Modal
        title="用户设置"
        open={userSettingsOpen}
        onCancel={() => setUserSettingsOpen(false)}
        onOk={() => void saveUserSettings()}
        confirmLoading={savingUserSettings}
        okText="保存"
        cancelText="取消"
        width={620}
      >
        <Tabs
          items={[
            {
              key: 'profile',
              forceRender: true,
              label: <span><IdcardOutlined />个人资料</span>,
              children: (
                <Form form={userForm} layout="vertical">
                  <div className="user-settings-grid">
                    <Form.Item label="用户名">
                      <Input value={user?.username} disabled />
                    </Form.Item>
                    <Form.Item label="账号角色">
                      <Input value={isAdmin ? '管理员' : '普通用户'} disabled />
                    </Form.Item>
                  </div>
                  <Form.Item
                    label="显示名称"
                    name="display_name"
                    rules={[{ required: true, message: '请输入显示名称' }, { max: 100 }]}
                  >
                    <Input placeholder="用于标注作者和界面展示" />
                  </Form.Item>
                  <Form.Item
                    label="展示其他用户的标注"
                    name="show_other_annotations"
                    valuePropName="checked"
                    extra="关闭后仅显示自己的标注和历史公共标注"
                  >
                    <Switch checkedChildren="展示" unCheckedChildren="隐藏" />
                  </Form.Item>
                  {isAdmin && (
                    <>
                      <Divider orientation="left">
                        <KeyOutlined /> 注册邀请码
                      </Divider>
                      {registrationInvitePanel}
                    </>
                  )}
                </Form>
              ),
            },
            {
              key: 'workspace',
              forceRender: true,
              label: <span><LayoutOutlined />工作区偏好</span>,
              children: (
                <Form form={preferencesForm} layout="vertical">
                  <div className="user-settings-grid">
                    <Form.Item label="默认预览布局" name="default_preview_layout">
                      <Select options={[
                        { value: 'vertical', label: '上下布局' },
                        { value: 'horizontal', label: '左右布局' },
                      ]} />
                    </Form.Item>
                    <Form.Item label="界面密度" name="interface_density">
                      <Select options={[
                        { value: 'comfortable', label: '舒适' },
                        { value: 'compact', label: '紧凑' },
                      ]} />
                    </Form.Item>
                    <Form.Item
                      label="默认检索条数"
                      name="default_top_k"
                      rules={[{ required: true, message: '请输入 1-100 的整数' }]}
                    >
                      <InputNumber min={1} max={100} precision={0} style={{ width: '100%' }} />
                    </Form.Item>
                    <Form.Item label="默认回答格式" name="default_response_type">
                      <Select options={[
                        { value: 'Multiple Paragraphs', label: '多段落' },
                        { value: 'Single Paragraph', label: '单段落' },
                        { value: 'Bullet Points', label: '要点列表' },
                      ]} />
                    </Form.Item>
                  </div>
                  <Typography.Text type="secondary">
                    工作区偏好随账号保存，在其他设备登录后也会自动应用。
                  </Typography.Text>
                </Form>
              ),
            },
            {
              key: 'security',
              forceRender: true,
              label: <span><LockOutlined />安全</span>,
              children: (
                <Form form={passwordForm} layout="vertical">
                  <Form.Item
                    label="当前密码"
                    name="current_password"
                    rules={[{ required: true, message: '请输入当前密码' }]}
                  >
                    <Input.Password autoComplete="current-password" />
                  </Form.Item>
                  <Form.Item
                    label="新密码"
                    name="new_password"
                    rules={[
                      { required: true, message: '请输入新密码' },
                      { min: 8, max: 128, message: '密码长度须为 8-128 位' },
                    ]}
                  >
                    <Input.Password autoComplete="new-password" />
                  </Form.Item>
                  <Form.Item
                    label="确认新密码"
                    name="confirm_password"
                    dependencies={['new_password']}
                    rules={[
                      { required: true, message: '请再次输入新密码' },
                      ({ getFieldValue }) => ({
                        validator(_, value) {
                          return !value || getFieldValue('new_password') === value
                            ? Promise.resolve()
                            : Promise.reject(new Error('两次输入的密码不一致'));
                        },
                      }),
                    ]}
                  >
                    <Input.Password autoComplete="new-password" />
                  </Form.Item>
                  <Button
                    type="primary"
                    icon={<LockOutlined />}
                    loading={changingPassword}
                    onClick={() => void savePassword()}
                  >
                    修改密码
                  </Button>
                </Form>
              ),
            },
          ]}
        />
      </Modal>
    </div>
  );
};

export default KnowledgeLayout;
