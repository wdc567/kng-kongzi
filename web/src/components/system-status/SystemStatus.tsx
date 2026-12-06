import React, { useState, useEffect, useRef, useCallback } from 'react';
import { App as AntdApp, Button, Space, Dropdown, Collapse, Tag } from 'antd';
import { DownOutlined, LoadingOutlined, CheckCircleOutlined, EditOutlined } from '@ant-design/icons';
import { useScanStatus } from '@/contexts/ScanStatusContext';
import ModelConfig from '../modal-component/ModelConfig';
import ScanConfig from '../modal-component/ScanConfig';
import { t } from '@/i18n';
import './SystemStatus.less';
import { do_request } from '@/services/common';

interface SystemStatusProps {
  onFileClick?: (filePath: string) => void;
}

interface ModelConfigData {
  llm: { model?: string; base_url?: string; api_key?: string; max_tokens?: number | null };
  vision: { model?: string; base_url?: string; api_key?: string; max_tokens?: number | null };
  embedding: { model?: string; base_url?: string; api_key?: string; max_token_size?: number | null };
}

const SystemStatus: React.FC<SystemStatusProps> = ({ onFileClick }) => {
  const { modal } = AntdApp.useApp();
  const { status, progressExpanded, setProgressExpanded } = useScanStatus();
  const [modelConfigOpen, setModelConfigOpen] = useState(false);
  const [scanConfigOpen, setScanConfigOpen] = useState(false);
  const [modelConfigData, setModelConfigData] = useState<ModelConfigData | null>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const collapseRef = useRef<HTMLDivElement>(null);
  const [detailMaxHeight, setDetailMaxHeight] = useState<number | undefined>(undefined);
  const [activityClock, setActivityClock] = useState(Date.now());
  const [currentFileObservedAt, setCurrentFileObservedAt] = useState(Date.now());
  const [lastProgressChangedAt, setLastProgressChangedAt] = useState(Date.now());
  const currentFileRef = useRef('');
  const progressSignatureRef = useRef('');

  // Calculate max-height for detailed progress content so it scrolls only when needed
  const updateDetailMaxHeight = useCallback(() => {
    if (!progressExpanded || !collapseRef.current || !panelRef.current) {
      setDetailMaxHeight(undefined);
      return;
    }
    const panelRect = panelRef.current.getBoundingClientRect();
    // Find the collapse header to get the top of the content area
    const headerEl = collapseRef.current.querySelector('.ant-collapse-header');
    if (!headerEl) return;
    const headerBottom = headerEl.getBoundingClientRect().bottom;
    const available = panelRect.bottom - headerBottom - 32; // subtract panel padding + collapse content padding
    setDetailMaxHeight(Math.max(160, Math.min(520, available)));
  }, [progressExpanded]);

  useEffect(() => {
    updateDetailMaxHeight();
    if (!progressExpanded) return;
    // Re-calculate after Collapse animation completes
    const timer = setTimeout(updateDetailMaxHeight, 300);
    const observer = new ResizeObserver(updateDetailMaxHeight);
    if (panelRef.current) observer.observe(panelRef.current);
    return () => { observer.disconnect(); clearTimeout(timer); };
  }, [progressExpanded, updateDetailMaxHeight, status?.scanning]);

  const fetchModelConfig = async () => {
    try {
      const response = await do_request('/api/config/model');
      if (response.ok) {
        const data: ModelConfigData = await response.json();
        setModelConfigData(data);
      }
    } catch (error) {
      console.error('Error fetching model config:', error);
    }
  };

  useEffect(() => {
    fetchModelConfig();
  }, []);

  // Re-fetch model config after modal closes (to refresh after edits)
  useEffect(() => {
    if (!modelConfigOpen && modelConfigData !== null) {
      fetchModelConfig();
    }
  }, [modelConfigOpen]);

  const handleParseClick = async (isForce: boolean = false) => {
    try {
      const scanConfig = status?.scan_config;
      const response = await do_request('/api/scan/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          is_force: isForce,
          skip_entity_extraction: scanConfig?.skip_entity_extraction ?? false,
          enable_image: scanConfig?.enable_image ?? true,
          enable_table: scanConfig?.enable_table ?? true,
          enable_equation: scanConfig?.enable_equation ?? true,
          parser: scanConfig?.parser ?? undefined,
          mineru_api_url: scanConfig?.mineru_api_url || undefined,
          docling_api_url: scanConfig?.docling_api_url || undefined,
        }),
      });
      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || t('scanFailed'));
      }
    } catch (error) {
      console.error('Scan error:', error);
    }
  };

  const confirmForceParse = () => {
    modal.confirm({
      title: t('forceParseDeleteAllData'),
      content: t('forceParseWarning'),
      okText: t('ok'),
      cancelText: t('cancel'),
      okType: 'danger',
      zIndex: 1100,
      onOk: () => handleParseClick(true),
    });
  };

  const handleCancelClick = async () => {
    try {
      const response = await do_request('/api/scan/cancel', { method: 'POST' });
      const data = await response.json();
      console.log('Cancel response:', data.message);
    } catch (error) {
      console.error('Cancel error:', error);
      alert(t('failedCancelScan', { message: error instanceof Error ? error.message : t('unknownError') }));
    }
  };

  const formatTime = (timestamp: number) => {
    if (timestamp === 0) return t('never');
    return new Date(timestamp * 1000).toLocaleString();
  };

  const formatDuration = (seconds: number) => {
    if (seconds === 0) return t('zeroSeconds');
    const hrs = Math.floor(seconds / 3600);
    const mins = Math.floor((seconds % 3600) / 60);
    const secs = seconds % 60;
    return t('durationHms', { hrs, mins, secs });
  };

  const normalizeFilePath = (filePath: string) =>
    filePath.replace(/\\/g, '/').replace(/^\/+/, '');

  // Backend status and the file tree can differ only by slash direction or a leading slash.
  const getCurrentFileProgress = () => {
    if (!status?.progress?.current_file || !status?.progress?.file_progress) {
      return null;
    }
    const exact = status.progress.file_progress[status.progress.current_file];
    if (exact) return exact;
    const normalizedCurrentFile = normalizeFilePath(status.progress.current_file);
    const match = Object.entries(status.progress.file_progress).find(
      ([filePath]) => normalizeFilePath(filePath) === normalizedCurrentFile,
    );
    return match?.[1] ?? null;
  };

  const currentFileProgress = getCurrentFileProgress();
  const currentStage = currentFileProgress?.stage || status?.progress?.current_file_stage || 'pending';
  const currentProgress = Math.max(
    0,
    Math.min(
      100,
      currentFileProgress?.progress
        ?? status?.progress?.current_file_stage_progress
        ?? 0,
    ),
  );

  const stageDisplayName = (stage?: string) => {
    const stageNames: Record<string, string> = {
      pending: '准备处理',
      parsing: '文档解析',
      parsed: '解析完成',
      separating: '内容分类',
      text_insert: 'LightRAG 文本与知识图谱处理',
      multimodal: '多模态内容处理',
      extract: '实体与关系抽取',
      entity_extraction: '实体与关系抽取',
      entity_merge: '实体合并',
      relation_merge: '关系合并',
      completed: '处理完成',
      failed: '处理失败',
    };
    if (!stage) return '准备处理';
    return stageNames[stage.toLowerCase()] || stage.replace(/_/g, ' ');
  };

  const formatObservedDuration = (milliseconds: number) => {
    const seconds = Math.max(0, Math.floor(milliseconds / 1000));
    if (seconds < 60) return `${seconds} 秒`;
    const minutes = Math.floor(seconds / 60);
    const remainder = seconds % 60;
    if (minutes < 60) return `${minutes} 分 ${remainder} 秒`;
    const hours = Math.floor(minutes / 60);
    return `${hours} 小时 ${minutes % 60} 分`;
  };

  useEffect(() => {
    if (!status?.scanning) return;
    const timer = window.setInterval(() => setActivityClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [status?.scanning]);

  useEffect(() => {
    if (!status?.scanning || !status.progress?.current_file) {
      currentFileRef.current = '';
      progressSignatureRef.current = '';
      return;
    }

    const now = Date.now();
    const filePath = normalizeFilePath(status.progress.current_file);
    const progressSignature = JSON.stringify({
      stage: currentStage,
      progress: currentProgress,
      parsingStage: currentFileProgress?.parsing_stage,
      parsingCurrent: currentFileProgress?.parsing_current,
      parsingProgress: currentFileProgress?.parsing_stage_progress,
      textInserted: currentFileProgress?.text_insert_processed,
      entities: currentFileProgress?.ee_processed,
      entityMerge: currentFileProgress?.em_processed,
      relations: currentFileProgress?.rm_processed,
      multimodal: currentFileProgress?.multimodal_completed,
      llm: currentFileProgress?.llm_calls_completed,
      embedding: currentFileProgress?.embed_calls_completed,
    });

    if (currentFileRef.current !== filePath) {
      currentFileRef.current = filePath;
      progressSignatureRef.current = progressSignature;
      setCurrentFileObservedAt(now);
      setLastProgressChangedAt(now);
      setActivityClock(now);
    } else if (progressSignatureRef.current !== progressSignature) {
      progressSignatureRef.current = progressSignature;
      setLastProgressChangedAt(now);
      setActivityClock(now);
    }
  }, [status, currentFileProgress, currentProgress, currentStage]);

  const fileProgressEntries = Object.values(status?.progress?.file_progress ?? {});
  const completedFiles = Math.max(
    status?.progress?.processed_files ?? 0,
    fileProgressEntries.filter((progress) => progress.stage === 'completed').length,
  );
  const failedFiles = Math.max(
    status?.progress?.failed_files ?? 0,
    fileProgressEntries.filter((progress) => progress.stage === 'failed').length,
  );
  const totalFiles = status?.progress?.total_files ?? 0;
  const remainingFiles = Math.max(0, totalFiles - completedFiles - failedFiles);
  const secondsSinceProgressChanged = Math.floor((activityClock - lastProgressChangedAt) / 1000);
  const progressIsQuiet = status?.scanning
    && Boolean(status.progress?.current_file)
    && secondsSinceProgressChanged >= 15;
  const parserProgressIsIndeterminate = progressIsQuiet
    && currentStage.toLowerCase() === 'parsing';

  // Render progress bar component
  const renderProgressBar = (label: string, value: number, color: string, bgColor: string, borderColor?: string, subLabel?: string) => (
    <div style={{ marginBottom: '12px', padding: '8px', backgroundColor: bgColor, borderRadius: '6px', border: borderColor ? `1px solid ${borderColor}` : 'none' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
        <span style={{ fontSize: '11px', fontWeight: 'bold', color }}>{label}</span>
        {subLabel && <span style={{ fontSize: '11px', color }}>{subLabel}</span>}
        {!subLabel && <span style={{ fontSize: '11px', color }}>{value.toFixed(1)}%</span>}
      </div>
      <div style={{ width: '100%', height: '10px', backgroundColor: '#f0f0f0', borderRadius: '5px', overflow: 'hidden' }}>
        <div style={{ width: `${value}%`, height: '100%', backgroundColor: color, transition: 'width 0.3s ease' }} />
      </div>
    </div>
  );

  // Helper to display model name (masked when hidden)
  const modelDisplayName = (model?: string) => {
    if (!model || model === '') return t('defaultFromServer');
    return model;
  };

  const scanConfig = status?.scan_config;

  return (
    <div className="system-status-panel" ref={panelRef}>
      <div className="panel-header">
        <span>{t('systemStatus')}</span>
        <div className="panel-actions">
          <Space.Compact>
            {status?.scanning ? (
              <Button onClick={handleCancelClick} danger>{t('cancelScan')}</Button>
            ) : (
              <Button onClick={() => handleParseClick(false)}>{t('parse')}</Button>
            )}
            <Dropdown
              menu={{
                items: [{ key: 'force-parse', label: t('forceParseDeleteAllData'), danger: true, onClick: confirmForceParse }],
              }}
              trigger={['hover']}
              disabled={status?.scanning}
            >
              <Button disabled={status?.scanning}><DownOutlined /></Button>
            </Dropdown>
          </Space.Compact>
        </div>
      </div>
      <div className="panel-content">
        {status ? (
          <div className="status-info">
            {status.scan_error && (
              <div style={{ padding: '8px 12px', marginBottom: '12px', backgroundColor: '#fff2f0', border: '1px solid #ffccc7', borderRadius: '6px', color: '#cf1322', fontSize: '13px' }}>
                <strong>{t('error')}:</strong> {status.scan_error}
              </div>
            )}
            <div className="status-item">
              <span className="status-label">{t('status')}:</span>
              <span className={`status-value ${status.scanning ? 'scanning' : 'idle'}`}>
                {status.scanning ? (
                  <span style={{ display: 'flex', alignItems: 'center', gap: '6px', color: '#1890ff' }}>
                    <LoadingOutlined style={{ fontSize: '16px', animation: 'spin 1s linear infinite' }} />
                    <span>{t('scanning')}</span>
                  </span>
                ) : (
                  <span style={{ display: 'flex', alignItems: 'center', gap: '6px', color: '#52c41a' }}>
                    <CheckCircleOutlined style={{ fontSize: '16px' }} />
                    <span>{t('idle')}</span>
                  </span>
                )}
              </span>
            </div>
            <div className="status-item">
              <span className="status-label">{t('lastScanStart')}:</span>
              <span className="status-value">{formatTime(status.last_scan_start_time)}</span>
            </div>
            <div className="status-item">
              <span className="status-label">{t('lastScanEnd')}:</span>
              <span className="status-value">{formatTime(status.last_scan_end_time)}</span>
            </div>
            <div className="status-item">
              <span className="status-label">{t('uptime')}:</span>
              <span className="status-value">{formatDuration(status.uptime_seconds)}</span>
            </div>

            {/* Scan Configuration Card */}
            <div style={{ marginTop: '12px', padding: '10px 12px', backgroundColor: '#fafafa', borderRadius: '6px', border: '1px solid #f0f0f0' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
                <span style={{ fontSize: '12px', fontWeight: 600, color: '#333' }}>{t('scanConfiguration')}</span>
                <Button
                  type="text"
                  size="small"
                  icon={<EditOutlined />}
                  onClick={() => setScanConfigOpen(true)}
                  disabled={status?.scanning}
                  style={{ fontSize: '12px', color: '#1890ff', padding: '0 4px' }}
                />
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px 16px', fontSize: '11px', color: '#666' }}>
                <span>{t('scanMode')}: <b style={{ color: '#333' }}>{scanConfig?.skip_entity_extraction ? t('chunkOnly') : t('generateKnowledgeGraph')}</b></span>
                <span>{t('parser')}: <b style={{ color: '#333' }}>{scanConfig?.parser || 'Hybrid'}</b></span>
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', marginTop: '6px' }}>
                <Tag color={scanConfig?.enable_image !== false ? 'green' : 'default'} style={{ fontSize: '10px', margin: 0, padding: '0 4px' }}>{t('enableImage')}</Tag>
                <Tag color={scanConfig?.enable_table !== false ? 'green' : 'default'} style={{ fontSize: '10px', margin: 0, padding: '0 4px' }}>{t('enableTable')}</Tag>
                <Tag color={scanConfig?.enable_equation !== false ? 'green' : 'default'} style={{ fontSize: '10px', margin: 0, padding: '0 4px' }}>{t('enableEquation')}</Tag>
              </div>
              {(scanConfig?.mineru_api_url || scanConfig?.docling_api_url) && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '2px', marginTop: '6px', fontSize: '10px', color: '#999' }}>
                  {scanConfig.mineru_api_url && <span>MinerU: {scanConfig.mineru_api_url}</span>}
                  {scanConfig.docling_api_url && <span>Docling: {scanConfig.docling_api_url}</span>}
                </div>
              )}
            </div>

            {/* Model Configuration Card */}
            <div style={{ marginTop: '8px', padding: '10px 12px', backgroundColor: '#fafafa', borderRadius: '6px', border: '1px solid #f0f0f0' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
                <span style={{ fontSize: '12px', fontWeight: 600, color: '#333' }}>{t('modelConfiguration')}</span>
                <Button
                  type="text"
                  size="small"
                  icon={<EditOutlined />}
                  onClick={() => setModelConfigOpen(true)}
                  disabled={status?.scanning}
                  style={{ fontSize: '12px', color: '#1890ff', padding: '0 4px' }}
                />
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '3px', fontSize: '11px', color: '#666' }}>
                <span>LLM: <b style={{ color: '#333' }}>{modelDisplayName(modelConfigData?.llm?.model)}</b></span>
                <span>Vision: <b style={{ color: '#333' }}>{modelDisplayName(modelConfigData?.vision?.model)}</b></span>
                <span>Embedding: <b style={{ color: '#333' }}>{modelDisplayName(modelConfigData?.embedding?.model)}</b></span>
              </div>
            </div>

            {status.progress && (
              <div className="status-item progress-section" style={{ flexDirection: 'column', alignItems: 'stretch' }}>
                <span className="status-label" style={{ marginBottom: '4px' }}>{t('progress')}:</span>
                <div style={{ width: '100%' }}>
                  {/* Overall progress - only show when scan has started */}
                  {status.progress.total_files > 0 ? (
                    <>
                      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
                        <span style={{ fontSize: '12px', fontWeight: 'bold' }}>{t('overallProgress')}</span>
                        <span className="file-count-summary">
                          <span className="completed-count">{completedFiles} {t('completed')}</span>
                          <span className="failed-count">{failedFiles} {t('failed')}</span>
                          <span>{remainingFiles} {t('remaining')}</span>
                        </span>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
                        <span style={{ fontSize: '12px' }}>{status.progress.overall_progress.toFixed(1)}%</span>
                      </div>
                      <div style={{ width: '100%', height: '10px', backgroundColor: '#f0f0f0', borderRadius: '5px', overflow: 'hidden', marginBottom: '8px' }}>
                        <div style={{ width: `${status.progress.overall_progress}%`, height: '100%', backgroundColor: '#1890ff', transition: 'width 0.3s ease' }} />
                      </div>
                    </>
                  ) : (
                    <span style={{ fontSize: '12px', color: '#999' }}>{t('waitingForScanStart')}</span>
                  )}

                  {/* Current parsing file - always visible when scanning */}
                  {status.scanning && status.progress?.current_file && (
                    <div className={`current-file-progress-card${progressIsQuiet ? ' progress-quiet' : ''}`}>
                      <div
                        className="current-file-heading"
                        onClick={() => onFileClick?.(status.progress!.current_file!)}
                        role={onFileClick ? 'button' : undefined}
                        title={onFileClick ? '点击打开当前文件' : undefined}
                      >
                        <span className="current-file-label">
                          <LoadingOutlined />
                          当前正在处理
                        </span>
                        <span className="current-file-name">
                          {status.progress.current_file.split(/[\\/]/).pop() || status.progress.current_file}
                        </span>
                        <span className="current-file-path">{status.progress.current_file}</span>
                      </div>

                      <div className="current-file-stage-row">
                        <span className="stage-badge">{stageDisplayName(currentStage)}</span>
                        <strong>
                          {parserProgressIsIndeterminate ? '处理中' : `${currentProgress.toFixed(1)}%`}
                        </strong>
                      </div>
                      <div className="current-file-progress-track">
                        <div
                          className="current-file-progress-value"
                          style={{ width: `${currentProgress}%` }}
                        />
                        {currentProgress < 100 && <div className="current-file-progress-activity" />}
                      </div>

                      {currentFileProgress?.parsing_stage && (
                        <div className="parser-stage-detail">
                          <span>解析子阶段：{currentFileProgress.parsing_stage}</span>
                          {(currentFileProgress.parsing_total ?? 0) > 0 && (
                            <span>
                              {currentFileProgress.parsing_current ?? 0}/{currentFileProgress.parsing_total}
                              {' · '}
                              {(currentFileProgress.parsing_stage_progress ?? 0).toFixed(1)}%
                            </span>
                          )}
                        </div>
                      )}

                      <div className="current-file-activity">
                        <span>本页面已观察处理 {formatObservedDuration(activityClock - currentFileObservedAt)}</span>
                        <span>距进度变化 {formatObservedDuration(activityClock - lastProgressChangedAt)}</span>
                      </div>

                      {progressIsQuiet && (
                        <div className="parser-quiet-hint">
                          <LoadingOutlined />
                          <span>后台正在处理，请稍事等待。</span>
                        </div>
                      )}
                    </div>
                  )}

                  {/* Expandable detailed progress */}
                  <Collapse
                    ref={collapseRef as any}
                    size="small"
                    activeKey={progressExpanded ? ['1'] : []}
                    onChange={(keys) => setProgressExpanded(keys.length > 0)}
                    items={[{
                      key: '1',
                      label: <span style={{ fontSize: '12px', color: '#1890ff' }}>{t('detailedProgress')}{status.progress.total_files > 0 && ` (${completedFiles + failedFiles}/${status.progress.total_files} ${t('files')})`}</span>,
                      children: (
                        <div className="progress-detail-scroll" style={{ maxHeight: detailMaxHeight ?? 360 }}>
                          {/* Current file progress - only show when currentFileProgress exists AND has progress > 0 */}
                          {currentFileProgress && (currentFileProgress.progress > 0 || currentFileProgress.stage === 'failed') && (
                            <div style={{ marginBottom: '12px', padding: '8px', backgroundColor: currentFileProgress.stage === 'failed' ? '#fff2f0' : '#e6f7ff', borderRadius: '6px' }}>
                              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
                                <span style={{ fontSize: '11px', fontWeight: 'bold', color: currentFileProgress.stage === 'failed' ? '#ff4d4f' : '#1890ff', marginRight: '8px', overflowWrap: 'break-word' }}>📁 {status.progress.current_file}</span>
                                <span style={{ fontSize: '11px', color: currentFileProgress.stage === 'failed' ? '#ff4d4f' : '#1890ff', flexShrink: 0 }}>{currentFileProgress.stage === 'failed' ? t('failed') : `${currentFileProgress.progress.toFixed(1)}%`}</span>
                              </div>
                              {currentFileProgress.stage === 'failed' ? (
                                <div style={{ fontSize: '10px', color: '#ff4d4f', marginTop: '4px', overflowWrap: 'break-word', whiteSpace: 'pre-wrap' }}>
                                  {currentFileProgress.error || t('unknownError')}
                                </div>
                              ) : (
                                <>
                                  <div style={{ width: '100%', height: '10px', backgroundColor: '#f0f0f0', borderRadius: '5px', overflow: 'hidden' }}>
                                    <div style={{ width: `${currentFileProgress.progress}%`, height: '100%', backgroundColor: '#1890ff', transition: 'width 0.3s ease' }} />
                                  </div>
                                  {currentFileProgress.stage && (
                                    <div style={{ fontSize: '10px', color: '#1890ff', marginTop: '4px', textAlign: 'right', opacity: 0.8 }}>{currentFileProgress.stage.replace('_', ' ').toUpperCase()}</div>
                                  )}
                                </>
                              )}
                            </div>
                          )}

                          {/* Parsing progress - only show when currentFileProgress exists AND has displayable parsing data */}
                          {currentFileProgress && (
                            (currentFileProgress.parsing_cumulative_progress ?? 0) > 0 ||
                            (currentFileProgress.parsing_stage_progress ?? 0) > 0 ||
                            (currentFileProgress.parsing_stages_history && currentFileProgress.parsing_stages_history.length > 0)
                          ) && (
                            <div style={{ marginBottom: '12px' }}>
                              {/* Cumulative progress bar (overall parsing progress) - only show when > 0 */}
                              {(currentFileProgress.parsing_cumulative_progress ?? 0) > 0 && renderProgressBar(
                                `📊 ${t('parsingProgressCumulative')}`,
                                currentFileProgress.parsing_cumulative_progress ?? 0,
                                '#fa8c16',
                                '#fff7e6',
                                '#ffd591'
                              )}
                              {/* Current stage progress bar - only show when > 0 */}
                              {(currentFileProgress.parsing_stage_progress ?? 0) > 0 && (
                                <div style={{ marginTop: '8px', marginLeft: '8px' }}>
                                  <div style={{ fontSize: '10px', color: '#666', marginBottom: '4px' }}>
                                    {t('currentStage')}: {currentFileProgress.parsing_stage || t('parsing')} ({currentFileProgress.parsing_current || 0}/{currentFileProgress.parsing_total || 0})
                                  </div>
                                  <div style={{ width: '100%', height: '8px', backgroundColor: '#f0f0f0', borderRadius: '4px', overflow: 'hidden' }}>
                                    <div style={{ width: `${currentFileProgress.parsing_stage_progress ?? 0}%`, height: '100%', backgroundColor: '#fa8c16', transition: 'width 0.3s ease' }} />
                                  </div>
                                  <div style={{ fontSize: '9px', color: '#fa8c16', marginTop: '2px', textAlign: 'right' }}>
                                    {(currentFileProgress.parsing_stage_progress ?? 0).toFixed(1)}%
                                  </div>
                                </div>
                              )}
                              {/* Show completed stages history - only if it's a valid array */}
                              {currentFileProgress.parsing_stages_history &&
                               Array.isArray(currentFileProgress.parsing_stages_history) &&
                               currentFileProgress.parsing_stages_history.length > 0 && (
                                <div style={{ marginTop: '6px', marginLeft: '8px' }}>
                                  <div style={{ fontSize: '10px', color: '#666', marginBottom: '4px' }}>
                                    ✅ {t('completedStages')}:
                                  </div>
                                  {currentFileProgress.parsing_stages_history.map((stage: any, index: number) => {
                                    // Skip invalid entries
                                    if (!stage || typeof stage !== 'object' || stage.stage === undefined) {
                                      return null;
                                    }
                                    return (
                                      <div key={`${stage.stage || 'unknown'}-${index}`} style={{ fontSize: '10px', color: '#fa8c16', marginBottom: '2px' }}>
                                        ✓ {stage.stage}: {(stage.progress ?? 0).toFixed(1)}%
                                      </div>
                                    );
                                  })}
                                </div>
                              )}
                            </div>
                          )}

                          {/* Text Insert progress - only show when currentFileProgress exists AND has data */}
                          {currentFileProgress && (currentFileProgress.text_insert_total ?? 0) > 0 && (currentFileProgress.text_insert_progress ?? 0) > 0 && renderProgressBar(
                            `📝 ${t('textInsert')}: ${currentFileProgress.text_insert_processed}/${currentFileProgress.text_insert_total}`,
                            currentFileProgress.text_insert_progress ?? 0,
                            '#1890ff',
                            '#e6f7ff',
                            '#91d5ff'
                          )}

                          {/* Entity Extraction (text) - only show when currentFileProgress exists AND has data */}
                          {currentFileProgress && (currentFileProgress.ee_total ?? 0) > 0 && (currentFileProgress.ee_progress ?? 0) > 0 && renderProgressBar(
                            `🔍 ${t('entityExtraction')}: ${currentFileProgress.ee_processed}/${currentFileProgress.ee_total}`,
                            currentFileProgress.ee_progress ?? 0,
                            '#fa8c16',
                            '#fff7e6',
                            '#ffd591'
                          )}

                          {/* Entity Merge (text) - only show when currentFileProgress exists AND has data */}
                          {currentFileProgress && (currentFileProgress.em_total ?? 0) > 0 && (currentFileProgress.em_progress ?? 0) > 0 && (
                            <div>
                              {renderProgressBar(
                                `🔗 ${t('entityMerge')}: ${currentFileProgress.em_processed}/${currentFileProgress.em_total}`,
                                currentFileProgress.em_progress ?? 0,
                                '#52c41a',
                                '#f6ffed',
                                '#b7eb8f'
                              )}
                              {/* Phase 1 - only show when has progress */}
                              {currentFileProgress && (currentFileProgress.em_phase1_total ?? 0) > 0 && (currentFileProgress.em_phase1_progress ?? 0) > 0 && (
                                <div style={{ marginBottom: '6px', marginLeft: '12px' }}>
                                  <div style={{ fontSize: '10px', color: '#73d13d', marginBottom: '2px' }}>
                                    {t('phase1ProcessEntities')}: {currentFileProgress.em_phase1_processed ?? 0}/{currentFileProgress.em_phase1_total ?? 0} ({(currentFileProgress.em_phase1_progress ?? 0).toFixed(1)}%)
                                  </div>
                                  <div style={{ width: '100%', height: '6px', backgroundColor: '#f0f0f0', borderRadius: '3px', overflow: 'hidden' }}>
                                    <div style={{ width: `${currentFileProgress.em_phase1_progress ?? 0}%`, height: '100%', backgroundColor: '#73d13d', transition: 'width 0.3s ease' }} />
                                  </div>
                                </div>
                              )}
                              {/* Phase 2 - only show when has progress */}
                              {currentFileProgress && (currentFileProgress.em_phase2_total ?? 0) > 0 && (currentFileProgress.em_phase2_progress ?? 0) > 0 && (
                                <div style={{ marginBottom: '6px', marginLeft: '12px' }}>
                                  <div style={{ fontSize: '10px', color: '#95de64', marginBottom: '2px' }}>
                                    {t('phase2ProcessRelations')}: {currentFileProgress.em_phase2_processed ?? 0}/{currentFileProgress.em_phase2_total ?? 0} ({(currentFileProgress.em_phase2_progress ?? 0).toFixed(1)}%)
                                  </div>
                                  <div style={{ width: '100%', height: '6px', backgroundColor: '#f0f0f0', borderRadius: '3px', overflow: 'hidden' }}>
                                    <div style={{ width: `${currentFileProgress.em_phase2_progress ?? 0}%`, height: '100%', backgroundColor: '#95de64', transition: 'width 0.3s ease' }} />
                                  </div>
                                </div>
                              )}
                              {/* Phase 3 - only show when has progress */}
                              {currentFileProgress && (currentFileProgress.em_phase3_total ?? 0) > 0 && (currentFileProgress.em_phase3_progress ?? 0) > 0 && (
                                <div style={{ marginBottom: '6px', marginLeft: '12px' }}>
                                  <div style={{ fontSize: '10px', color: '#b7eb8f', marginBottom: '2px' }}>
                                    {t('phase3UpdateStorage')}: {currentFileProgress.em_phase3_processed ?? 0}/{currentFileProgress.em_phase3_total ?? 0} ({(currentFileProgress.em_phase3_progress ?? 0).toFixed(1)}%)
                                  </div>
                                  <div style={{ width: '100%', height: '6px', backgroundColor: '#f0f0f0', borderRadius: '3px', overflow: 'hidden' }}>
                                    <div style={{ width: `${currentFileProgress.em_phase3_progress ?? 0}%`, height: '100%', backgroundColor: '#b7eb8f', transition: 'width 0.3s ease' }} />
                                  </div>
                                </div>
                              )}
                            </div>
                          )}

                          {/* Relation Merge (text) - only show when currentFileProgress exists AND has data */}
                          {currentFileProgress && (currentFileProgress.rm_total ?? 0) > 0 && (currentFileProgress.rm_progress ?? 0) > 0 && renderProgressBar(
                            `🔗 ${t('relationMerge')}: ${currentFileProgress.rm_processed}/${currentFileProgress.rm_total}`,
                            currentFileProgress.rm_progress ?? 0,
                            '#eb2f96',
                            '#fff0f6',
                            '#ffd6e7'
                          )}

                          {/* Multimodal progress - only show when currentFileProgress exists AND has data */}
                          {currentFileProgress && (currentFileProgress.multimodal_total ?? 0) > 0 && ((currentFileProgress.multimodal_completed || 0) / (currentFileProgress.multimodal_total ?? 1)) * 100 > 0 && renderProgressBar(
                            `🎨 ${t('multimodal')}: ${currentFileProgress.multimodal_completed}/${currentFileProgress.multimodal_total}`,
                            ((currentFileProgress.multimodal_completed || 0) / (currentFileProgress.multimodal_total ?? 1)) * 100,
                            '#722ed1',
                            '#f9f0ff',
                            '#d3adf7'
                          )}

                          {/* Multimodal Entity Extraction */}
                          {currentFileProgress && (currentFileProgress.mm_ee_total ?? 0) > 0 && (currentFileProgress.mm_ee_progress ?? 0) > 0 && renderProgressBar(
                            `🔍 ${t('multimodalEntityExtraction')}: ${currentFileProgress.mm_ee_processed}/${currentFileProgress.mm_ee_total}`,
                            currentFileProgress.mm_ee_progress ?? 0,
                            '#13c2c2',
                            '#e6fffb',
                            '#87e8de'
                          )}

                          {/* Multimodal Entity Merge */}
                          {currentFileProgress && (currentFileProgress.mm_em_total ?? 0) > 0 && (currentFileProgress.mm_em_progress ?? 0) > 0 && (
                            <div>
                              {renderProgressBar(
                                `🔗 ${t('multimodalEntityMerge')}: ${currentFileProgress.mm_em_processed}/${currentFileProgress.mm_em_total}`,
                                currentFileProgress.mm_em_progress ?? 0,
                                '#1890ff',
                                '#e6f7ff',
                                '#91d5ff'
                              )}
                              {/* Phase 1 */}
                              {currentFileProgress && (currentFileProgress.mm_em_phase1_total ?? 0) > 0 && (currentFileProgress.mm_em_phase1_progress ?? 0) > 0 && (
                                <div style={{ marginBottom: '6px', marginLeft: '12px' }}>
                                  <div style={{ fontSize: '10px', color: '#40a9ff', marginBottom: '2px' }}>
                                    {t('phase1ProcessEntities')}: {currentFileProgress.mm_em_phase1_processed ?? 0}/{currentFileProgress.mm_em_phase1_total ?? 0} ({(currentFileProgress.mm_em_phase1_progress ?? 0).toFixed(1)}%)
                                  </div>
                                  <div style={{ width: '100%', height: '6px', backgroundColor: '#f0f0f0', borderRadius: '3px', overflow: 'hidden' }}>
                                    <div style={{ width: `${currentFileProgress.mm_em_phase1_progress ?? 0}%`, height: '100%', backgroundColor: '#40a9ff', transition: 'width 0.3s ease' }} />
                                  </div>
                                </div>
                              )}
                              {/* Phase 2 */}
                              {currentFileProgress && (currentFileProgress.mm_em_phase2_total ?? 0) > 0 && (currentFileProgress.mm_em_phase2_progress ?? 0) > 0 && (
                                <div style={{ marginBottom: '6px', marginLeft: '12px' }}>
                                  <div style={{ fontSize: '10px', color: '#69c0ff', marginBottom: '2px' }}>
                                    {t('phase2ProcessRelations')}: {currentFileProgress.mm_em_phase2_processed ?? 0}/{currentFileProgress.mm_em_phase2_total ?? 0} ({(currentFileProgress.mm_em_phase2_progress ?? 0).toFixed(1)}%)
                                  </div>
                                  <div style={{ width: '100%', height: '6px', backgroundColor: '#f0f0f0', borderRadius: '3px', overflow: 'hidden' }}>
                                    <div style={{ width: `${currentFileProgress.mm_em_phase2_progress ?? 0}%`, height: '100%', backgroundColor: '#69c0ff', transition: 'width 0.3s ease' }} />
                                  </div>
                                </div>
                              )}
                              {/* Phase 3 */}
                              {currentFileProgress && (currentFileProgress.mm_em_phase3_total ?? 0) > 0 && (currentFileProgress.mm_em_phase3_progress ?? 0) > 0 && (
                                <div style={{ marginBottom: '6px', marginLeft: '12px' }}>
                                  <div style={{ fontSize: '10px', color: '#91d5ff', marginBottom: '2px' }}>
                                    {t('phase3UpdateStorage')}: {currentFileProgress.mm_em_phase3_processed ?? 0}/{currentFileProgress.mm_em_phase3_total ?? 0} ({(currentFileProgress.mm_em_phase3_progress ?? 0).toFixed(1)}%)
                                  </div>
                                  <div style={{ width: '100%', height: '6px', backgroundColor: '#f0f0f0', borderRadius: '3px', overflow: 'hidden' }}>
                                    <div style={{ width: `${currentFileProgress.mm_em_phase3_progress ?? 0}%`, height: '100%', backgroundColor: '#91d5ff', transition: 'width 0.3s ease' }} />
                                  </div>
                                </div>
                              )}
                            </div>
                          )}

                          {/* Multimodal Relation Merge */}
                          {currentFileProgress && (currentFileProgress.mm_rm_total ?? 0) > 0 && (currentFileProgress.mm_rm_progress ?? 0) > 0 && renderProgressBar(
                            `🔗 ${t('multimodalRelationMerge')}: ${currentFileProgress.mm_rm_processed}/${currentFileProgress.mm_rm_total}`,
                            currentFileProgress.mm_rm_progress ?? 0,
                            '#2f54eb',
                            '#f0f5ff',
                            '#adc6ff'
                          )}

                          {/* LLM/VLM API Calls */}
                          {currentFileProgress && (currentFileProgress.llm_calls_started ?? 0) > 0 && (() => {
                            const llmCompleted = Math.min(currentFileProgress.llm_calls_completed ?? 0, currentFileProgress.llm_calls_started ?? 0);
                            return renderProgressBar(
                              `🤖 ${t('llmCalls')}: ${llmCompleted}/${currentFileProgress.llm_calls_started ?? 0}`,
                              (currentFileProgress.llm_calls_started ?? 0) > 0
                                ? (llmCompleted / (currentFileProgress.llm_calls_started ?? 1)) * 100
                                : 0,
                              '#722ed1',
                              '#f9f0ff',
                              '#d3adf7'
                            );
                          })()}

                          {/* Embed API Calls */}
                          {currentFileProgress && (currentFileProgress.embed_calls_started ?? 0) > 0 && (() => {
                            const embedCompleted = Math.min(currentFileProgress.embed_calls_completed ?? 0, currentFileProgress.embed_calls_started ?? 0);
                            return renderProgressBar(
                              `🔢 ${t('embedCalls')}: ${embedCompleted}/${currentFileProgress.embed_calls_started ?? 0}`,
                              (currentFileProgress.embed_calls_started ?? 0) > 0
                                ? (embedCompleted / (currentFileProgress.embed_calls_started ?? 1)) * 100
                                : 0,
                              '#13c2c2',
                              '#e6fffb',
                              '#87e8de'
                            );
                          })()}

                          {/* Failed files list */}
                          {status.progress.file_progress && Object.values(status.progress.file_progress).some((fp: any) => fp.stage === 'failed') && (
                            <div style={{ marginTop: '12px', padding: '8px', backgroundColor: '#fff2f0', borderRadius: '6px', border: '1px solid #ffccc7' }}>
                              <div style={{ fontSize: '11px', fontWeight: 'bold', color: '#ff4d4f', marginBottom: '6px' }}>
                                ❌ {t('failedFiles')}:
                              </div>
                              {Object.entries(status.progress.file_progress)
                                .filter(([, fp]: [string, any]) => fp.stage === 'failed')
                                .map(([fileName, fp]: [string, any]) => (
                                  <div key={fileName} style={{ marginBottom: '6px', padding: '6px 8px', backgroundColor: '#fff', borderRadius: '4px', border: '1px solid #ffd8d4' }}>
                                    <div style={{ fontSize: '10px', fontWeight: 'bold', color: '#cf1322', overflowWrap: 'break-word' }}>
                                      📄 {fileName.split(/[\\/]/).pop() || fileName}
                                    </div>
                                    <div style={{ fontSize: '10px', color: '#ff4d4f', marginTop: '2px', overflowWrap: 'break-word', whiteSpace: 'pre-wrap' }}>
                                      {fp.error || t('unknownError')}
                                    </div>
                                  </div>
                                ))}
                            </div>
                          )}

                        </div>
                      ),
                    }]}
                    style={{ marginBottom: '12px' }}
                  />
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="status-loading">{t('loadingSystemStatus')}</div>
        )}
      </div>

      <ModelConfig open={modelConfigOpen} onClose={() => setModelConfigOpen(false)} disabled={status?.scanning} />
      <ScanConfig open={scanConfigOpen} onClose={() => setScanConfigOpen(false)} disabled={status?.scanning} />
    </div>
  );
};

export default SystemStatus;
