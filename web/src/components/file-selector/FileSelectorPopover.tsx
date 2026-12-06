import React, { useState, useCallback, useRef } from 'react';
import { Button, Input, Popover, List, Tree } from 'antd';
import { UnorderedListOutlined, ApartmentOutlined, FolderOpenOutlined, FileOutlined } from '@ant-design/icons';
import type { PopoverProps } from 'antd';
import type { TreeDataNode, TreeProps } from 'antd';
import { t } from '@/i18n';
import apiService from '@/services/apiService';

interface FileSelectorPopoverProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  placement?: PopoverProps['placement'];
  mode: 'single' | 'multi';
  selectedPaths?: string[];
  onFileSelect?: (path: string) => void;
  onFileToggle?: (path: string) => void;
  trigger: React.ReactNode;
}

type ViewMode = 'list' | 'tree';

interface FileEntry {
  name: string;
  path: string;
  is_dir: boolean;
}

const FileSelectorPopover: React.FC<FileSelectorPopoverProps> = ({
  open,
  onOpenChange,
  placement = 'topLeft',
  mode,
  selectedPaths = [],
  onFileSelect,
  onFileToggle,
  trigger,
}) => {
  const [viewMode, setViewMode] = useState<ViewMode>('tree');
  const [searchText, setSearchText] = useState('');

  // Flat list state (list mode)
  const [flatFileList, setFlatFileList] = useState<FileEntry[]>([]);
  const [flatLoading, setFlatLoading] = useState(false);
  const flatLoaded = useRef(false);

  // Tree state (tree mode)
  const [treeData, setTreeData] = useState<TreeDataNode[]>([]);
  const [treeLoadedKeys, setTreeLoadedKeys] = useState<Set<string>>(new Set());
  const [expandedKeys, setExpandedKeys] = useState<string[]>([]);
  const treeRootLoaded = useRef(false);

  // Load all files recursively (flat list mode)
  const loadAllFiles = useCallback(async () => {
    setFlatLoading(true);
    try {
      const allFiles: FileEntry[] = [];
      const queue = ['/'];
      while (queue.length > 0) {
        const dir = queue.shift()!;
        const result = await apiService.getFiles(dir);
        for (const f of result.files) {
          if (f.is_dir) {
            queue.push(f.path);
          } else {
            allFiles.push({ name: f.name, path: f.path, is_dir: false });
          }
        }
      }
      setFlatFileList(allFiles);
      flatLoaded.current = true;
    } catch (error) {
      console.error('Failed to load file list:', error);
    } finally {
      setFlatLoading(false);
    }
  }, []);

  // Load root directory for tree mode
  const loadTreeRoot = useCallback(async () => {
    if (treeRootLoaded.current) return;
    try {
      const result = await apiService.getFiles('/');
      const sorted = [...result.files].sort((a, b) => {
        if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1;
        return a.name.localeCompare(b.name);
      });
      const nodes = sorted.map(f => fileToTreeNode(f));
      setTreeData(nodes);
      treeRootLoaded.current = true;
    } catch (error) {
      console.error('Failed to load tree root:', error);
    }
  }, []);

  // Lazy-load tree children on expand
  const onLoadData: TreeProps['loadData'] = useCallback(async (treeNode) => {
    const { key, children } = treeNode;
    if (children && (children as TreeDataNode[]).length > 0) return;
    if (treeLoadedKeys.has(key as string)) return;

    const dirPath = key as string;
    try {
      const result = await apiService.getFiles(dirPath);
      const sorted = [...result.files].sort((a, b) => {
        if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1;
        return a.name.localeCompare(b.name);
      });
      const childNodes = sorted.map(f => fileToTreeNode(f));
      setTreeData(prev => updateTreeChildren(prev, dirPath, childNodes));
      setTreeLoadedKeys(prev => new Set(prev).add(dirPath));
    } catch (error) {
      console.error(`Failed to load tree children for ${dirPath}:`, error);
    }
  }, [treeLoadedKeys]);

  // Handle open change — load data on first open
  const handleOpenChange = useCallback((newOpen: boolean) => {
    onOpenChange(newOpen);
    if (newOpen) {
      if (viewMode === 'list' && !flatLoaded.current) {
        loadAllFiles();
      }
      if (viewMode === 'tree') {
        loadTreeRoot();
      }
    }
  }, [viewMode, onOpenChange, loadAllFiles, loadTreeRoot]);

  // Switch view mode and load data if needed
  const handleViewModeChange = useCallback((newMode: ViewMode) => {
    setViewMode(newMode);
    if (newMode === 'list' && !flatLoaded.current) {
      loadAllFiles();
    }
    if (newMode === 'tree') {
      loadTreeRoot();
    }
  }, [loadAllFiles, loadTreeRoot]);

  // File click handler
  const handleFileClick = useCallback((filePath: string) => {
    if (mode === 'single') {
      onFileSelect?.(filePath);
      onOpenChange(false);
    } else {
      onFileToggle?.(filePath);
    }
  }, [mode, onFileSelect, onFileToggle, onOpenChange]);

  // Filtered flat list
  const filteredFlatList = searchText
    ? flatFileList.filter(f => f.path.toLowerCase().includes(searchText.toLowerCase()))
    : flatFileList;

  // Filtered tree data — when searching, show only matching files and their parents
  const filteredTreeData = searchText
    ? filterTreeData(treeData, searchText.toLowerCase())
    : treeData;

  // Auto-expand all when searching
  const effectiveExpandedKeys = searchText
    ? getAllDirKeys(filteredTreeData)
    : expandedKeys;

  const content = (
    <div style={{ width: 280 }}>
      <div style={{ display: 'flex', gap: 4, marginBottom: 6 }}>
        <Input
          size="small"
          placeholder={t('searchNodesEdges')}
          value={searchText}
          onChange={e => setSearchText(e.target.value)}
          allowClear
          style={{ flex: 1 }}
        />
        <Button.Group size="small">
          <Button
            type={viewMode === 'list' ? 'primary' : 'default'}
            icon={<UnorderedListOutlined />}
            onClick={() => handleViewModeChange('list')}
            title={t('files')}
          />
          <Button
            type={viewMode === 'tree' ? 'primary' : 'default'}
            icon={<ApartmentOutlined />}
            onClick={() => handleViewModeChange('tree')}
            title={t('knowledgeGraph')}
          />
        </Button.Group>
      </div>
      <div style={{ maxHeight: 300, overflowY: 'auto' }}>
        {viewMode === 'list' ? renderFlatList() : renderTree()}
      </div>
    </div>
  );

  function renderFlatList() {
    if (flatLoading) {
      return <div style={{ textAlign: 'center', padding: '20px', color: '#999' }}>{t('loadingReferenceFiles')}</div>;
    }
    if (flatFileList.length === 0) {
      return <div style={{ textAlign: 'center', padding: '20px', color: '#999' }}>{t('noReferenceFiles')}</div>;
    }
    return (
      <List
        size="small"
        dataSource={filteredFlatList}
        locale={{ emptyText: t('noResultsFound') }}
        renderItem={(file) => {
          const isSelected = selectedPaths.includes(file.path);
          return (
            <List.Item
              style={{
                padding: '4px 8px',
                cursor: 'pointer',
                backgroundColor: isSelected ? '#e6f7ff' : undefined,
                borderRadius: 4,
              }}
              onClick={() => handleFileClick(file.path)}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, width: '100%' }}>
                {mode === 'multi' && <span style={{ width: 16, textAlign: 'center', fontSize: 11, color: isSelected ? '#1890ff' : '#d9d9d9' }}>{isSelected ? '☑' : '☐'}</span>}
                <span style={{ fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {file.path}
                </span>
              </div>
            </List.Item>
          );
        }}
      />
    );
  }

  function renderTree() {
    if (filteredTreeData.length === 0 && !treeRootLoaded.current) {
      return <div style={{ textAlign: 'center', padding: '20px', color: '#999' }}>{t('loadingReferenceFiles')}</div>;
    }
    if (filteredTreeData.length === 0) {
      return <div style={{ textAlign: 'center', padding: '20px', color: '#999' }}>{t('noReferenceFiles')}</div>;
    }
    return (
      <Tree
        showIcon
        blockNode
        loadData={onLoadData}
        treeData={filteredTreeData}
        expandedKeys={effectiveExpandedKeys}
        onExpand={(keys) => setExpandedKeys(keys as string[])}
        onSelect={(keys, info) => {
          if (!info.node.isLeaf) return;
          const key = keys[0] as string;
          if (key) handleFileClick(key);
        }}
        onCheck={(_checked, info) => {
          if (!info.node.isLeaf) return;
          const key = info.node.key as string;
          if (key) handleFileClick(key);
        }}
        titleRender={(nodeData) => {
          const isSelected = selectedPaths.includes(nodeData.key as string);
          return (
            <span style={{
              fontSize: 12,
              color: isSelected ? '#1890ff' : undefined,
              fontWeight: isSelected ? 600 : undefined,
            }}>
              {nodeData.title as string}
            </span>
          );
        }}
      />
    );
  }

  return (
    <Popover
      open={open}
      onOpenChange={handleOpenChange}
      placement={placement}
      trigger="click"
      content={content}
      title={t('selectReferenceFiles')}
    >
      {trigger}
    </Popover>
  );
};

