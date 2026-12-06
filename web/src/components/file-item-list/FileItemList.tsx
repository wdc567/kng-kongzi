import React, { useState, useEffect, useCallback, useRef } from 'react';
import { Spin, Tag, Input } from 'antd';
import { SearchOutlined } from '@ant-design/icons';
import apiService, { type FileInfo } from '@/services/apiService';
import { do_request } from '@/services/common';
import './FileItemList.less';

interface FileItemListProps {
  onFileSelect: (file: FileInfo) => void;
  selectedFilePath?: string;
  virtualFiles?: FileInfo[];
}

const TAG_COLORS: Record<string, string> = {
  '知识点1': '#fa8c16',
  '知识点2': '#faad14',
  '重点': '#f5222d',
  '难点': '#722ed1',
  '考点': '#1890ff',
  '易错点': '#eb2f96',
  '核心概念': '#13c2c2',
  '关键公式': '#52c41a',
  '典型例题': '#fa8c16',
  '拓展内容': '#2f54eb',
};

const FileItemList: React.FC<FileItemListProps> = ({ onFileSelect, selectedFilePath, virtualFiles }) => {
  const [files, setFiles] = useState<FileInfo[]>([]);
  const [loading, setLoading] = useState(false);
  const [currentPath, setCurrentPath] = useState<string>('/');
  const [searchValue, setSearchValue] = useState('');
  const [searchVisible, setSearchVisible] = useState(false);
  const [evaluationPoints, setEvaluationPoints] = useState<Record<string, string[]>>({});
  const prevFilePathRef = useRef<string | undefined>(undefined);

  // 加载评估点映射
  useEffect(() => {
    const loadEvaluationPoints = async () => {
      try {
        const response = await do_request('/api/evaluation-points');
        if (response.ok) {
          const data = await response.json();
          setEvaluationPoints(data.file_points || {});
        }
      } catch (error) {
        console.error('Failed to load evaluation points:', error);
      }
    };
    loadEvaluationPoints();
  }, []);

  // Get the parent directory of a file path
  const getParentDir = (filePath: string): string => {
    const parts = filePath.split('/').filter(p => p !== '');
    parts.pop(); // remove file name
    return '/' + parts.join('/');
  };

  // Find the leaf directory containing the given path
  const findLeafDirectoryForFile = useCallback(async (filePath: string): Promise<string> => {
    let dir = getParentDir(filePath);
    if (!dir || dir === '/') dir = '/';

    // Descend into subdirectories until we reach a leaf (no subdirs)
    while (true) {
      try {
        const response = await apiService.getFiles(dir);
        const subdirs = response.files.filter(f => f.is_dir);
        if (subdirs.length === 0) {
          return dir;
        }
        // Find which subdir contains our file
        const containingSubdir = subdirs.find(sd => filePath.startsWith(sd.path));
        if (containingSubdir) {
          dir = containingSubdir.path;
        } else {
          // File is in current dir, which has subdirs but file is here
          return dir;
        }
      } catch {
        break;
      }
    }

    return dir;
  }, []);

  const loadFiles = useCallback(async (dirPath: string) => {
    setLoading(true);
    try {
      const response = await apiService.getFiles(dirPath);
      const onlyFiles = response.files.filter(f => !f.is_dir);
      setFiles(onlyFiles);
    } catch (error) {
      console.error('Failed to load files:', error);
    } finally {
      setLoading(false);
    }
  }, []);

  // When selectedFilePath changes, find the leaf directory and load its files
  useEffect(() => {
    if (virtualFiles !== undefined) return;
    if (prevFilePathRef.current === selectedFilePath) return;
    prevFilePathRef.current = selectedFilePath;

    if (!selectedFilePath) {
      // No file selected, load root
      setCurrentPath('/');
      loadFiles('/');
      return;
    }

    (async () => {
      const leafDir = await findLeafDirectoryForFile(selectedFilePath);
      setCurrentPath(leafDir);
      await loadFiles(leafDir);
    })();
  }, [selectedFilePath, findLeafDirectoryForFile, loadFiles, virtualFiles]);

  const handleSearch = useCallback(async (value: string) => {
    setSearchValue(value);

    if (virtualFiles !== undefined) return;

    if (!value.trim()) {
      return;
    }

    setLoading(true);
    try {
      const searchKeyword = value.toLowerCase();
      const queue: string[] = ['/'];
      let foundDirPath = '/';

      while (queue.length > 0) {
        const path = queue.shift()!;
        try {
          const response = await apiService.getFiles(path);
          const matched = response.files.find(
            f => !f.is_dir && f.name.toLowerCase().includes(searchKeyword)
          );
          if (matched) {
            foundDirPath = path;
            break;
          }
          response.files
            .filter(f => f.is_dir)
            .forEach(f => queue.push(f.path));
        } catch {
          // skip
        }
      }

      setCurrentPath(foundDirPath);
      await loadFiles(foundDirPath);
    } catch (error) {
      console.error('Search failed:', error);
    } finally {
      setLoading(false);
    }
  }, [loadFiles, virtualFiles]);

  const getFileTypeLabel = (fileName: string): string => {
    const ext = fileName.split('.').pop()?.toLowerCase();
    const typeMap: Record<string, string> = {
      pdf: 'PDF', doc: 'WORD', docx: 'WORD',
      xls: 'EXCEL', xlsx: 'EXCEL',
      ppt: 'PPT', pptx: 'PPT',
      jpg: 'IMAGE', jpeg: 'IMAGE', png: 'IMAGE', gif: 'IMAGE', webp: 'IMAGE',
      txt: 'TEXT', md: 'MD',
    };
    return typeMap[ext || ''] || ext?.toUpperCase() || 'FILE';
  };

  const handleFileClick = (file: FileInfo) => {
    onFileSelect(file);
  };

  const sourceFiles = (virtualFiles ?? files).filter((file, index, allFiles) => {
    const fileKey = file.logical_file_key ?? file.path;
    return allFiles.findIndex((candidate) => (
      (candidate.logical_file_key ?? candidate.path) === fileKey
    )) === index;
  });
  const filteredFiles = searchValue
    ? sourceFiles.filter(f => f.name.toLowerCase().includes(searchValue.toLowerCase()))
    : sourceFiles;

  return (
    <div className="file-item-list-container">
      <div className="pane-header">
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span>文件列表</span>
          <span className="path-indicator">{virtualFiles !== undefined ? '指标关联材料' : currentPath}</span>
          <span className="file-count-indicator">当前显示 {filteredFiles.length} 个文件</span>
        </div>
        <div className="header-search">
          {searchVisible ? (
            <Input
              prefix={<SearchOutlined />}
              placeholder="搜索文件名..."
              value={searchValue}
              onChange={(e) => handleSearch(e.target.value)}
              onBlur={() => { if (!searchValue) setSearchVisible(false); }}
              allowClear
              size="small"
              autoFocus
              style={{ width: 160 }}
            />
          ) : (
            <SearchOutlined
              className="search-icon-btn"
              onClick={() => setSearchVisible(true)}
            />
          )}
        </div>
      </div>
      <div className="file-item-list-content">
        {loading ? (
          <div style={{ textAlign: 'center', padding: '20px' }}>
            <Spin />
          </div>
        ) : filteredFiles.length === 0 ? (
          <div className="empty-state">暂无文件</div>
        ) : (
          filteredFiles.map((file) => {
            const isSelected = selectedFilePath === file.path;
            const filePoints = evaluationPoints[file.name] || [];
            return (
              <div
                key={file.path}
                className={`file-item-card ${isSelected ? 'selected' : ''}`}
                onClick={() => handleFileClick(file)}
              >
                <div className="file-type-badge">
                  {getFileTypeLabel(file.name)}
                </div>
                <div className="file-content">
                  <div className="file-title">{file.name}</div>
                  {filePoints.length > 0 && (
                    <div className="file-tags">
                      {filePoints.map(point => (
                        <Tag
                          key={point}
                          color={TAG_COLORS[point] || 'blue'}
                          className="scoring-tag"
                        >
                          {point}
                        </Tag>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
};

export default FileItemList;
