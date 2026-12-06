import React, { useState, useEffect, useCallback } from 'react';
import { Button, Checkbox, message, Modal, Switch } from 'antd';
import { PlusOutlined } from '@ant-design/icons';
import apiService, { type FileInfo } from '@/services/apiService';
import { t } from '@/i18n';
import './ChunkEditor.less';

interface Chunk {
  id: string;
  content: string;
  enabled: boolean;
  file_path?: string;
}

interface ChunkEditorProps {
  open: boolean;
  onClose?: () => void;
  selectedFile?: FileInfo | null;
}

const ChunkEditor: React.FC<ChunkEditorProps> = ({ open, selectedFile }) => {
  const [chunks, setChunks] = useState<Chunk[]>([]);
  const [loading, setLoading] = useState(false);
  const [addingChunk, setAddingChunk] = useState(false);

  // Edit modal state
  const [editModalOpen, setEditModalOpen] = useState(false);
  const [editingChunk, setEditingChunk] = useState<Chunk | null>(null);
  const [editContent, setEditContent] = useState('');
  const [savingChunk, setSavingChunk] = useState(false);
  const [isEditMode, setIsEditMode] = useState(false);
  const filePath = selectedFile?.path;

  const loadChunks = useCallback(async () => {
    if (!filePath) return;

    try {
      setLoading(true);
      if (filePath && filePath.trim() !== '') {
        const response = await apiService.getChunks(filePath);
        setChunks(response.chunks);
      } else {
        setChunks([]);
      }
    } catch (error) {
      console.error('Failed to load chunks', error);
      message.error(t('failedLoadChunks'));
    } finally {
      setLoading(false);
    }
  }, [filePath]);

  useEffect(() => {
    if (open && filePath) {
      loadChunks();
    }
  }, [open, filePath, loadChunks]);

  const formatChunkId = (id: string) => {
    // If ID starts with 'chunk-' and is long, show 'chunk-' + first 6 chars + '...' + last 6 chars
    if (id.startsWith('chunk-') && id.length > 18) {
      return `chunk-${id.slice(6, 12)}...${id.slice(-6)}`;
    }
    // For other IDs, show full ID if short, otherwise truncate
    if (id.length > 20) {
      return `${id.slice(0, 6)}...${id.slice(-6)}`;
    }
    return id;
  };

  const handleAddChunk = async () => {
    if (!filePath) {
      message.warning(t('noFileSelected'));
      return;
    }

    const content = prompt(t('enterNewChunkContent'));
    if (!content || !content.trim()) return;

    try {
      setAddingChunk(true);
      await apiService.addChunk(content, filePath);
      message.success(t('chunkAddedSuccess'));
      loadChunks(); // Reload chunks
    } catch (error) {
      console.error('Failed to add chunk', error);
      message.error(t('failedAddChunk'));
    } finally {
      setAddingChunk(false);
    }
  };

  const handleDeleteChunk = async (chunkId: string) => {
    if (!confirm(t('confirmDeleteChunk'))) return;

    try {
      await apiService.deleteChunk(chunkId);
      message.success(t('chunkDeletedSuccess'));
      loadChunks(); // Reload chunks
    } catch (error) {
      console.error('Failed to delete chunk', error);
      message.error(t('failedDeleteChunk'));
    }
  };

  const handleToggleChunk = async (chunkId: string, enabled: boolean) => {
    setChunks(chunks.map(chunk =>
      chunk.id === chunkId ? { ...chunk, enabled } : chunk
    ));

    // Auto-save the change
    try {
      const updates = [{ id: chunkId, enabled, content: chunks.find(c => c.id === chunkId)?.content || '' }];
      await apiService.updateChunks(updates);
    } catch (error) {
      console.error('Failed to update chunk', error);
      message.error(t('failedUpdateChunk'));
    }
  };

  // View/Edit modal handlers - click chunk item to view
  const handleOpenViewModal = (chunk: Chunk) => {
    setEditingChunk(chunk);
    setEditContent(chunk.content);
    setIsEditMode(false);
    setEditModalOpen(true);
  };

  const handleEnableEditMode = () => {
    setIsEditMode(true);
  };

  const handleSaveEdit = async () => {
    if (!editingChunk) return;

    try {
      setSavingChunk(true);
      const updates = [{
        id: editingChunk.id,
        enabled: editingChunk.enabled,
        content: editContent
      }];
      await apiService.updateChunks(updates);
      message.success(t('chunkUpdatedSuccess'));
      setEditModalOpen(false);
      setEditingChunk(null);
      setIsEditMode(false);
      loadChunks();
    } catch (error) {
      console.error('Failed to update chunk', error);
      message.error(t('failedUpdateChunk'));
    } finally {
      setSavingChunk(false);
    }
  };

  const handleCancelEdit = () => {
    setEditModalOpen(false);
    setEditingChunk(null);
    setIsEditMode(false);
    setEditContent('');
  };

  const handleCancelEditMode = () => {
    // Cancel editing but keep modal open in view mode
    setIsEditMode(false);
    setEditContent(editingChunk?.content || '');
  };

  // Modal handlers for Enable/Disable and Delete
  const handleToggleEnabledInModal = async (enabled: boolean) => {
    if (!editingChunk) return;

    setEditingChunk({ ...editingChunk, enabled });
    setChunks(chunks.map(chunk =>
      chunk.id === editingChunk.id ? { ...chunk, enabled } : chunk
    ));

    // Auto-save the change
    try {
      const updates = [{ id: editingChunk.id, enabled, content: editContent }];
      await apiService.updateChunks(updates);
      message.success(t('chunkStatusUpdated'));
    } catch (error) {
      console.error('Failed to update chunk status', error);
      message.error(t('failedUpdateChunkStatus'));
    }
  };

  const handleDeleteInModal = async () => {
    if (!editingChunk) return;

    if (!confirm(t('confirmDeleteChunk'))) return;

    try {
      await apiService.deleteChunk(editingChunk.id);
      message.success(t('chunkDeletedSuccess'));
      setEditModalOpen(false);
      setEditingChunk(null);
      loadChunks();
    } catch (error) {
      console.error('Failed to delete chunk', error);
      message.error(t('failedDeleteChunk'));
    }
  };

  // Auto-save content changes with debounce
  useEffect(() => {
    const timer = setTimeout(async () => {
      if (chunks.length > 0) {
        try {
          const updates = chunks.map(chunk => ({
            id: chunk.id,
            enabled: chunk.enabled,
            content: chunk.content
          }));
          await apiService.updateChunks(updates);
        } catch (error) {
          console.error('Failed to auto-save chunks', error);
        }
      }
    }, 1000); // Debounce for 1 second

    return () => clearTimeout(timer);
  }, [chunks]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="chunk-editor-container">
      <div className="chunk-editor-header">
        <span className="chunk-editor-title">{t('editChunks')}</span>
        <Button
          type="primary"
          icon={<PlusOutlined />}
          onClick={handleAddChunk}
          loading={addingChunk}
          size="small"
          disabled={!filePath}
        >
          {t('addChunk')}
        </Button>
      </div>
      <div id="chunk-list" className="chunk-list-inline">
        {loading ? (
          <div>{t('loadingChunks')}</div>
        ) : chunks.length === 0 ? (
          <div>{t('noChunksFoundForFile')}</div>
        ) : (
          chunks.map((chunk) => (
            <div
              key={chunk.id}
              className={`chunk-item ${chunk.enabled ? '' : 'disabled'}`}
              data-id={chunk.id}
              onClick={() => handleOpenViewModal(chunk)}
              style={{ cursor: 'pointer' }}
            >
              <div className="chunk-header">
                <div className="chunk-id" title={chunk.id}>
                  <strong>{t('id')}:</strong> {formatChunkId(chunk.id)}
                </div>
                <div className="chunk-actions" onClick={(e) => e.stopPropagation()}>
                  <Checkbox
                    checked={chunk.enabled}
                    onChange={(e) => handleToggleChunk(chunk.id, e.target.checked)}
                  >
                    {t('enable')}
                  </Checkbox>
                  <Button
                    onClick={() => handleDeleteChunk(chunk.id)}
                    danger
                    size="small"
                    style={{ marginLeft: 8 }}
                  >
                    {t('delete')}
                  </Button>
                </div>
              </div>
              <div className="chunk-content-preview">
                {chunk.content}
              </div>
            </div>
          ))
        )}
      </div>

      {/* View/Edit Chunk Modal */}
      <Modal
        title={
          <span>
            {editingChunk ? `${t('chunk')}: ${formatChunkId(editingChunk.id)}` : t('chunk')}
          </span>
        }
        open={editModalOpen}
        onCancel={handleCancelEdit}
        zIndex={1050}
        footer={
          isEditMode ? (
            <>
              <Button key="cancel" onClick={handleCancelEditMode}>
                {t('cancel')}
              </Button>
              <Button
                key="save"
                type="primary"
                onClick={handleSaveEdit}
                loading={savingChunk}
              >
                {t('save')}
              </Button>
            </>
          ) : (
            <>
              <Button key="edit" type="primary" onClick={handleEnableEditMode}>
                {t('edit')}
              </Button>
              <Button key="close" onClick={handleCancelEdit}>
                {t('close')}
              </Button>
            </>
          )
        }
        width={700}
      >
        <div className="chunk-modal-content">
          <div style={{ marginBottom: 12, paddingBottom: 8, borderBottom: '1px solid #e8e8e8', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div>
              <strong>{t('chunkId')}:</strong> <span style={{ fontFamily: 'monospace', fontSize: 12, marginLeft: 8 }}>{editingChunk?.id}</span>
            </div>
            <Button
              danger
              size="small"
              onClick={handleDeleteInModal}
            >
              {t('delete')}
            </Button>
          </div>
          <div style={{ marginBottom: 12, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div>
              <strong>{t('status')}:</strong>
              <span style={{ marginLeft: 8, color: editingChunk?.enabled ? '#52c41a' : '#d9d9d9' }}>
                {editingChunk?.enabled ? `✓ ${t('enabled')}` : `✗ ${t('disabled')}`}
              </span>
            </div>
            <Switch
              checked={editingChunk?.enabled}
              onChange={(checked) => handleToggleEnabledInModal(checked)}
              size="small"
            />
          </div>
          <div style={{ marginBottom: 8 }}>
            <strong>{t('content')}:</strong>
            {isEditMode && <span style={{ marginLeft: 8, color: '#1890ff', fontSize: 12 }}>({t('editable')})</span>}
          </div>
          {isEditMode ? (
            <textarea
              className="chunk-modal-textarea chunk-modal-textarea-edit"
              value={editContent}
              onChange={(e) => setEditContent(e.target.value)}
              rows={15}
              style={{ width: '100%', boxSizing: 'border-box' }}
            />
          ) : (
            <div className="chunk-modal-textarea">
              {editContent}
            </div>
          )}
        </div>
      </Modal>
    </div>
  );
};

export default ChunkEditor;