// Helpers

function fileToTreeNode(f: { name: string; path: string; is_dir: boolean }): TreeDataNode {
  return {
    key: f.path,
    title: f.name,
    icon: f.is_dir ? <FolderOpenOutlined /> : <FileOutlined />,
    isLeaf: !f.is_dir,
  };
}

function updateTreeChildren(data: TreeDataNode[], targetKey: string, children: TreeDataNode[]): TreeDataNode[] {
  return data.map(node => {
    if (node.key === targetKey) {
      return { ...node, children };
    }
    if (node.children) {
      return { ...node, children: updateTreeChildren(node.children, targetKey, children) };
    }
    return node;
  });
}

function filterTreeData(data: TreeDataNode[], search: string): TreeDataNode[] {
  const result: TreeDataNode[] = [];
  for (const node of data) {
    if (node.isLeaf) {
      if ((node.key as string).toLowerCase().includes(search)) {
        result.push(node);
      }
    } else {
      const filteredChildren = node.children
        ? filterTreeData(node.children, search)
        : [];
      // Include directory if it has matching children or its own name matches
      if (filteredChildren.length > 0 || (node.key as string).toLowerCase().includes(search)) {
        result.push({ ...node, children: filteredChildren.length > 0 ? filteredChildren : undefined });
      }
    }
  }
  return result;
}

function getAllDirKeys(data: TreeDataNode[]): string[] {
  const keys: string[] = [];
  for (const node of data) {
    if (!node.isLeaf) {
      keys.push(node.key as string);
      if (node.children) {
        keys.push(...getAllDirKeys(node.children));
      }
    }
  }
  return keys;
}

export default FileSelectorPopover;