import React, { useState, useEffect, useCallback, useRef } from 'react';
import { Button, Breadcrumb, Popover, Modal, Input, Dropdown, Progress, Badge } from 'antd';
import { Tag as AntTag } from 'antd';
import type { MenuProps } from 'antd';
import { useScanStatus } from '@/contexts/ScanStatusContext';
import apiService, { type FileInfo } from '@/services/apiService';
import { t } from '@/i18n';
import { useFileSelectionStore } from '@/stores/fileSelectionStore';
import './FileList.less';

interface FileListProps {
  onFileSelect: (file: FileInfo) => void;
  currentPath?: string;
  onPathChange?: (path: string) => void;
  selectedFilePath?: string;
}

interface TransferItem {
  id: string;
  name: string;
  type: 'upload' | 'download';
  status: 'pending' | 'running' | 'done' | 'error';
  progress: number;
  error?: string;
}

const FileList: React.FC<FileListProps> = ({
  onFileSelect,
  currentPath: propCurrentPath,
  onPathChange,
  selectedFilePath,
}) => {
  const [currentPath, setCurrentPathState] = useState<string>('/');
  const [files, setFiles] = useState<FileInfo[]>([]);
  const [loading, setLoading] = useState(false);
  // Transfer list state
  const [transfers, setTransfers] = useState<TransferItem[]>([]);
  const [showTransfers, setShowTransfers] = useState(false);

  // Upload progress per directory (key = dirPath)
  const [uploadProgressMap, setUploadProgressMap] = useState<Map<string, number>>(new Map());

  // Dialog states
  const [renameModal, setRenameModal] = useState<{ visible: boolean; file?: FileInfo }>({ visible: false });
  const [renameValue, setRenameValue] = useState('');
  const [mkdirModal, setMkdirModal] = useState(false);
  const [mkdirValue, setMkdirValue] = useState('');
  const [moveModal, setMoveModal] = useState<{ visible: boolean; file?: FileInfo; mode: 'move' | 'copy' }>({ visible: false, mode: 'move' });
  const [moveDestValue, setMoveDestValue] = useState('');
  const [deleteModal, setDeleteModal] = useState<{ visible: boolean; file?: FileInfo }>({ visible: false });
  const [fabMenuOpen, setFabMenuOpen] = useState(false);

  const { selectedPaths, togglePath, selectAll: selectAllStore, deselectAll: deselectAllStore } = useFileSelectionStore();

  // Tags state
  const [allTags, setAllTags] = useState<Record<string, string[]>>({});
  const [activeTagFilter, setActiveTagFilter] = useState<string | null>(null);
  const [tagEditModal, setTagEditModal] = useState<{ visible: boolean; filePath: string; fileName: string }>({ visible: false, filePath: '', fileName: '' });
  const [tagEditValue, setTagEditValue] = useState('');
  const [tagEditTags, setTagEditTags] = useState<string[]>([]);
  const [generatingTags, setGeneratingTags] = useState<string | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);

  const { fileProgressMap } = useScanStatus();

  const actualCurrentPath = propCurrentPath !== undefined ? propCurrentPath : currentPath;

  const loadFiles = useCallback(async () => {
    try {
      setLoading(true);
      const response = await apiService.getFiles(actualCurrentPath);
      setFiles(response.files);
    } catch (error) {
      console.error('Failed to load files', error);
    } finally {
      setLoading(false);
    }
  }, [actualCurrentPath]);

  useEffect(() => {
    loadFiles();
  }, [loadFiles]);

  // Load all tags
  useEffect(() => {
    const loadTags = async () => {
      try {
        const tags = await apiService.getAllFileTags();
        setAllTags(tags);
      } catch (err) {
        console.error('Failed to load file tags', err);
      }
    };
    loadTags();
  }, [files]);

  const setPath = (newPath: string) => {
    if (onPathChange) {
      onPathChange(newPath);
    } else {
      setCurrentPathState(newPath);
    }
  };

  const enterDirectory = (dirName: string) => {
    const newPath = actualCurrentPath === '/' ? `/${dirName}` : `${actualCurrentPath}/${dirName}`;
    setPath(newPath);
  };

  const goToParentDirectory = () => {
    if (actualCurrentPath === '/') return;
    const pathParts = actualCurrentPath.split('/').filter(part => part !== '');
    if (pathParts.length > 1) {
      pathParts.pop();
      setPath(`/${pathParts.join('/')}`);
    } else {
      setPath('/');
    }
  };

  const handleFileClick = (file: FileInfo) => {
    if (file.is_dir) {
      enterDirectory(file.name);
      return;
    }
    onFileSelect(file);
  };

  // ========== Transfer helpers ==========

  const addTransfer = (item: Omit<TransferItem, 'id'>): string => {
    const id = `${Date.now()}-${Math.random()}`;
    setTransfers(prev => [...prev, { ...item, id }]);
    setShowTransfers(true);
    return id;
  };

  const updateTransfer = (id: string, patch: Partial<TransferItem>) => {
    setTransfers(prev => prev.map(t => t.id === id ? { ...t, ...patch } : t));
  };

  // ========== Upload ==========

  const handleUploadClick = () => {
    fileInputRef.current?.click();
  };

  const handleFilesSelected = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const selectedFiles = Array.from(e.target.files || []);
    if (selectedFiles.length === 0) return;
    e.target.value = '';

    for (const file of selectedFiles) {
      const transferId = addTransfer({ name: file.name, type: 'upload', status: 'running', progress: 0 });

      // Show inline progress in current directory
      setUploadProgressMap(prev => new Map(prev).set(actualCurrentPath, 0));

      try {
        await apiService.uploadFile(actualCurrentPath, file, (percent) => {
          updateTransfer(transferId, { progress: percent });
          setUploadProgressMap(prev => new Map(prev).set(actualCurrentPath, percent));
        });
        updateTransfer(transferId, { status: 'done', progress: 100 });
        setUploadProgressMap(prev => {
          const next = new Map(prev);
          next.delete(actualCurrentPath);
          return next;
        });
        await loadFiles();
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        updateTransfer(transferId, { status: 'error', error: msg });
        setUploadProgressMap(prev => {
          const next = new Map(prev);
          next.delete(actualCurrentPath);
          return next;
        });
      }
    }
  };

  // ========== Download ==========

  const handleDownload = (file: FileInfo) => {
    const filePath = actualCurrentPath === '/' ? `/${file.name}` : `${actualCurrentPath}/${file.name}`;
    const url = apiService.getDownloadUrl(filePath);
    const transferId = addTransfer({ name: file.name, type: 'download', status: 'running', progress: 0 });

    const xhr = new XMLHttpRequest();
    xhr.open('GET', url, true);
    xhr.responseType = 'blob';
    xhr.onprogress = (e) => {
      if (e.lengthComputable) {
        updateTransfer(transferId, { progress: Math.round((e.loaded / e.total) * 100) });
      }
    };
    xhr.onload = () => {
      if (xhr.status === 200) {
        const blob = xhr.response;
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = file.name;
        a.click();
        URL.revokeObjectURL(a.href);
        updateTransfer(transferId, { status: 'done', progress: 100 });
      } else {
        updateTransfer(transferId, { status: 'error', error: `HTTP ${xhr.status}` });
      }
    };
    xhr.onerror = () => updateTransfer(transferId, { status: 'error', error: 'Network error' });
    xhr.send();
  };

  // ========== Delete ==========

  const handleDeleteConfirm = async () => {
    if (!deleteModal.file) return;
    const file = deleteModal.file;
    setDeleteModal({ visible: false });
    const filePath = actualCurrentPath === '/' ? `/${file.name}` : `${actualCurrentPath}/${file.name}`;
    try {
      await apiService.deleteFile(filePath);
      await loadFiles();
    } catch (err) {
      alert(t('deleteFailed', { message: err instanceof Error ? err.message : String(err) }));
    }
  };

  // ========== Create Directory ==========

  const handleMkdirConfirm = async () => {
    const name = mkdirValue.trim();
    if (!name) return;
    setMkdirModal(false);
    setMkdirValue('');
    const dirPath = actualCurrentPath === '/' ? `/${name}` : `${actualCurrentPath}/${name}`;
    try {
      await apiService.createDirectory(dirPath);
      await loadFiles();
    } catch (err) {
      alert(t('createFolderFailed', { message: err instanceof Error ? err.message : String(err) }));
    }
  };

  // ========== Rename ==========

  const handleRenameConfirm = async () => {
    if (!renameModal.file) return;
    const newName = renameValue.trim();
    if (!newName) return;
    const file = renameModal.file;
    setRenameModal({ visible: false });
    const filePath = actualCurrentPath === '/' ? `/${file.name}` : `${actualCurrentPath}/${file.name}`;
    try {
      await apiService.renameFile(filePath, newName);
      await loadFiles();
    } catch (err) {
      alert(t('renameFailed', { message: err instanceof Error ? err.message : String(err) }));
    }
  };

  // ========== Move / Copy ==========

  const handleMoveConfirm = async () => {
    if (!moveModal.file) return;
    const dest = moveDestValue.trim();
    if (!dest) return;
    const file = moveModal.file;
    const mode = moveModal.mode;
    setMoveModal({ visible: false, mode: 'move' });
    setMoveDestValue('');
    const srcPath = actualCurrentPath === '/' ? `/${file.name}` : `${actualCurrentPath}/${file.name}`;
    const dstPath = dest.endsWith('/') ? `${dest}${file.name}` : `${dest}/${file.name}`;
    try {
      if (mode === 'move') {
        await apiService.moveFile(srcPath, dstPath);
      } else {
        await apiService.copyFile(srcPath, dstPath);
      }
      await loadFiles();
    } catch (err) {
      const key = mode === 'move' ? 'moveFailed' : 'copyFailed';
      alert(t(key, { message: err instanceof Error ? err.message : String(err) }));
    }
  };

  // ========== Context menu ==========

  const getContextMenu = (file: FileInfo): MenuProps['items'] => [
    {
      key: 'download',
      label: t('downloadFile'),
      disabled: file.is_dir,
      onClick: () => handleDownload(file),
    },
    { type: 'divider' },
    {
      key: 'rename',
      label: t('rename'),
      onClick: () => {
        setRenameValue(file.name);
        setRenameModal({ visible: true, file });
      },
    },
    {
      key: 'move',
      label: t('move'),
      onClick: () => {
        setMoveDestValue(actualCurrentPath);
        setMoveModal({ visible: true, file, mode: 'move' });
      },
    },
    {
      key: 'copy',
      label: t('copyTo'),
      onClick: () => {
        setMoveDestValue(actualCurrentPath);
        setMoveModal({ visible: true, file, mode: 'copy' });
      },
    },
    { type: 'divider' },
    {
      key: 'editTags',
      label: t('fileList.contextMenu.editTags'),
      onClick: () => handleEditTags(file),
    },
    {
      key: 'generateTags',
      label: generatingTags === (actualCurrentPath === '/' ? file.name : `${actualCurrentPath.substring(1)}/${file.name}`)
        ? t('fileList.tags.generating')
        : t('fileList.contextMenu.generateTags'),
      disabled: generatingTags !== null,
      onClick: () => handleGenerateTags(file),
    },
    { type: 'divider' },
    {
      key: 'delete',
      label: <span style={{ color: '#ff4d4f' }}>{t('deleteFile')}</span>,
      onClick: () => setDeleteModal({ visible: true, file }),
    },
  ];

  // ========== Stage info ==========

  const getStageInfo = (stage: string, progress: number) => {
    const stageLower = stage.toLowerCase();
    if (stageLower === 'failed') return { color: '#ff4d4f', bg: '#fff1f0', border: '#ffa39e', icon: '❌' };
    if (stageLower.includes('completed') || progress >= 100) return { color: '#52c41a', bg: '#f6ffed', border: '#b7eb8f', icon: '✅' };
    if (stageLower.includes('parsing')) return { color: '#fa8c16', bg: '#fff7e6', border: '#ffd591', icon: '📄' };
    if (stageLower.includes('text_insert') || stageLower.includes('separating')) return { color: '#1890ff', bg: '#e6f7ff', border: '#91d5ff', icon: '📝' };
    if (stageLower.includes('multimodal')) return { color: '#722ed1', bg: '#f9f0ff', border: '#d3adf7', icon: '🎨' };
    if (stageLower.includes('extract')) return { color: '#597ef7', bg: '#f0f5ff', border: '#adc6ff', icon: '🔬' };
    return { color: '#1890ff', bg: '#e6f7ff', border: '#91d5ff', icon: '⟳' };
  };

  // ========== Tag helpers ==========
  const getAllUniqueTags = (): string[] => {
    const tagSet = new Set<string>();
    Object.values(allTags).forEach(tags => tags.forEach(t => tagSet.add(t)));
    return Array.from(tagSet).sort();
  };

  const getFileTagsForDisplay = (filePath: string): string[] => {
    // filePath is relative path like "folder/file.txt"
    return allTags[filePath] || [];
  };

  const handleTagFilterClick = (tag: string | null) => {
    setActiveTagFilter(tag === activeTagFilter ? null : tag);
  };

  const handleEditTags = (file: FileInfo) => {
    const relPath = actualCurrentPath === '/' ? file.name : `${actualCurrentPath.substring(1)}/${file.name}`;
    const existingTags = allTags[relPath] || [];
    setTagEditTags([...existingTags]);
    setTagEditValue('');
    setTagEditModal({ visible: true, filePath: relPath, fileName: file.name });
  };

  const handleGenerateTags = async (file: FileInfo) => {
    const relPath = actualCurrentPath === '/' ? file.name : `${actualCurrentPath.substring(1)}/${file.name}`;
    setGeneratingTags(relPath);
    try {
      const newTags = await apiService.generateFileTags(relPath);
      setAllTags(prev => ({ ...prev, [relPath]: newTags }));
    } catch (err) {
      console.error('Failed to generate tags', err);
    } finally {
      setGeneratingTags(null);
    }
  };

  const handleTagEditAdd = () => {
    const val = tagEditValue.trim();
    if (val && !tagEditTags.includes(val)) {
      setTagEditTags(prev => [...prev, val]);
    }
    setTagEditValue('');
  };

  const handleTagEditRemove = (tag: string) => {
    setTagEditTags(prev => prev.filter(t => t !== tag));
  };

  const handleTagEditSave = async () => {
    try {
      await apiService.setFileTags(tagEditModal.filePath, tagEditTags);
      setAllTags(prev => ({ ...prev, [tagEditModal.filePath]: tagEditTags }));
    } catch (err) {
      console.error('Failed to save tags', err);
    }
    setTagEditModal({ visible: false, filePath: '', fileName: '' });
  };

  // Select all / deselect all for current file list
  const allFilePaths = files.filter(f => !f.is_dir).map(f => {
    const relPath = actualCurrentPath === '/' ? f.name : `${actualCurrentPath.substring(1)}/${f.name}`;
    return relPath;
  });
  const allSelected = allFilePaths.length > 0 && allFilePaths.every(p => selectedPaths.has(p));
  const handleSelectAll = () => {
    if (allSelected) {
      deselectAllStore(allFilePaths);
    } else {
      selectAllStore(allFilePaths);
    }
  };

  const runningTransfers = transfers.filter(t => t.status === 'running').length;
  const uploadProgress = uploadProgressMap.get(actualCurrentPath);

  return (
    <div className="file-list-container">
      <div className="pane-header">
        <span>{t('files')}</span>
        {files.some(f => !f.is_dir) && (
          <label className="select-all-label">
            <input
              type="checkbox"
              checked={allSelected}
              onChange={handleSelectAll}
            />
            <span style={{ marginLeft: 4, fontSize: 12 }}>
              {allSelected ? t('fileList.deselectAll') : t('fileList.selectAll')}
            </span>
          </label>
        )}
        <div className="control-group" id="folder-controls">
          <Badge count={runningTransfers} size="small">
            <Button size="small" onClick={() => setShowTransfers(v => !v)}>
              {t('transfers')}
            </Button>
          </Badge>
          <Button size="small" onClick={loadFiles} id="refresh-btn">{t('refresh')}</Button>
        </div>
      </div>

      {/* Floating Action Button */}
      <Dropdown
        menu={{
          items: [
            {
              key: 'upload',
              icon: <span>⬆️</span>,
              label: t('upload'),
              onClick: () => {
                setFabMenuOpen(false);
                handleUploadClick();
              },
            },
            {
              key: 'createFolder',
              icon: <span>📁</span>,
              label: t('createFolder'),
              onClick: () => {
                setFabMenuOpen(false);
                setMkdirModal(true);
              },
            },
          ],
        }}
        trigger={['click']}
        open={fabMenuOpen}
        onOpenChange={setFabMenuOpen}
        placement="topLeft"
      >
        <Button className="fab-button" type="primary" shape="circle" size="large">
          +
        </Button>
      </Dropdown>

      {/* Hidden file input */}
      <input
        ref={fileInputRef}
        type="file"
        multiple
        style={{ display: 'none' }}
        onChange={handleFilesSelected}
      />

      {/* Transfer list panel */}
      {showTransfers && (
        <div className="transfer-panel">
          <div className="transfer-panel-header">
            <span>{t('transfers')}</span>
            <Button size="small" type="text" onClick={() => setTransfers([])}>✕</Button>
          </div>
          {transfers.length === 0 ? (
            <div className="transfer-empty">{t('noTransfers')}</div>
          ) : (
            transfers.map(item => (
              <div key={item.id} className="transfer-item">
                <span className="transfer-icon">{item.type === 'upload' ? '⬆' : '⬇'}</span>
                <div className="transfer-info">
                  <div className="transfer-name">{item.name}</div>
                  {item.status === 'error' ? (
                    <div className="transfer-error">{item.error}</div>
                  ) : (
                    <Progress
                      percent={item.progress}
                      size="small"
                      status={item.status === 'done' ? 'success' : 'active'}
                    />
                  )}
                </div>
              </div>
            ))
          )}
        </div>
      )}

      {/* Upload progress for current directory */}
      {uploadProgress !== undefined && (
        <div className="dir-upload-progress">
          <span>{t('uploadingFile')}</span>
          <Progress percent={uploadProgress} size="small" status="active" />
        </div>
      )}

      <div className="navigation-controls">
        <Button onClick={goToParentDirectory} disabled={actualCurrentPath === '/'} size="small">..</Button>
        <Breadcrumb
          separator=">"
          items={actualCurrentPath.split('/').filter(p => p !== '').map((part, index, arr) => {
            const pathSoFar = '/' + arr.slice(0, index + 1).join('/');
            return {
              title: (
                <span onClick={() => setPath(pathSoFar)} style={{ cursor: 'pointer', color: '#1890ff' }}>
                  {part}
                </span>
              ),
            };
          })}
        />
      </div>

      {getAllUniqueTags().length > 0 && (
        <div className="tag-filter-bar">
          <span
            className={`tag-filter-chip ${activeTagFilter === null ? 'active' : ''}`}
            onClick={() => handleTagFilterClick(null)}
          >
            {t('fileList.tags.all')}
          </span>
          {getAllUniqueTags().map(tag => (
            <span
              key={tag}
              className={`tag-filter-chip ${activeTagFilter === tag ? 'active' : ''}`}
              onClick={() => handleTagFilterClick(tag)}
            >
              {tag}
            </span>
          ))}
        </div>
      )}

      <div id="file-list" className="file-list">
        {loading ? (
          <div>{t('loadingFiles')}</div>
        ) : files.length === 0 ? (
          <div>{t('noFilesFound')}</div>
        ) : (
          (() => {
            const displayFiles = activeTagFilter
              ? files.filter(f => {
                  if (f.is_dir) return true; // always show directories
                  const rel = actualCurrentPath === '/' ? f.name : `${actualCurrentPath.substring(1)}/${f.name}`;
                  return (allTags[rel] || []).includes(activeTagFilter);
                })
              : files;
            return displayFiles.map((file, index) => {
            const relativePath = actualCurrentPath === '/' ? file.name : `${actualCurrentPath.substring(1)}/${file.name}`;
            const fileProgress = fileProgressMap.get(relativePath);
            const isProcessing = fileProgress !== undefined;
            const stageInfo = isProcessing ? getStageInfo(fileProgress.stage, fileProgress.progress) : null;
            const isSelected = !file.is_dir && selectedFilePath !== undefined && file.path === selectedFilePath;
            const isStarred = !file.is_dir && selectedPaths.has(relativePath);
            const fileTags = !file.is_dir ? getFileTagsForDisplay(relativePath) : [];

            return (
              <Dropdown key={index} menu={{ items: getContextMenu(file) }} trigger={['contextMenu']}>
                <div
                  className={`file-item ${file.is_dir ? 'directory' : 'file'}${isSelected ? ' selected' : ''}${isStarred ? ' selected-for-chat' : ''}`}
                  onClick={() => handleFileClick(file)}
                >
                  {!file.is_dir && (
                    <span
                      className="star-toggle"
                      onClick={(e) => { e.stopPropagation(); togglePath(relativePath); }}
                      title={t('fileList.starToggle')}
                    >
                      {isStarred ? '\u2605' : '\u2606'}
                    </span>
                  )}
                  <span className={`icon ${file.is_dir ? 'directory-icon' : 'file-icon'}`}>
                    {file.is_dir ? '📁' : '📄'}
                  </span>
                  <div className="file-info">
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <span className="name">{file.name}</span>
                      {fileTags.length > 0 && (
                        <span className="file-tags-inline">
                          {fileTags.map(tag => (
                            <span key={tag} className="tag-chip">{tag}</span>
                          ))}
                        </span>
                      )}
                      {!file.is_dir && isProcessing && (
                        <span style={{ fontSize: '14px', marginLeft: '4px' }} title={`${t('status')}: ${fileProgress.stage}`}>
                          {stageInfo?.icon}
                        </span>
                      )}
                    </div>
                    <div className="meta">
                      <span className="size">{file.is_dir ? `${file.files_count} ${t('items')}` : `${file.size} ${t('bytes')}`}</span>
                      <span className="modified">{new Date(file.last_modified_timestamp * 1000).toLocaleString()}</span>
                      {!file.is_dir && isProcessing && (
                        <span className="status" style={{ color: stageInfo?.color }}>
                          {fileProgress.stage.replace('_', ' ')}
                        </span>
                      )}
                    </div>
                    {!file.is_dir && isProcessing && (
                      <Popover
                        content={<ScanProgressDetail fileProgress={fileProgress} fileName={file.name} />}
                        title={null}
                        trigger={['hover', 'click']}
                        placement="top"
                      >
                        <div className="file-progress" style={{ marginTop: '8px', padding: '8px', backgroundColor: stageInfo?.bg, borderRadius: '6px', border: `1px solid ${stageInfo?.border}`, cursor: 'pointer' }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px', fontSize: '11px' }}>
                            <span style={{ color: stageInfo?.color, fontWeight: 'bold' }}>{fileProgress.stage.replace('_', ' ').toUpperCase()}</span>
                            <span style={{ color: stageInfo?.color, fontWeight: 'bold' }}>{Math.round(fileProgress.progress)}%</span>
                          </div>
                          <div style={{ width: '100%', height: '10px', backgroundColor: '#f0f0f0', borderRadius: '5px', overflow: 'hidden' }}>
                            <div style={{ width: `${fileProgress.progress}%`, height: '100%', backgroundColor: stageInfo?.color, transition: 'width 0.3s ease' }} />
                          </div>
                          {fileProgress.multimodal_total !== undefined && fileProgress.multimodal_total > 0 && (
                            <div style={{ marginTop: '6px', fontSize: '10px', color: '#722ed1' }}>
                              🎨 {t('multimodal')}: {fileProgress.multimodal_completed ?? 0}/{fileProgress.multimodal_total}
                            </div>
                          )}
                        </div>
                      </Popover>
                    )}
                  </div>
                </div>
              </Dropdown>
            );
          })
          })()
        )}
      </div>

      {/* Delete confirmation */}
      <Modal
        title={t('deleteFile')}
        open={deleteModal.visible}
        onOk={handleDeleteConfirm}
        onCancel={() => setDeleteModal({ visible: false })}
        okButtonProps={{ danger: true }}
        okText={t('delete')}
        cancelText={t('cancel')}
        getContainer={document.body}
        zIndex={10000}
      >
        <p>{t('confirmDelete', { name: deleteModal.file?.name ?? '' })}</p>
      </Modal>

      {/* Create directory */}
      <Modal
        title={t('createFolder')}
        open={mkdirModal}
        onOk={handleMkdirConfirm}
        onCancel={() => { setMkdirModal(false); setMkdirValue(''); }}
        okText={t('ok')}
        cancelText={t('cancel')}
        getContainer={document.body}
        zIndex={10000}
      >
        <Input
          placeholder={t('enterFolderName')}
          value={mkdirValue}
          onChange={e => setMkdirValue(e.target.value)}
          onPressEnter={handleMkdirConfirm}
          autoFocus
        />
      </Modal>

      {/* Rename */}
      <Modal
        title={t('rename')}
        open={renameModal.visible}
        onOk={handleRenameConfirm}
        onCancel={() => setRenameModal({ visible: false })}
        okText={t('save')}
        cancelText={t('cancel')}
        getContainer={document.body}
        zIndex={10000}
      >
        <Input
          placeholder={t('enterNewName')}
          value={renameValue}
          onChange={e => setRenameValue(e.target.value)}
          onPressEnter={handleRenameConfirm}
          autoFocus
        />
      </Modal>

      {/* Move / Copy */}
      <Modal
        title={moveModal.mode === 'move' ? t('move') : t('copyTo')}
        open={moveModal.visible}
        onOk={handleMoveConfirm}
        onCancel={() => { setMoveModal({ visible: false, mode: 'move' }); setMoveDestValue(''); }}
        okText={t('ok')}
        cancelText={t('cancel')}
        getContainer={document.body}
        zIndex={10000}
      >
        <p>{t('destinationPath')}</p>
        <Input
          placeholder={t('enterDestinationPath')}
          value={moveDestValue}
          onChange={e => setMoveDestValue(e.target.value)}
          onPressEnter={handleMoveConfirm}
          autoFocus
        />
      </Modal>

      {/* Tag Edit Modal */}
      <Modal
        title={`${t('fileList.tags.edit')} - ${tagEditModal.fileName}`}
        open={tagEditModal.visible}
        onOk={handleTagEditSave}
        onCancel={() => setTagEditModal({ visible: false, filePath: '', fileName: '' })}
        okText={t('save')}
        cancelText={t('cancel')}
        getContainer={document.body}
        zIndex={10000}
      >
        <div style={{ marginBottom: 12 }}>
          {tagEditTags.map(tag => (
            <AntTag
              key={tag}
              closable
              onClose={() => handleTagEditRemove(tag)}
              color="blue"
              style={{ marginBottom: 4 }}
            >
              {tag}
            </AntTag>
          ))}
          {tagEditTags.length === 0 && (
            <span style={{ color: '#999', fontSize: 12 }}>{t('fileList.tags.empty')}</span>
          )}
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <Input
            size="small"
            placeholder={t('fileList.tags.inputPlaceholder')}
            value={tagEditValue}
            onChange={e => setTagEditValue(e.target.value)}
            onPressEnter={handleTagEditAdd}
            style={{ flex: 1 }}
          />
          <Button size="small" onClick={handleTagEditAdd}>{t('fileList.tags.add')}</Button>
        </div>
      </Modal>
    </div>
  );
};

