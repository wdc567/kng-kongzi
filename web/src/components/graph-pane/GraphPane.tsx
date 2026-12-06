import React, { useState } from 'react';
import { Button, Input, Tag, message } from 'antd';
import { SearchOutlined, CloseOutlined, NodeIndexOutlined, LinkOutlined } from '@ant-design/icons';
import apiService, { type FileInfo } from '@/services/apiService';
import { t } from '@/i18n';
import useGraphStore from '@/stores/graphStore';
import KnowledgeGraphViewer from '../knowledge-graph/KnowledgeGraphViewer';
import GraphSearch from '../knowledge-graph/GraphSearch';
import './GraphPane.less';

interface GraphPaneProps {
  onOpenChunkEditor?: () => void;
  selectedFile?: FileInfo | null;
}

const GraphPane: React.FC<GraphPaneProps> = ({
  selectedFile,
}) => {
  const [searchVisible, setSearchVisible] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedResult, setSelectedResult] = useState<{ id: string; label: string; type: 'node' | 'edge' } | null>(null);

  const handleRefreshGraph = () => {
    // Reset the fetch-attempted flag so the graph data is actually reloaded
    useGraphStore.getState().setGraphDataFetchAttempted(false);
    useGraphStore.getState().triggerReload();
    message.success(t('graphRefreshed'));
  };

  const handleAddEntity = async () => {
    const name = prompt(t('enterEntityName'));
    if (!name) return;

    const type = prompt(t('enterEntityType'), 'concept');
    const description = prompt(t('enterDescription'), '');

    try {
      await apiService.createEntity(name, type || "concept", description || "", selectedFile?.path);
      message.success(t('addEntitySuccess'));
      handleRefreshGraph();
    } catch (error: any) {
      message.error(t('failedAddEntity', { message: error.message || t('unknownError') }));
      console.error("Error adding entity:", error);
    }
  };

  const handleAddRelation = async () => {
    const src = prompt(t('enterSourceEntity'));
    if (!src) return;

    const tgt = prompt(t('enterTargetEntity'));
    if (!tgt) return;

    const keywords = prompt(t('enterRelationKeywords'), '');
    const description = prompt(t('enterDescription'), '');
    const weight = parseFloat(prompt(t('enterWeight'), '1.0') || '1.0');

    try {
      await apiService.createRelation(src, tgt, description || "", keywords || "", weight, selectedFile?.path);
      message.success(t('addRelationSuccess'));
      handleRefreshGraph();
    } catch (error: any) {
      message.error(t('failedAddRelation', { message: error.message || t('unknownError') }));
      console.error("Error adding relation:", error);
    }
  };

  const handleSearchToggle = () => {
    if (searchVisible) {
      setSearchVisible(false);
      setSearchQuery('');
    } else {
      setSearchVisible(true);
    }
  };

  const handleSearchClose = () => {
    setSearchVisible(false);
    setSearchQuery('');
    setSelectedResult(null);
  };

  const handleSelectResult = (result: { id: string; label: string; type: 'node' | 'edge' }) => {
    setSelectedResult(result);
  };

  const handleResultClick = () => {
    // Return to input mode and show results again
    setSelectedResult(null);
    // Force re-search by temporarily clearing and restoring the query
    const currentQuery = searchQuery;
    setSearchQuery('');
    setTimeout(() => {
      setSearchQuery(currentQuery);
    }, 0);
  };

  const handleResultClear = () => {
    setSelectedResult(null);
    setSearchQuery('');
  };

  const handleResultsHidden = (result: { id: string; label: string; type: 'node' | 'edge' }) => {
    // When results are hidden by clicking outside, switch to button mode with the first result
    setSelectedResult(result);
  };

  return (
    <div className="graph-pane-container" style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      <div className="pane-header">
        <span>{t('knowledgeGraph')}</span>
        <div className="header-actions">
          {searchVisible ? (
            <div style={{ position: 'relative', display: 'flex', alignItems: 'center', flex: 1, marginLeft: 8 }}>
              {selectedResult ? (
                // Selected result button mode
                <div
                  className="selected-result-btn"
                  onClick={handleResultClick}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    width: '100%',
                    padding: '4px 8px',
                    background: '#f5f5f5',
                    border: '1px solid #d9d9d9',
                    borderRadius: '6px',
                    cursor: 'pointer',
                    transition: 'all 0.3s'
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                    {selectedResult.type === 'node' ? (
                      <NodeIndexOutlined style={{ color: '#1890ff' }} />
                    ) : (
                      <LinkOutlined style={{ color: '#52c41a' }} />
                    )}
                    <span style={{ fontSize: '14px' }}>{selectedResult.label}</span>
                    <Tag color={selectedResult.type === 'node' ? 'blue' : 'green'} style={{ height: 'auto', margin: 0 }}>
                      {selectedResult.type === 'node' ? t('node') : t('edge')}
                    </Tag>
                  </div>
                  <CloseOutlined
                    className="search-close-icon"
                    onClick={(e) => {
                      e.stopPropagation();
                      handleResultClear();
                    }}
                    style={{ color: '#999', cursor: 'pointer', padding: '4px' }}
                  />
                </div>
              ) : (
                // Normal search input mode
                <Input
                  ref={(input) => searchVisible && input?.focus()}
                  placeholder={t('searchNodesEdges')}
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  suffix={<CloseOutlined className="search-close-icon" onClick={handleSearchClose} />}
                  className="header-search-input"
                  style={{ width: '100%' }}
                />
              )}
              {/* Search results dropdown */}
              <GraphSearch 
                searchQuery={searchQuery} 
                onSelect={handleSelectResult}
                onResultsHidden={handleResultsHidden}
              />
            </div>
          ) : (
            <>
              <Button
                icon={<SearchOutlined />}
                onClick={handleSearchToggle}
                size="small"
                className="search-toggle-btn"
                title={t('search')}
              />
              <Button onClick={handleRefreshGraph} size="small">{t('refresh')}</Button>
              <Button onClick={handleAddEntity} size="small">{t('addEntity')}</Button>
              <Button onClick={handleAddRelation} size="small">{t('addRelation')}</Button>
            </>
          )}
        </div>
      </div>

      <div style={{ flex: 1, position: 'relative', background: '#f0f0f0', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
        <KnowledgeGraphViewer
          selectedFile={selectedFile}
          searchQuery={searchQuery}
        />
      </div>
    </div>
  );
};

export default GraphPane;