import React, { useState, useEffect, useRef, useCallback } from 'react';
import { Button, Input, Collapse, Select, Typography, Popconfirm, Tag, Modal } from 'antd';
import { DeleteOutlined, ClearOutlined, FolderOpenOutlined, PaperClipOutlined, SettingOutlined } from '@ant-design/icons';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { t } from '@/i18n';
import { do_request } from '@/services/common';
import FileSelectorPopover from '../file-selector/FileSelectorPopover';
import { createUuid } from '@/utils/uuid';
import './BotPane.less';

interface ToolCall { name: string; input: string; }
interface ProgressItem { content: string; tool_hint: boolean; }
interface Message {
  id: string;
  role: 'user' | 'assistant' | 'tool';
  content: string;
  progress: ProgressItem[];
  tool_calls?: ToolCall[];
  activeToolIndex?: number; // index of currently expanded tool_call, -1 = all collapsed
  attachedFileNames?: string[];
}
interface SessionInfo { key: string; created_at: string; updated_at: string; }

const BotPane: React.FC = () => {
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [sessionKey, setSessionKey] = useState('sdk:default');
  const [messages, setMessages] = useState<Message[]>([]);
  const [inputValue, setInputValue] = useState('');
  const [isRunning, setIsRunning] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const assistantIdRef = useRef<string>('');
  const systemPromptRef = useRef<any>(null);

  // Bot system prompt state
  const [botSystemPrompt, setBotSystemPrompt] = useState('');
  const [systemPromptModalOpen, setSystemPromptModalOpen] = useState(false);

  // File selector open states
  const [promptFileOpen, setPromptFileOpen] = useState(false);
  const [refFileOpen, setRefFileOpen] = useState(false);

  // Per-message referenced files
  const [referencedFilePaths, setReferencedFilePaths] = useState<string[]>([]);

  // File upload state
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [attachedFiles, setAttachedFiles] = useState<File[]>([]);

  const loadSessions = async () => {
    try {
      const res = await do_request('/api/bot/sessions');
      const data = await res.json();
      setSessions(data.sessions || []);
    } catch { /* ignore */ }
  };

  const loadBotSystemPrompt = async () => {
    try {
      const res = await do_request('/api/bot/system_prompt');
      if (res.ok) {
        const data = await res.json();
        setBotSystemPrompt(data.system_prompt || '');
      }
    } catch { /* ignore */ }
  };

  const saveBotSystemPrompt = async (prompt: string) => {
    try {
      await do_request('/api/bot/system_prompt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ system_prompt: prompt }),
      });
    } catch { /* ignore */ }
  };

  const toggleReferencedFile = useCallback((filePath: string) => {
    setReferencedFilePaths(prev =>
      prev.includes(filePath)
        ? prev.filter(p => p !== filePath)
        : [...prev, filePath]
    );
  }, []);

  const handleRemoveReferencedFile = useCallback((filePath: string) => {
    setReferencedFilePaths(prev => prev.filter(p => p !== filePath));
  }, []);

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (!files) return;
    setAttachedFiles(prev => {
      const existingNames = new Set(prev.map(f => f.name));
      const newFiles = Array.from(files).filter(f => !existingNames.has(f.name));
      return [...prev, ...newFiles];
    });
    e.target.value = '';
  };

  const handleRemoveFile = (index: number) => {
    setAttachedFiles(prev => prev.filter((_, i) => i !== index));
  };

  const insertFileRefIntoPrompt = useCallback((filePath: string) => {
    const ref = `{{file: ${filePath}}}`;
    const textarea = systemPromptRef.current?.resizableTextArea?.textArea as HTMLTextAreaElement | undefined;
    if (textarea) {
      const start = textarea.selectionStart;
      const end = textarea.selectionEnd;
      const before = botSystemPrompt.slice(0, start);
      const after = botSystemPrompt.slice(end);
      const newPrompt = before + ref + after;
      setBotSystemPrompt(newPrompt);
      requestAnimationFrame(() => {
        const pos = start + ref.length;
        textarea.setSelectionRange(pos, pos);
        textarea.focus();
      });
    } else {
      setBotSystemPrompt(prev => prev + ref);
    }
  }, [botSystemPrompt]);

  const getWsUrl = (key: string) => {
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
    return `${proto}://${window.location.host}/api/bot/ws/${encodeURIComponent(key)}`;
  };

  const connectWs = useCallback((key: string) => {
    if (wsRef.current) {
      wsRef.current.onclose = null;
      wsRef.current.close();
    }
    const ws = new WebSocket(getWsUrl(key));
    wsRef.current = ws;

    ws.onmessage = (e) => {
      try {
        const event = JSON.parse(e.data);
        const id = assistantIdRef.current;
        if (event.type === 'delta') {
          setMessages(prev => prev.map(m => m.id === id ? { ...m, content: m.content + (event.content || '') } : m));
        } else if (event.type === 'progress') {
          if (event.tool_hint === true) {
            setMessages(prev => prev.map(m => {
              if (m.id !== id) return m;
              const newCalls = [...(m.tool_calls || []), { name: event.content, input: '' }];
              return { ...m, tool_calls: newCalls, activeToolIndex: newCalls.length - 1 };
            }));
          } else if (event.tool_hint === 'kng_stream') {
            setMessages(prev => prev.map(m => {
              if (m.id !== id || !m.tool_calls?.length) return m;
              const calls = [...m.tool_calls];
              calls[calls.length - 1] = { ...calls[calls.length - 1], input: calls[calls.length - 1].input + event.content };
              return { ...m, tool_calls: calls };
            }));
          } else {
            setMessages(prev => prev.map(m => m.id === id
              ? { ...m, progress: [...m.progress, { content: event.content, tool_hint: false }] }
              : m));
          }
        } else if (event.type === 'stream_end' && event.resuming) {
          const newId = Date.now().toString();
          assistantIdRef.current = newId;
          setMessages(prev => [...prev, { id: newId, role: 'assistant', content: '', progress: [] }]);
        } else if (event.type === 'compact') {
          setMessages(prev => [...prev, { id: Date.now().toString(), role: 'tool', content: event.content || 'Context auto-compacted', progress: [] }]);
        } else if (event.type === 'done') {
          setMessages(prev => prev.map(m => ({ ...m, activeToolIndex: -1 })));
          setIsRunning(false);
          loadSessions();
          messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
        }
      } catch { /* ignore */ }
    };

    ws.onclose = () => { setIsRunning(false); };
  }, []);

  const loadSessionMessages = async (key: string): Promise<Message[]> => {
    try {
      const res = await do_request(`/api/bot/sessions/${encodeURIComponent(key)}/messages`);
      const data = await res.json();
      type RawMsg = { role: string; content: string; tool_calls?: ToolCall[] };
      const msgs: Message[] = (data.messages || []).map((m: RawMsg, i: number) => ({
        id: `h_${i}`,
        role: m.role as 'user' | 'assistant' | 'tool',
        content: m.content,
        progress: [],
        tool_calls: m.tool_calls,
      }));
      setMessages(msgs);
      return msgs;
    } catch { setMessages([]); return []; }
  };

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    loadSessions();
    // eslint-disable-next-line react-hooks/set-state-in-effect
    loadSessionMessages(sessionKey);
    loadBotSystemPrompt();
    connectWs(sessionKey);
    return () => { wsRef.current?.close(); };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const switchSession = async (key: string) => {
    setSessionKey(key);
    const history = await loadSessionMessages(key);
    try {
      const res = await do_request(`/api/bot/sessions/${encodeURIComponent(key)}/status`);
      const data = await res.json();
      if (data.running) {
        const assistantId = Date.now().toString();
        assistantIdRef.current = assistantId;
        setMessages([...history, { id: assistantId, role: 'assistant', content: '', progress: [] }]);
        setIsRunning(true);
      }
    } catch { /* ignore */ }
    connectWs(key);
  };

  const deleteSession = async (key: string) => {
    await do_request(`/api/bot/sessions/${encodeURIComponent(key)}`, { method: 'DELETE' });
    if (sessionKey === key) { switchSession('sdk:default'); } else { loadSessions(); }
  };

  const clearSession = async (key: string) => {
    await do_request(`/api/bot/sessions/${encodeURIComponent(key)}/clear`, { method: 'POST' });
    if (sessionKey === key) setMessages([]);
    loadSessions();
  };

  const addSession = () => {
    const key = `sdk:${createUuid()}`;
    switchSession(key);
  };

  const sendCommand = (cmd: string) => {
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    const userMsg: Message = { id: Date.now().toString(), role: 'user', content: cmd, progress: [] };
    const assistantId = (Date.now() + 1).toString();
    assistantIdRef.current = assistantId;
    setMessages(prev => [...prev, userMsg, { id: assistantId, role: 'assistant', content: '', progress: [] }]);
    setIsRunning(true);
    wsRef.current.send(JSON.stringify({ message: cmd }));
  };

  const sendMessage = async () => {
    if (!inputValue.trim() || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    const currentAttachedFiles = [...attachedFiles];
    const fileNames = currentAttachedFiles.length > 0 ? currentAttachedFiles.map(f => f.name) : undefined;
    const refNames = referencedFilePaths.length > 0 ? referencedFilePaths.map(p => p.split('/').pop() || p) : undefined;
    const userMsg: Message = {
      id: Date.now().toString(),
      role: 'user',
      content: inputValue,
      progress: [],
      attachedFileNames: fileNames || refNames,
    };
    setMessages(prev => [...prev, userMsg]);
    if (!isRunning) {
      const assistantId = (Date.now() + 1).toString();
      assistantIdRef.current = assistantId;
      setMessages(prev => [...prev, { id: assistantId, role: 'assistant', content: '', progress: [] }]);
      setIsRunning(true);
    }
    const payload: { message: string; context_files?: string[]; media_paths?: string[] } = { message: inputValue };

    // Upload attached files first
    let uploadedPaths: string[] = [];
    if (currentAttachedFiles.length > 0) {
      try {
        const formData = new FormData();
        formData.append('session_key', sessionKey);
        for (const file of currentAttachedFiles) {
          formData.append('files', file);
        }
        const res = await do_request('/api/bot/upload', {
          method: 'POST',
          body: formData,
        });
        if (res.ok) {
          const data = await res.json();
          uploadedPaths = data.paths || [];
        } else {
          console.error('File upload failed:', res.status);
        }
      } catch (err) {
        console.error('File upload error:', err);
      }
      setAttachedFiles([]);
    }

    if (referencedFilePaths.length > 0) {
      payload.context_files = [...referencedFilePaths];
      setReferencedFilePaths([]);
    }
    if (uploadedPaths.length > 0) {
      payload.media_paths = uploadedPaths;
    }
    wsRef.current.send(JSON.stringify(payload));
    setInputValue('');
  };

  const stopMessage = () => {
    wsRef.current?.close();
    setIsRunning(false);
    connectWs(sessionKey);
  };

  const renderProgress = (progress: ProgressItem[]) => {
    if (!progress.length) return null;
    return <Collapse size="small" style={{ marginTop: 6, fontSize: 11, background: 'transparent' }}
      items={progress.map((p, i) => ({
        key: i,
        label: <span style={{ color: p.tool_hint ? '#fa8c16' : '#888', fontSize: 11 }}>{p.content}</span>,
        children: null,
      }))} />;
  };

  return (
    <div className="bot-pane-container">
      <div className="pane-header" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <span>{t('bot')}</span>
        <SettingOutlined style={{ cursor: 'pointer', fontSize: 14, color: '#666' }} onClick={() => setSystemPromptModalOpen(true)} />
      </div>
      <div style={{ padding: '8px', borderBottom: '1px solid #eee' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          <Typography.Text type="secondary" style={{ fontSize: 11, whiteSpace: 'nowrap' }}>{t('sessionKey')}</Typography.Text>
          <Select value={sessionKey} onChange={switchSession} style={{ flex: 1, minWidth: 0 }} size="small"
            dropdownStyle={{ minWidth: 300 }}
            dropdownRender={menu => (<>{menu}<div style={{ padding: '4px 8px', borderTop: '1px solid #eee' }}>
              <Button size="small" type="link" onClick={addSession} style={{ padding: 0 }}>{t('newSessionKey')}</Button>
            </div></>)}
            options={[{ value: 'sdk:default', label: 'sdk:default' },
              ...sessions.filter(s => s.key !== 'sdk:default').map(s => ({ value: s.key, label: s.key }))]} />
          <Popconfirm title={t('confirmClearSession')} onConfirm={() => clearSession(sessionKey)}>
            <Button size="small" icon={<ClearOutlined />} title={t('clearSession')} />
          </Popconfirm>
          <Popconfirm title={t('confirmDeleteSession')} onConfirm={() => deleteSession(sessionKey)}>
            <Button size="small" danger icon={<DeleteOutlined />} title={t('deleteSession')} />
          </Popconfirm>
        </div>
      </div>

      {/* Bot System Prompt Modal */}
      <Modal
        title={t('botSystemPrompt')}
        open={systemPromptModalOpen}
        onCancel={() => { saveBotSystemPrompt(botSystemPrompt); setSystemPromptModalOpen(false); }}
        onOk={() => { saveBotSystemPrompt(botSystemPrompt); setSystemPromptModalOpen(false); }}
        width={560}
        zIndex={1100}
      >
        <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 8 }}>
          <FileSelectorPopover
            open={promptFileOpen}
            onOpenChange={setPromptFileOpen}
            placement="bottomRight"
            mode="single"
            onFileSelect={insertFileRefIntoPrompt}
            trigger={
              <Button type="text" size="small" icon={<FolderOpenOutlined />} title={t('referenceFiles')} style={{ fontSize: 11 }} />
            }
          />
        </div>
        <Input.TextArea
          ref={systemPromptRef}
          value={botSystemPrompt}
          onChange={(e) => setBotSystemPrompt(e.target.value)}
          placeholder={t('enterBotSystemPrompt')}
          rows={8}
          style={{ fontSize: 12 }}
        />
      </Modal>

      <div className="bot-messages">
        {messages.length === 0 && (
          <div style={{ textAlign: 'center', padding: 20, color: '#999', fontStyle: 'italic' }}>
            {t('noMessagesStartConversation')}
          </div>
        )}
        {messages.map(msg => (
          <div key={msg.id} style={{
            maxWidth: '90%', padding: '8px 12px', borderRadius: 10, marginBottom: 8,
            alignSelf: msg.role === 'user' ? 'flex-end' : 'flex-start',
            backgroundColor: msg.role === 'user' ? '#007bff' : msg.role === 'tool' ? '#f6f6f6' : '#f1f0f0',
            color: msg.role === 'user' ? 'white' : '#333',
          }}>
            {msg.role === 'assistant' ? (
              <>
                {msg.tool_calls && (
                  <Collapse size="small" style={{ marginBottom: 4, fontSize: 11, background: 'transparent' }}
                    activeKey={msg.activeToolIndex !== undefined && msg.activeToolIndex >= 0 ? [msg.activeToolIndex] : []}
                    items={msg.tool_calls.map((tc, i) => ({
                      key: i,
                      label: <span style={{ color: '#fa8c16', fontSize: 11 }}>🔧 {tc.name}</span>,
                      children: <pre style={{ fontSize: 11, margin: 0, whiteSpace: 'pre-wrap' }}>{tc.input}</pre>,
                    }))} />
                )}
                {msg.content
                  ? <><ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.content}</ReactMarkdown>{renderProgress(msg.progress)}</>
                  : msg.progress.length ? renderProgress(msg.progress) : <span style={{ color: '#999' }}>{t('botThinking')}</span>}
              </>
            ) : msg.role === 'tool' ? (
              <Collapse size="small" style={{ fontSize: 11, background: 'transparent' }}
                items={[{ key: 0, label: <span style={{ color: '#888', fontSize: 11 }}>📋 {t('toolResult')}</span>, children: <pre style={{ fontSize: 11, margin: 0, whiteSpace: 'pre-wrap' }}>{msg.content}</pre> }]} />
            ) : (
                  <>
                    {msg.content}
                    {msg.attachedFileNames && msg.attachedFileNames.length > 0 && (
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px', marginTop: '6px' }}>
                        {msg.attachedFileNames.map((name, i) => (
                          <Tag key={i} style={{ fontSize: '10px', backgroundColor: 'rgba(255,255,255,0.2)', color: 'white', border: '1px solid rgba(255,255,255,0.3)', margin: 0 }}>
                            {name}
                          </Tag>
                        ))}
                      </div>
                    )}
                  </>
                )}          </div>
        ))}
        <div ref={messagesEndRef} />
      </div>

      <div style={{ padding: '4px 8px', borderTop: '1px solid #eee', display: 'flex', gap: 4, flexWrap: 'wrap' }}>
        {['/new', '/stop', '/status', '/dream', '/dream-log', '/dream-restore', '/help'].map(cmd => (
          <Button key={cmd} size="small" style={{ fontSize: 11 }} onClick={() => sendCommand(cmd)}>
            {cmd}
          </Button>
        ))}
      </div>

      {/* Attached files bar */}
      {attachedFiles.length > 0 && (
        <div style={{ padding: '2px 8px', borderTop: '1px solid #eee', display: 'flex', flexWrap: 'wrap', gap: 2 }}>
          {attachedFiles.map((file, index) => (
            <Tag
              key={`${file.name}-${index}`}
              closable
              onClose={() => handleRemoveFile(index)}
              color="green"
              style={{ fontSize: '11px', margin: '2px' }}
            >
              {file.name}
            </Tag>
          ))}
        </div>
      )}

      {/* Referenced file paths bar */}
      {referencedFilePaths.length > 0 && (
        <div style={{ padding: '2px 8px', borderTop: '1px solid #eee', display: 'flex', flexWrap: 'wrap', gap: 2 }}>
          {referencedFilePaths.map((filePath) => (
            <Tag
              key={filePath}
              closable
              onClose={() => handleRemoveReferencedFile(filePath)}
              color="green"
              style={{ fontSize: '11px', margin: '2px' }}
            >
              {filePath.split('/').pop()}
            </Tag>
          ))}
        </div>
      )}

      <div style={{ padding: 15, borderTop: '1px solid #eee', display: 'flex', flexDirection: 'column', gap: 8 }}>
        {/* Action buttons above input */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 4, marginBottom: 4 }}>
          {/* Hidden file input for uploads */}
          <input
            ref={fileInputRef}
            type="file"
            multiple
            style={{ display: 'none' }}
            onChange={handleFileSelect}
          />
          <FileSelectorPopover
            open={refFileOpen}
            onOpenChange={setRefFileOpen}
            placement="topLeft"
            mode="multi"
            selectedPaths={referencedFilePaths}
            onFileToggle={toggleReferencedFile}
            trigger={
              <Button
                type="text"
                size="small"
                icon={<FolderOpenOutlined />}
                disabled={isRunning}
                title={t('referenceFiles')}
                style={{ padding: '0 4px', color: referencedFilePaths.length > 0 ? '#52c41a' : '#666' }}
              />
            }
          />
          <Button
            type="text"
            size="small"
            icon={<PaperClipOutlined />}
            onClick={() => fileInputRef.current?.click()}
            disabled={isRunning}
            title={t('attachFile')}
            style={{ padding: '0 4px', color: attachedFiles.length > 0 ? '#52c41a' : '#666' }}
          />
        </div>
        <div style={{ position: 'relative' }}>
          <Input.TextArea value={inputValue} onChange={(e) => setInputValue(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); } }}
            placeholder={t('askQuestionPlaceholder')}
            style={{ resize: 'none', minHeight: 40, padding: 10, paddingRight: '56px' }} />
          <div style={{ position: 'absolute', right: '8px', bottom: '8px', zIndex: 10 }}>
            {isRunning && <Button size="small" danger onClick={stopMessage} style={{ marginBottom: 4 }}>{t('stop')}</Button>}
            {!isRunning && <Button type="default" size="small" disabled={!inputValue.trim()} onClick={sendMessage}>{t('send')}</Button>}
          </div>
        </div>
      </div>
    </div>
  );
};

export default BotPane;