// Extracted scan progress detail to avoid inline complexity
const ScanProgressDetail: React.FC<{ fileProgress: any; fileName: string }> = ({ fileProgress, fileName }) => (
  <div style={{ maxWidth: '400px', fontSize: '11px' }}>
    <div style={{ fontWeight: 'bold', marginBottom: '12px', fontSize: '12px', borderBottom: '1px solid #eee', paddingBottom: '8px' }}>
      📊 {fileName} - {t('detailedProgress')}
    </div>
    <div style={{ marginBottom: '12px', padding: '8px', backgroundColor: '#e6f7ff', borderRadius: '6px' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
        <span style={{ fontSize: '11px', fontWeight: 'bold', color: '#1890ff' }}>
          {t('overallProgress')}: {fileProgress.stage.replace('_', ' ').toUpperCase()}
        </span>
        <span style={{ fontSize: '11px', color: '#1890ff' }}>{Math.round(fileProgress.progress)}%</span>
      </div>
      <div style={{ width: '100%', height: '10px', backgroundColor: '#f0f0f0', borderRadius: '5px', overflow: 'hidden' }}>
        <div style={{ width: `${fileProgress.progress}%`, height: '100%', backgroundColor: '#1890ff', transition: 'width 0.3s ease' }} />
      </div>
    </div>
    {(fileProgress.parsing_cumulative_progress || fileProgress.parsing_stage_progress || (fileProgress.parsing_stages_history && fileProgress.parsing_stages_history.length > 0)) && (
      <div style={{ marginBottom: '12px' }}>
        {(fileProgress.parsing_cumulative_progress ?? 0) > 0 && (
          <div style={{ marginBottom: '12px', padding: '8px', backgroundColor: '#fff7e6', borderRadius: '6px', border: '1px solid #ffd591' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
              <span style={{ fontSize: '11px', fontWeight: 'bold', color: '#fa8c16' }}>📊 {t('parsingProgressCumulative')}</span>
              <span style={{ fontSize: '11px', color: '#fa8c16' }}>{(fileProgress.parsing_cumulative_progress ?? 0).toFixed(1)}%</span>
            </div>
            <div style={{ width: '100%', height: '10px', backgroundColor: '#f0f0f0', borderRadius: '5px', overflow: 'hidden' }}>
              <div style={{ width: `${fileProgress.parsing_cumulative_progress ?? 0}%`, height: '100%', backgroundColor: '#fa8c16', transition: 'width 0.3s ease' }} />
            </div>
          </div>
        )}
        {(fileProgress.parsing_stage_progress ?? 0) > 0 && (
          <div style={{ marginTop: '8px', marginLeft: '8px' }}>
            <div style={{ fontSize: '10px', color: '#666', marginBottom: '4px' }}>
              {t('currentStage')}: {fileProgress.parsing_stage || t('parsing')} ({fileProgress.parsing_current || 0}/{fileProgress.parsing_total || 0})
            </div>
            <div style={{ width: '100%', height: '8px', backgroundColor: '#f0f0f0', borderRadius: '4px', overflow: 'hidden' }}>
              <div style={{ width: `${fileProgress.parsing_stage_progress ?? 0}%`, height: '100%', backgroundColor: '#fa8c16', transition: 'width 0.3s ease' }} />
            </div>
          </div>
        )}
        {fileProgress.parsing_stages_history && fileProgress.parsing_stages_history.length > 0 && (
          <div style={{ marginTop: '6px', marginLeft: '8px' }}>
            <div style={{ fontSize: '10px', color: '#666', marginBottom: '4px' }}>✅ {t('completedStages')}:</div>
            {fileProgress.parsing_stages_history.map((stage: any, i: number) => (
              stage && typeof stage === 'object' && stage.stage !== undefined ? (
                <div key={`${stage.stage}-${i}`} style={{ fontSize: '10px', color: '#fa8c16', marginBottom: '2px' }}>
                  ✓ {stage.stage}: {(stage.progress ?? 0).toFixed(1)}%
                </div>
              ) : null
            ))}
          </div>
        )}
      </div>
    )}
    {(fileProgress.text_insert_total ?? 0) > 0 && (fileProgress.text_insert_progress ?? 0) > 0 && (
      <div style={{ marginBottom: '12px', padding: '8px', backgroundColor: '#e6f7ff', borderRadius: '6px', border: '1px solid #91d5ff' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
          <span style={{ fontSize: '11px', fontWeight: 'bold', color: '#1890ff' }}>📝 {t('textInsert')}: {fileProgress.text_insert_processed || 0}/{fileProgress.text_insert_total}</span>
          <span style={{ fontSize: '11px', color: '#1890ff' }}>{(fileProgress.text_insert_progress ?? 0).toFixed(1)}%</span>
        </div>
        <div style={{ width: '100%', height: '10px', backgroundColor: '#f0f0f0', borderRadius: '5px', overflow: 'hidden' }}>
          <div style={{ width: `${fileProgress.text_insert_progress ?? 0}%`, height: '100%', backgroundColor: '#1890ff', transition: 'width 0.3s ease' }} />
        </div>
      </div>
    )}
    {(fileProgress.multimodal_total ?? 0) > 0 && ((fileProgress.multimodal_completed || 0) / (fileProgress.multimodal_total ?? 1)) * 100 > 0 && (
      <div style={{ marginBottom: '12px', padding: '8px', backgroundColor: '#f9f0ff', borderRadius: '6px', border: '1px solid #d3adf7' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
          <span style={{ fontSize: '11px', fontWeight: 'bold', color: '#722ed1' }}>🎨 {t('multimodal')}: {fileProgress.multimodal_completed || 0}/{fileProgress.multimodal_total}</span>
          <span style={{ fontSize: '11px', color: '#722ed1' }}>{(((fileProgress.multimodal_completed || 0) / (fileProgress.multimodal_total ?? 1)) * 100).toFixed(1)}%</span>
        </div>
        <div style={{ width: '100%', height: '10px', backgroundColor: '#f0f0f0', borderRadius: '5px', overflow: 'hidden' }}>
          <div style={{ width: `${((fileProgress.multimodal_completed || 0) / (fileProgress.multimodal_total ?? 1)) * 100}%`, height: '100%', backgroundColor: '#722ed1', transition: 'width 0.3s ease' }} />
        </div>
      </div>
    )}
  </div>
);

export default FileList;
