import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Input, Spin, Tree } from 'antd';
import { FolderOutlined, SearchOutlined } from '@ant-design/icons';
import apiService, { type FileInfo, type VirtualMaterialDirectoryNode } from '@/services/apiService';
import './FileTree.less';

interface FileTreeProps {
  onDirectorySelect: (files: FileInfo[], schoolPath: string | null) => void;
}

const FileTree: React.FC<FileTreeProps> = ({ onDirectorySelect }) => {
  const [treeData, setTreeData] = useState<VirtualMaterialDirectoryNode[]>([]);
  const [loading, setLoading] = useState(false);
  const [expandedKeys, setExpandedKeys] = useState<React.Key[]>([]);
  const [selectedKeys, setSelectedKeys] = useState<React.Key[]>([]);
  const [searchValue, setSearchValue] = useState('');
  const [searchVisible, setSearchVisible] = useState(false);

  useEffect(() => {
    const loadVirtualDirectory = async () => {
      setLoading(true);
      try {
        const response = await apiService.getVirtualMaterialDirectory();
        setTreeData(response.tree);
      } catch (error) {
        console.error('Failed to load virtual material directory:', error);
      } finally {
        setLoading(false);
      }
    };

    loadVirtualDirectory();
  }, []);

  const filteredTree = useMemo(() => {
    const keyword = searchValue.trim().toLowerCase();
    if (!keyword) return treeData;

    const filterNodes = (nodes: VirtualMaterialDirectoryNode[]): VirtualMaterialDirectoryNode[] => nodes
      .map((node) => {
        const children = filterNodes(node.children || []);
        if (node.title.toLowerCase().includes(keyword) || children.length > 0) {
          return { ...node, children };
        }
        return null;
      })
      .filter((node): node is VirtualMaterialDirectoryNode => node !== null);

    return filterNodes(treeData);
  }, [searchValue, treeData]);

  const handleSearch = useCallback((value: string) => {
    setSearchValue(value);
    if (!value.trim()) return;

    const keys: string[] = [];
    const collectMatchingBranches = (nodes: VirtualMaterialDirectoryNode[]) => {
      for (const node of nodes) {
        if (node.children.length > 0) {
          keys.push(node.key);
          collectMatchingBranches(node.children);
        }
      }
    };
    collectMatchingBranches(treeData);
    setExpandedKeys(keys);
  }, [treeData]);

  return (
    <div className="file-tree-container">
      <div className="pane-header">
        <span>材料目录</span>
        <div className="header-search">
          {searchVisible ? (
            <Input
              prefix={<SearchOutlined />}
              placeholder="搜索指标..."
              value={searchValue}
              onChange={(event) => handleSearch(event.target.value)}
              onBlur={() => { if (!searchValue) setSearchVisible(false); }}
              allowClear
              size="small"
              autoFocus
              style={{ width: 150 }}
            />
          ) : (
            <SearchOutlined
              className="search-icon-btn"
              onClick={() => setSearchVisible(true)}
            />
          )}
        </div>
      </div>

      <div className="file-tree-content">
        {loading ? (
          <div style={{ textAlign: 'center', padding: '20px' }}>
            <Spin />
          </div>
        ) : (
          <Tree
            showIcon
            blockNode
            treeData={filteredTree}
            expandedKeys={expandedKeys}
            selectedKeys={selectedKeys}
            onExpand={setExpandedKeys}
            onSelect={(keys, info: any) => {
              setSelectedKeys(keys);
              onDirectorySelect(info.node.files || [], info.node.school_path || null);
            }}
            icon={<FolderOutlined style={{ color: '#faad14' }} />}
          />
        )}
      </div>
    </div>
  );
};

export default FileTree;
