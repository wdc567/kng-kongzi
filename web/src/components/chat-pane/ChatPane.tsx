import React, { useState, useEffect, useLayoutEffect, useRef, useMemo, useCallback } from 'react';
import { Button, Input, Select, Space, Switch, Typography, Tag, Collapse, Modal, List, Popconfirm, Tooltip } from 'antd';
import { PaperClipOutlined, FolderOpenOutlined, SettingOutlined, CheckCircleOutlined, WarningOutlined, PlusOutlined, DeleteOutlined, CloseOutlined, DownOutlined } from '@ant-design/icons';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import ModalComponent from '../modal-component/ModalComponent';
import FileSelectorPopover from '../file-selector/FileSelectorPopover';
import { t } from '@/i18n';
import './ChatPane.less';
import { do_request } from '@/services/common';
import { useFileSelectionStore } from '@/stores/fileSelectionStore';
import { useChatStore } from '@/stores/chatStore';
import { useAuth } from '@/contexts/AuthContext';
import { copyTextToClipboard } from '@/utils/clipboard';

// Add CSS for spinner animation
const spinnerStyle = `
@keyframes spin {
  0% { transform: rotate(0deg); }
  100% { transform: rotate(360deg); }
}
`;

const stripGeneratedReferenceSection = (content: string): string => {
  // Verified references are rendered from the structured retrieval context.
  // Hide model-written bibliographies, including those in historical messages.
  const referenceHeading = /(?:^|\n)\s{0,3}#{1,6}\s*(?:references?|参考资料|参考文献|引用资料|引用材料)\s*[:：]?\s*(?:\n[\s\S]*)?$/i;
  return content.replace(referenceHeading, '').trimEnd();
};

const stripModelThinking = (content: string): string => {
  return content
    .replace(/<(think|thought)>[\s\S]*?<\/\1>/gi, '')
    .replace(/<(think|thought)>[\s\S]*$/gi, '')
    .replace(/<\/?(?:think|thought)>/gi, '')
    .trimStart();
};

const sanitizeAssistantContent = (content: string): string =>
  stripGeneratedReferenceSection(stripModelThinking(content));

interface MessageContext {
  entities?: Array<{
    entity_name: string;
    entity_type: string;
    description?: string;
    source_id?: string;
    file_path?: string;
  }>;
  relationships?: Array<{
    src_id: string;
    tgt_id: string;
    keywords?: string;
    description?: string;
    source_id?: string;
    file_path?: string;
  }>;
  chunks?: Array<{
    chunk_id?: string;
    id?: string;
    content?: string;
    content_with_weight?: string;
    file_path?: string;
    page_number?: number;
  }>;
  references?: Array<{
    reference_id: string;
    type?: 'local' | 'web';
    file_path?: string;
    title?: string;
    url?: string;
    snippet?: string;
    source?: string;
  }>;
}

interface ParsingProgress {
  current_file?: string;
  current_file_stage?: string;
  overall_progress?: number;
  total_files?: number;
  processed_files?: number;
  failed_files?: number;
  current_file_stage_progress?: number;
}

interface Message {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: Date;
  context?: MessageContext;
  prompt?: Array<{ role: string; content: string }>;
  attachedFileNames?: string[];
  parsingProgress?: ParsingProgress;
  analysisType?: 'decision' | 'risk'; // 标记分析类型，显示简短标签
}

interface ChatPaneProps {
  onNavigateToEntity?: (entityName: string) => void;
  onNavigateToFile?: (
    filePath: string,
    chunkId?: string,
    pageNumber?: number,
    chunkContent?: string,
  ) => void;
  previewFilePath?: string | null;
}

const ChatPane: React.FC<ChatPaneProps> = ({ onNavigateToEntity, onNavigateToFile, previewFilePath }) => {
  const { user } = useAuth();
  const [messages, setMessages] = useState<Message[]>([]);
  const [inputValue, setInputValue] = useState('');
  const [systemPrompt, setSystemPrompt] = useState('');
  const [isGenerating, setIsGenerating] = useState(false);
  const [knowledgeSource, setKnowledgeSource] = useState<'kg' | 'web' | 'both'>('kg');
  const [retrievalMode, setRetrievalMode] = useState<'semantic' | 'exact' | 'expanded'>('semantic');
  const [includeSelfAssessmentReports, setIncludeSelfAssessmentReports] = useState(false);
  const [topK, setTopK] = useState<number | null>(user?.default_top_k ?? 10);
  const [responseType, setResponseType] = useState<string>(
    user?.default_response_type || 'Multiple Paragraphs'
  );
  const [queryUserPrompt, setQueryUserPrompt] = useState('');
  const [parseModalOpen, setParseModalOpen] = useState(false);
  const [advancedModalOpen, setAdvancedModalOpen] = useState(false);
  const [parseContent, setParseContent] = useState(`${t('startingParser')}\n`);
  const [sessionListOpen, setSessionListOpen] = useState(false);
  const [expandedRefs, setExpandedRefs] = useState<Set<string>>(new Set()); // 控制每条消息的引用展开状态
  const messagesContainerRef = useRef<HTMLDivElement>(null);
  const shouldFollowMessagesRef = useRef(true);
  const userPausedFollowingRef = useRef(false);
  const frozenScrollTopRef = useRef<number | null>(null);
  const previousScrollTopRef = useRef(0);
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);
  const abortControllerRef = useRef<AbortController | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [attachedFiles, setAttachedFiles] = useState<File[]>([]);
  const { togglePath, selectedArray } = useFileSelectionStore();
  const referencedFilePaths = selectedArray();
  const [refFileOpen, setRefFileOpen] = useState(false);

  useEffect(() => {
    setTopK(user?.default_top_k ?? 10);
    setResponseType(user?.default_response_type || 'Multiple Paragraphs');
  }, [user?.default_response_type, user?.default_top_k]);
  
  // Chat store for session management
  const {
    sessions,
    currentSessionId,
    loadSessions,
    createSession,
    deleteSession,
    switchSession,
    addMessage,
    getRecentMessages,
    updateSessionTitle,
  } = useChatStore();

  // Load system prompt and sessions on component mount
  useEffect(() => {
    const loadSystemPrompt = async () => {
      try {
        const response = await do_request('/api/system_prompt');
        if (response.ok) {
          const data = await response.json();
          setSystemPrompt(data.system_prompt);
        } else {
          console.error('Failed to load system prompt:', response.statusText);
        }
      } catch (error) {
        console.error('Error loading system prompt:', error);
      }
    };

    const initChat = async () => {
      await loadSessions();
    };

    loadSystemPrompt();
    initChat();
  }, []);

  // Load messages when current session changes
  useEffect(() => {
    if (currentSessionId) {
      shouldFollowMessagesRef.current = true;
      userPausedFollowingRef.current = false;
      frozenScrollTopRef.current = null;
      setShowScrollToBottom(false);
      const loadMessages = async () => {
        const response = await do_request(`/api/chat/sessions/${currentSessionId}/messages`);
        if (response.ok) {
          const data = await response.json();
          setMessages(data.messages.map((msg: any) => ({
            id: msg.id,
            role: msg.role,
            content: msg.role === 'assistant'
              ? sanitizeAssistantContent(msg.content)
              : msg.content,
            timestamp: new Date(msg.created_at),
            context: msg.context || undefined,
            prompt: msg.prompt || undefined,
            attachedFileNames: Array.isArray(msg.file_paths)
              ? msg.file_paths.map((path: string) => path.split('/').pop() || path)
              : undefined,
            analysisType: msg.analysis_type,
          })));
        }
      };
      loadMessages();
    } else {
      setMessages([]);
    }
  }, [currentSessionId]);

  const toggleReferencedFile = useCallback((filePath: string) => {
    togglePath(filePath);
  }, [togglePath]);

  useLayoutEffect(() => {
    const container = messagesContainerRef.current;
    if (!container) return;
    if (shouldFollowMessagesRef.current) {
      container.scrollTop = container.scrollHeight;
    } else if (frozenScrollTopRef.current !== null) {
      // Streaming changes the document height on every token. Restore the exact
      // viewport chosen by the user instead of letting browser anchoring move it.
      container.scrollTop = frozenScrollTopRef.current;
    }
    previousScrollTopRef.current = container.scrollTop;
  }, [messages]);

  const scrollToBottom = () => {
    const container = messagesContainerRef.current;
    if (container) container.scrollTop = container.scrollHeight;
  };

  const handleMessagesScroll = () => {
    const container = messagesContainerRef.current;
    if (!container) return;
    const distanceFromBottom =
      container.scrollHeight - container.scrollTop - container.clientHeight;
    const movedUp = container.scrollTop < previousScrollTopRef.current - 0.5;
    previousScrollTopRef.current = container.scrollTop;
    if (movedUp) userPausedFollowingRef.current = true;
    if (userPausedFollowingRef.current) {
      const returnedToBottom = distanceFromBottom <= 2;
      shouldFollowMessagesRef.current = returnedToBottom;
      frozenScrollTopRef.current = returnedToBottom ? null : container.scrollTop;
      if (returnedToBottom) userPausedFollowingRef.current = false;
      setShowScrollToBottom(!returnedToBottom);
      return;
    }
    const isNearBottom = distanceFromBottom <= 64;
    shouldFollowMessagesRef.current = isNearBottom;
    frozenScrollTopRef.current = isNearBottom ? null : container.scrollTop;
    setShowScrollToBottom(!isNearBottom);
  };

  const pauseFollowingMessages = () => {
    const container = messagesContainerRef.current;
    if (!container) return;
    userPausedFollowingRef.current = true;
    shouldFollowMessagesRef.current = false;
    frozenScrollTopRef.current = container.scrollTop;
    setShowScrollToBottom(true);
  };

  const handleMessagesWheelCapture = (event: React.WheelEvent<HTMLDivElement>) => {
    if (event.deltaY < 0) pauseFollowingMessages();
  };

  const handleMessagesKeyDownCapture = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (['ArrowUp', 'PageUp', 'Home'].includes(event.key)) pauseFollowingMessages();
  };

  const resumeFollowingMessages = () => {
    shouldFollowMessagesRef.current = true;
    userPausedFollowingRef.current = false;
    frozenScrollTopRef.current = null;
    setShowScrollToBottom(false);
    scrollToBottom();
  };

  const handleSendMessage = async () => {
    if (!inputValue.trim() || isGenerating) {
      return;
    }

    // A newly submitted question starts a fresh response, so return to the
    // bottom and follow it until the user deliberately scrolls upward.
    shouldFollowMessagesRef.current = true;
    userPausedFollowingRef.current = false;
    frozenScrollTopRef.current = null;
    setShowScrollToBottom(false);

    const sessionId: string = currentSessionId || '';

    if (!sessionId) {
      console.error('No session available. Please create a session first.');
      return;
    }

    const hasFiles = attachedFiles.length > 0;
    const hasRefPaths = referencedFilePaths.length > 0;
    const useCompletions = hasFiles; // Only use multipart when there are uploaded files
    const fileNames = hasFiles ? attachedFiles.map(f => f.name) : undefined;
    const refNames = hasRefPaths ? referencedFilePaths.map(p => p.split('/').pop() || p) : undefined;

    const userMessage: Message = {
      id: Date.now().toString(),
      role: 'user',
      content: inputValue,
      timestamp: new Date(),
      attachedFileNames: fileNames || refNames,
    };

    // Save user message to database
    await addMessage(sessionId, {
      role: 'user',
      content: inputValue,
      file_paths: hasRefPaths ? referencedFilePaths : undefined,
    });

    // Auto-update session title on first user message
    const isFirstUserMessage = messages.filter(m => m.role === 'user').length === 0;
    if (isFirstUserMessage) {
      const newTitle = inputValue.slice(0, 20);
      await updateSessionTitle(sessionId, newTitle);
    }

    // Add user message
    setMessages(prev => [...prev, userMessage]);
    setInputValue('');

    // Capture current values before clearing
    const currentFilePaths = [...referencedFilePaths];
    const currentAttachedFiles = [...attachedFiles];

    // Only clear uploaded files (not file selection from store)
    setAttachedFiles([]);

    // Prepare assistant message container
    const assistantMessageId = (Date.now() + 1).toString();
    const initialAssistantMessage: Message = {
      id: assistantMessageId,
      role: 'assistant',
      content: '',
      timestamp: new Date(),
    };

    setMessages(prev => [...prev, initialAssistantMessage]);
    setIsGenerating(true);

    // Prepare messages for API call with context memory
    const apiMessages: Array<{ role: string; content: string }> = [];
    if (systemPrompt) {
      apiMessages.push({ role: 'system', content: systemPrompt });
    }
    
    // Get recent messages for context memory (includes the just-saved user message)
    const recentMessages = await getRecentMessages(sessionId, 10);
    for (const msg of recentMessages) {
      apiMessages.push({
        role: msg.role,
        content: msg.role === 'assistant'
          ? sanitizeAssistantContent(msg.content)
          : msg.content,
      });
    }

    // Create abort controller for this request
    const abortController = new AbortController();
    abortControllerRef.current = abortController;

    // Generate a fake chat_id as suggested
    const fakeChatId = `chat_${Date.now()}`;
    let assistantContext: MessageContext | undefined;

    try {
      let response: Response;

      if (useCompletions) {
        // Use /completions endpoint with multipart/form-data (only for uploaded files)
        const formData = new FormData();
        formData.append('data', JSON.stringify({
          messages: apiMessages,
          stream: true,
          model: 'kng',
          file_paths: hasRefPaths ? currentFilePaths : undefined,
          retrieval_mode: retrievalMode,
          include_self_assessment_reports: includeSelfAssessmentReports,
          top_k: topK ?? undefined,
          chunk_top_k: topK ?? undefined,
        }));
        for (const file of currentAttachedFiles) {
          formData.append('files', file);
        }

        response = await do_request(`/api/v1/chats_openai/${fakeChatId}/completions`, {
          method: 'POST',
          body: formData,
          signal: abortController.signal,
        });
      } else {
        // Use /chat/completions endpoint (standard path, also supports file_paths)
        const chatBody: Record<string, unknown> = {
          stream: true,
          messages: apiMessages,
          knowledge_source: knowledgeSource,
          mode: retrievalMode === 'exact' ? 'hybrid' : 'naive',
          retrieval_mode: retrievalMode,
          file_paths: hasRefPaths ? currentFilePaths : undefined,
          include_self_assessment_reports: includeSelfAssessmentReports,
        };
        if (topK !== null) {
          chatBody.top_k = topK;
          chatBody.chunk_top_k = topK;
        }
        if (responseType !== 'Multiple Paragraphs') chatBody.response_type = responseType;
        if (queryUserPrompt.trim()) chatBody.user_prompt = queryUserPrompt.trim();
        response = await do_request(`/api/v1/chats_openai/${fakeChatId}/chat/completions`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
          },
          body: JSON.stringify(chatBody),
          signal: abortController.signal,
        });
      }

      if (!response.ok) {
        // Handle HTTP error responses (e.g., 409 scan in progress)
        let errorDetail = t('errorCommunicatingWithServer');
        if (response.status === 409) {
          errorDetail = t('scanInProgressWait');
        } else {
          try {
            const errorData = await response.json();
            errorDetail = errorData.detail || errorDetail;
          } catch { /* ignore parse error */ }
        }
        setMessages(prev =>
          prev.map(msg =>
            msg.id === assistantMessageId
              ? { ...msg, content: `⚠️ ${errorDetail}` }
              : msg
          )
        );
        setIsGenerating(false);
        abortControllerRef.current = null;
        return;
      }

      if (!response.body) {
        throw new Error('ReadableStream not supported');
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let assistantText = '';

      // Update the assistant message to remove "Thinking..."
      setMessages(prev =>
        prev.map(msg =>
          msg.id === assistantMessageId
            ? { ...msg, content: '' }
            : msg
        )
      );

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        const chunk = decoder.decode(value, { stream: true });
        const lines = chunk.split('\n');

        for (const line of lines) {
          if (line.startsWith('data: ')) {
            const dataStr = line.slice(6);
            if (dataStr.trim() === '[DONE]') continue;

            // Handle error events from server
            if (dataStr.startsWith('[ERROR] ')) {
              const errorMsg = dataStr.slice(8);
              setMessages(prev =>
                prev.map(msg =>
                  msg.id === assistantMessageId
                    ? { ...msg, content: `⚠️ ${errorMsg}` }
                    : msg
                )
              );
              assistantText = `⚠️ ${errorMsg}`;
              continue;
            }

            try {
              const data = JSON.parse(dataStr);

              if (data.context) {
                // Capture context data sent from backend
                assistantContext = data.context;
                setMessages(prev =>
                  prev.map(msg =>
                    msg.id === assistantMessageId
                      ? { ...msg, context: data.context }
                      : msg
                  )
                );
                continue;
              }

              if (data.progress) {
                // Update parsing progress in the assistant message
                setMessages(prev =>
                  prev.map(msg =>
                    msg.id === assistantMessageId
                      ? { ...msg, parsingProgress: data.progress }
                      : msg
                  )
                );
                continue;
              }

              if (data.choices && data.choices[0].delta && data.choices[0].delta.content) {
                const content = data.choices[0].delta.content;
                assistantText += content;
                const visibleAssistantText = sanitizeAssistantContent(assistantText);

                // Update the assistant message content
                setMessages(prev =>
                  prev.map(msg =>
                    msg.id === assistantMessageId
                      ? { ...msg, content: visibleAssistantText }
                      : msg
                  )
                );
              }
            } catch (_e) { // eslint-disable-line @typescript-eslint/no-unused-vars
              // Ignore parse errors for partial chunks
            }
          }
        }
      }

      assistantText = sanitizeAssistantContent(assistantText);

      // Generation complete
      setMessages(prev =>
        prev.map(msg =>
          msg.id === assistantMessageId
            ? { ...msg, content: assistantText, prompt: apiMessages, parsingProgress: undefined }
            : msg
        )
      );
      
      // Save assistant message to database
      if (sessionId && assistantText) {
        await addMessage(sessionId, {
          role: 'assistant',
          content: assistantText,
          context: assistantContext,
          prompt: apiMessages,
        });
      }
    } catch (error: unknown) {
      if (error instanceof Error && error.name === 'AbortError') {
        setMessages(prev =>
          prev.map(msg =>
            msg.id === assistantMessageId
              ? { ...msg, content: msg.content + `\n[${t('stoppedByUser')}]` }
              : msg
          )
        );
      } else {
        setMessages(prev =>
          prev.map(msg =>
            msg.id === assistantMessageId
              ? { ...msg, content: t('errorCommunicatingWithServer') }
              : msg
          )
        );
        console.error('Error:', error);
      }
    } finally {
      setIsGenerating(false);
      abortControllerRef.current = null;
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSendMessage();
    }
  };

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (!files) return;
    setAttachedFiles(prev => {
      const existingNames = new Set(prev.map(f => f.name));
      const newFiles = Array.from(files).filter(f => !existingNames.has(f.name));
      return [...prev, ...newFiles];
    });
    // Reset input so the same file can be re-selected
    e.target.value = '';
  };

  const handleRemoveFile = (index: number) => {
    setAttachedFiles(prev => prev.filter((_, i) => i !== index));
  };

  const handleStopGeneration = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      setIsGenerating(false);
    }
  };

  const handleDecisionSupport = async () => {
    const analysisFilePaths = referencedFilePaths.length > 0
      ? [referencedFilePaths[0]]
      : (previewFilePath ? [previewFilePath] : []);
    if (analysisFilePaths.length === 0) {
      alert('请先在对话窗口或预览窗口中选择要分析的材料');
      return;
    }

    await sendAnalysisRequest('决策辅助', analysisFilePaths, 'decision');
  };

  const handleRiskWarning = async () => {
    const analysisFilePaths = referencedFilePaths.length > 0
      ? [referencedFilePaths[0]]
      : (previewFilePath ? [previewFilePath] : []);
    if (analysisFilePaths.length === 0) {
      alert('请先在对话窗口或预览窗口中选择要分析的材料');
      return;
    }

    await sendAnalysisRequest('风险预警', analysisFilePaths, 'risk');
  };

  const sendAnalysisRequest = async (prompt: string, filePaths: string[], analysisType: 'decision' | 'risk') => {
    if (isGenerating) return;

    const sessionId: string = currentSessionId || '';

    if (!sessionId) {
      console.error('No session available. Please create a session first.');
      return;
    }

    const userMessage: Message = {
      id: Date.now().toString(),
      role: 'user',
      content: prompt,
      timestamp: new Date(),
      analysisType: analysisType,
    };

    // Save user message to database
    await addMessage(sessionId, {
      role: 'user',
      content: prompt,
      is_analysis: true,
      analysis_type: analysisType,
    });

    setMessages(prev => [...prev, userMessage]);

    const assistantMessageId = (Date.now() + 1).toString();
    const initialAssistantMessage: Message = {
      id: assistantMessageId,
      role: 'assistant',
      content: '',
      timestamp: new Date(),
    };

    setMessages(prev => [...prev, initialAssistantMessage]);
    setIsGenerating(true);

    const apiMessages: Array<{ role: string; content: string }> = [];
    if (systemPrompt) {
      apiMessages.push({ role: 'system', content: systemPrompt });
    }
    
    // Get recent messages for context memory (includes the just-saved user message)
    const recentMessages = await getRecentMessages(sessionId, 10);
    for (const msg of recentMessages) {
      apiMessages.push({
        role: msg.role,
        content: msg.role === 'assistant'
          ? sanitizeAssistantContent(msg.content)
          : msg.content,
      });
    }

    const abortController = new AbortController();
    abortControllerRef.current = abortController;

    const fakeChatId = `chat_${Date.now()}`;
    let assistantContext: MessageContext | undefined;
    let assistantPrompt = apiMessages;

    try {
      const chatBody: Record<string, unknown> = {
        stream: true,
        messages: apiMessages,
        knowledge_source: knowledgeSource,
        mode: 'hybrid',
        file_paths: filePaths.length > 0 ? filePaths : undefined,
        analysis_type: analysisType,
        use_all_file_chunks: true,
        include_self_assessment_reports: includeSelfAssessmentReports,
      };
      if (topK !== null) {
        chatBody.top_k = topK;
        chatBody.chunk_top_k = topK;
      }
      if (responseType !== 'Multiple Paragraphs') chatBody.response_type = responseType;

      const response = await do_request(`/api/v1/chats_openai/${fakeChatId}/chat/completions`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(chatBody),
        signal: abortController.signal,
      });

      if (!response.ok) {
        let errorDetail = t('errorCommunicatingWithServer');
        if (response.status === 409) {
          errorDetail = t('scanInProgressWait');
        } else {
          try {
            const errorData = await response.json();
            errorDetail = errorData.detail || errorDetail;
          } catch { /* ignore parse error */ }
        }
        setMessages(prev =>
          prev.map(msg =>
            msg.id === assistantMessageId
              ? { ...msg, content: `⚠️ ${errorDetail}` }
              : msg
          )
        );
        setIsGenerating(false);
        abortControllerRef.current = null;
        return;
      }

      if (!response.body) {
        throw new Error('ReadableStream not supported');
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let assistantText = '';

      setMessages(prev =>
        prev.map(msg =>
          msg.id === assistantMessageId
            ? { ...msg, content: '' }
            : msg
        )
      );

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        const chunk = decoder.decode(value, { stream: true });
        const lines = chunk.split('\n');

        for (const line of lines) {
          if (line.startsWith('data: ')) {
            const dataStr = line.slice(6);
            if (dataStr.trim() === '[DONE]') continue;

            if (dataStr.startsWith('[ERROR] ')) {
              const errorMsg = dataStr.slice(8);
              setMessages(prev =>
                prev.map(msg =>
                  msg.id === assistantMessageId
                    ? { ...msg, content: `⚠️ ${errorMsg}` }
                    : msg
                )
              );
              assistantText = `⚠️ ${errorMsg}`;
              continue;
            }

            try {
              const data = JSON.parse(dataStr);

              if (data.context) {
                assistantContext = data.context;
                setMessages(prev =>
                  prev.map(msg =>
                    msg.id === assistantMessageId
                      ? { ...msg, context: data.context }
                      : msg
                  )
                );
              }

              if (data.prompt) {
                assistantPrompt = data.prompt;
                setMessages(prev =>
                  prev.map(msg =>
                    msg.id === assistantMessageId
                      ? { ...msg, prompt: data.prompt }
                      : msg
                  )
                );
              }

              if (data.choices && data.choices.length > 0) {
                const choice = data.choices[0];
                if (choice.delta && choice.delta.content) {
                  assistantText += choice.delta.content;
                  const visibleAssistantText = sanitizeAssistantContent(assistantText);
                  setMessages(prev =>
                    prev.map(msg =>
                      msg.id === assistantMessageId
                        ? { ...msg, content: visibleAssistantText }
                        : msg
                    )
                  );
                }
              }
            } catch (e) {
              console.error('Error parsing SSE data:', e);
            }
          }
        }
      }

      assistantText = sanitizeAssistantContent(assistantText);
      setMessages(prev =>
        prev.map(msg =>
          msg.id === assistantMessageId
            ? { ...msg, content: assistantText }
            : msg
        )
      );

      // Save assistant message to database
      if (sessionId && assistantText) {
        await addMessage(sessionId, {
          role: 'assistant',
          content: assistantText,
          context: assistantContext,
          prompt: assistantPrompt,
          is_analysis: true,
          analysis_type: analysisType,
        });
      }

      setIsGenerating(false);
      abortControllerRef.current = null;
    } catch (error) {
      if (error instanceof Error && error.name === 'AbortError') {
        setMessages(prev =>
          prev.map(msg =>
            msg.id === assistantMessageId
              ? { ...msg, content: msg.content + '\n\n[已停止生成]' }
              : msg
          )
        );
      } else {
        console.error('Error sending analysis request:', error);
        setMessages(prev =>
          prev.map(msg =>
            msg.id === assistantMessageId
              ? { ...msg, content: `⚠️ ${t('errorCommunicatingWithServer')}` }
              : msg
          )
        );
      }
      setIsGenerating(false);
      abortControllerRef.current = null;
    }
  };


  const handleCopyMessage = useCallback((content: string) => {
    void copyTextToClipboard(content).catch((error) => {
      console.error('Failed to copy message:', error);
    });
  }, []);

  const handleRegenerateMessage = (originalContent: string) => {
    setInputValue(originalContent);
  };

  const handleShowContext = (message: Message) => {
    if (!message.context && !messages.some(msg => msg.id === message.id)) {
      alert(t('noContextDataAvailable'));
      return;
    }

    let content = "";
    if (message.context) {
      content += `=== ${t('retrievedContext')} ===\n`;

      // Entities
      if (message.context.entities && message.context.entities.length > 0) {
        content += `\n[${t('entities')}: ${message.context.entities.length}]\n`;
        message.context.entities.forEach((entity) => {
          content += `- ${entity.entity_name} (${entity.entity_type}): ${entity.description ? entity.description.substring(0, 50) + '...' : ''}\n`;
        });
      }

      // Relationships
      if (message.context.relationships && message.context.relationships.length > 0) {
        content += `\n[${t('relationships')}: ${message.context.relationships.length}]\n`;
        message.context.relationships.forEach((relationship) => {
          content += `- ${relationship.src_id} -> ${relationship.tgt_id} (${relationship.keywords || ''})\n`;
        });
      }

      // Pretty print context chunks
      if (message.context.chunks) {
        content += `\n[${t('chunks')}: ${message.context.chunks.length}]\n`;
        message.context.chunks.forEach((chunk, i) => {
          const chunkId = chunk.chunk_id || chunk.id || t('unknownId');
          const chunkContent = chunk.content || chunk.content_with_weight || t('noContent');
          content += `\n[${t('chunk')} ${i + 1}] (${t('id')}: ${chunkId.substring(0, 8)}...)\n`;
          content += `${t('file')}: ${chunk.file_path || t('unknown')}\n`;
          content += `${chunkContent}\n`;
          content += "-".repeat(40) + "\n";
        });
      } else {
        // Fallback if structured data is missing but context exists
        if (!message.context.entities && !message.context.relationships) {
          content += JSON.stringify(message.context, null, 2) + "\n";
        }
      }
      content += "\n";
    }

    // Get all messages up to the current message (the one with the lightbulb clicked)
    const currentMessageIndex = messages.findIndex(msg => msg.id === message.id);
    if (currentMessageIndex !== -1) {
      const messagesUpToCurrent = messages.slice(0, currentMessageIndex + 1);

      // Format conversation history
      content += `=== ${t('conversationHistoryPrompt')} ===\n`;
      const conversationHistory = messagesUpToCurrent.map(msg => ({
        role: msg.role,
        content: msg.content
      }));
      content += JSON.stringify(conversationHistory, null, 2);
    }

    setParseContent(content);
    setParseModalOpen(true);
  };

  const handleCopyConversationHistory = () => {
    // Extract only the conversation history part from the full content
    const conversationHistoryStart = parseContent.indexOf(`=== ${t('conversationHistoryPrompt')} ===`);
    if (conversationHistoryStart !== -1) {
      const conversationHistoryContent = parseContent.substring(conversationHistoryStart);
      copyTextToClipboard(conversationHistoryContent).then(() => {
        alert(t('conversationHistoryCopied'));
      }).catch(err => {
        console.error('Failed to copy conversation history: ', err);
        alert(t('failedCopyConversationHistory'));
      });
    } else {
      alert(t('noConversationHistoryToCopy'));
    }
  };

  const handleDeleteMessage = async (messageId: string) => {
    // Delete from database first
    if (currentSessionId) {
      try {
        const response = await do_request(`/api/chat/sessions/${currentSessionId}/messages/${messageId}`, {
          method: 'DELETE',
        });
        if (!response.ok) {
          console.error('Failed to delete message from database');
        }
      } catch (error) {
        console.error('Error deleting message:', error);
      }
    }
    // Remove from UI
    setMessages(prev => prev.filter(msg => msg.id !== messageId));
  };

  // Memoized message component to prevent unnecessary re-renders
  const MessageItem = useMemo(() => {
    const MessageItemComponent = ({ message }: { message: Message }) => {
      const renderedContent = useMemo(() => {
        if (message.role === 'assistant') {
          if (message.content) {
            return (
              <ReactMarkdown
                remarkPlugins={[remarkGfm]}
                components={{
                  code: (({ className, children, ...props }: { className?: string; children?: React.ReactNode; [key: string]: unknown }) => {
                    const match = /language-(\w+)/.exec(className || '');
                    const inlineCode = !match;
                    if (!inlineCode) {
                      return (
                        <pre className={className} {...props}>
                          <code>{children}</code>
                        </pre>
                      );
                    } else {
                      return (
                        <code className={className} {...props}>{children}</code>
                      );
                    }
                  }) as any
                }}
              >
                {message.content}
              </ReactMarkdown>
            );
          } else if (isGenerating && message.parsingProgress) {
            // Show parsing progress when scanning files before LLM response
            const p = message.parsingProgress;
            const stageLabels: Record<string, string> = {
              parsing: t('parsing'),
              text_insert: t('textInsert'),
              multimodal: t('multimodal'),
              entity_extraction: t('entityExtraction'),
              entity_merge: t('entityMerge'),
              relation_merge: t('relationMerge'),
              completed: t('completed'),
            };
            const stageLabel = p.current_file_stage ? (stageLabels[p.current_file_stage] || p.current_file_stage) : '';
            const progressPct = p.overall_progress != null ? Math.round(p.overall_progress) : null;
            return (
              <div style={{ fontSize: 12 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                  <div style={{
                    width: '12px', height: '12px', borderRadius: '50%',
                    border: '2px solid #ccc', borderTop: '2px solid #1890ff',
                    animation: 'spin 1s linear infinite',
                  }}></div>
                  <span style={{ color: '#666' }}>{t('parsing')}</span>
                </div>
                {progressPct != null && (
                  <div style={{
                    height: 4, backgroundColor: '#e8e8e8', borderRadius: 2,
                    overflow: 'hidden', marginBottom: 4,
                  }}>
                    <div style={{
                      height: '100%', backgroundColor: '#1890ff', borderRadius: 2,
                      width: `${Math.min(progressPct, 100)}%`,
                      transition: 'width 0.3s ease',
                    }}></div>
                  </div>
                )}
                {p.current_file && (
                  <div style={{ color: '#888', fontSize: 11, marginBottom: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    📄 {p.current_file.split('/').pop()}
                  </div>
                )}
                {stageLabel && (
                  <div style={{ color: '#999', fontSize: 11 }}>{stageLabel}{p.current_file_stage_progress != null ? ` ${Math.round(p.current_file_stage_progress)}%` : ''}</div>
                )}
              </div>
            );
          } else if (isGenerating) {
            // Show spinner animation when content is empty during generation
            return (
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', minHeight: '20px' }}>
                <div style={{
                  width: '12px',
                  height: '12px',
                  borderRadius: '50%',
                  border: '2px solid #ccc',
                  borderTop: '2px solid #007bff',
                  animation: 'spin 1s linear infinite',
                  marginRight: '8px'
                }}></div>
                <span>{t('thinking')}</span>
              </div>
            );
          } else {
            // Empty message after generation ended (error case)
            return <span style={{ color: '#999', fontStyle: 'italic' }}>{t('noContent')}</span>;
          }
        } else {
          return message.content;
        }
      }, [message.content, message.role, isGenerating, message.parsingProgress]);

      // Build inline reference sections
      const hasContext = message.context && (
        (message.context.entities && message.context.entities.length > 0) ||
        (message.context.relationships && message.context.relationships.length > 0) ||
        (message.context.chunks && message.context.chunks.length > 0)
      );

      const hasReferences = message.context?.references && message.context.references.length > 0;

      const referencesSection = hasReferences ? (
        <div style={{ marginTop: '8px', fontSize: '11px' }}>
          <div style={{ fontWeight: 600, marginBottom: '4px', color: '#333' }}>{t('references')} ({message.context!.references!.length})</div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            {message.context!.references!.map((ref, i) => {
              const isWebReference = ref.type === 'web';
              const hasSafeWebUrl = /^https?:\/\//i.test(ref.url || '');
              const filePath = ref.file_path || '';
              const fileName = ref.title || filePath.split('/').pop() || filePath;
              const normalizedPath = filePath.startsWith('/') ? filePath : '/' + filePath;
              const accentColor = isWebReference ? '#1677ff' : '#52c41a';
              return (
                <div
                  key={`${ref.type || 'local'}-${ref.reference_id}-${i}`}
                  style={{
                    padding: '4px 8px',
                    backgroundColor: isWebReference ? '#e6f4ff' : '#f6ffed',
                    borderRadius: '4px',
                    borderLeft: `3px solid ${accentColor}`,
                  }}
                >
                  {isWebReference ? (
                    <>
                      {hasSafeWebUrl ? (
                        <a
                          href={ref.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          style={{ color: accentColor, fontWeight: 500 }}
                        >
                          🌐 [{ref.reference_id}] {fileName || ref.url}
                        </a>
                      ) : (
                        <div style={{ color: accentColor, fontWeight: 500 }}>
                          🌐 [{ref.reference_id}] {fileName || t('web')}
                        </div>
                      )}
                      {(ref.source || ref.snippet) && (
                        <div style={{ marginTop: 2, color: '#666' }}>
                          {ref.source && <span>{ref.source}</span>}
                          {ref.source && ref.snippet && <span> · </span>}
                          {ref.snippet && (
                            <span>
                              {ref.snippet.length > 180
                                ? `${ref.snippet.slice(0, 180)}…`
                                : ref.snippet}
                            </span>
                          )}
                        </div>
                      )}
                    </>
                  ) : (
                    <div
                      style={{ color: accentColor, cursor: 'pointer', fontWeight: 500 }}
                      onClick={() => filePath && onNavigateToFile?.(normalizedPath)}
                    >
                      📄 [{ref.reference_id}] {fileName}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      ) : null;

      const contextSection = hasContext ? (
        <Collapse
          size="small"
          activeKey={expandedRefs.has(message.id) ? ['refs'] : []}
          onChange={() => {
            setExpandedRefs(prev => {
              const newSet = new Set(prev);
              if (newSet.has(message.id)) {
                newSet.delete(message.id);
              } else {
                newSet.add(message.id);
              }
              return newSet;
            });
          }}
          style={{ marginTop: '8px', border: 'none' }}
          items={[{
            key: 'refs',
            label: <span style={{ fontSize: '11px', color: '#1890ff' }}> {t('references')} ({(message.context?.entities?.length || 0) + (message.context?.chunks?.length || 0)})</span>,
            children: (
              <div style={{ fontSize: '11px' }}>
                {/* Chunks */}
                {message.context!.chunks && message.context!.chunks.length > 0 && (
                  <div>
                    <div style={{ fontWeight: 600, marginBottom: '4px', color: '#333' }}>{t('chunks')} ({message.context!.chunks.length})</div>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                      {message.context!.chunks.map((chunk, i) => {
                        const preview = (chunk.content || chunk.content_with_weight || '').substring(0, 120);
                        return (
                          <div
                            key={i}
                            style={{
                              padding: '6px 8px',
                              backgroundColor: '#f5f5f5',
                              borderRadius: '4px',
                              borderLeft: '3px solid #1890ff',
                            }}
                          >
                            {chunk.file_path && (
                              <div
                                style={{ color: '#1890ff', cursor: 'pointer', fontWeight: 500, marginBottom: '2px' }}
                                 onClick={() => {
                                   const normalizedPath = chunk.file_path!.startsWith('/') ? chunk.file_path! : '/' + chunk.file_path!;
                                   const pageNumber = chunk.page_number;
                                   const chunkContent = chunk.content || chunk.content_with_weight || '';
                                   onNavigateToFile?.(normalizedPath, chunk.chunk_id, pageNumber, chunkContent);
                                 }}
                              >
                                📄 {chunk.file_path}
                                {chunk.page_number != null && chunk.page_number > 0 && (
                                  <span style={{ fontSize: '10px', color: '#999', marginLeft: '4px' }}>
                                    (P{chunk.page_number})
                                  </span>
                                )}
                              </div>
                            )}
                            <div style={{ color: '#666', lineHeight: 1.4 }}>{preview}{preview.length >= 120 ? '...' : ''}</div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
                {/* Entities */}
                {message.context!.entities && message.context!.entities.length > 0 && (
                  <div style={{ marginBottom: '6px' }}>
                    <div style={{ fontWeight: 600, marginBottom: '4px', color: '#333' }}>{t('entities')} ({message.context!.entities.length})</div>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                      {message.context!.entities.map((entity, i) => (
                        <Tag
                          key={i}
                          color="blue"
                          style={{ cursor: 'pointer', fontSize: '10px', margin: 0 }}
                          onClick={() => onNavigateToEntity?.(entity.entity_name)}
                        >
                          {entity.entity_name}
                          <span style={{ opacity: 0.6, marginLeft: '2px' }}>({entity.entity_type})</span>
                        </Tag>
                      ))}
                    </div>
                  </div>
                )}
                {/* Relationships */}
                {message.context!.relationships && message.context!.relationships.length > 0 && (
                  <div style={{ marginBottom: '6px' }}>
                    <div style={{ fontWeight: 600, marginBottom: '4px', color: '#333' }}>{t('relationships')} ({message.context!.relationships.length})</div>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px' }}>
                      {message.context!.relationships.map((rel, i) => (
                        <Tag
                          key={i}
                          color="purple"
                          style={{ cursor: 'pointer', fontSize: '10px', margin: 0 }}
                          onClick={() => onNavigateToEntity?.(rel.src_id)}
                        >
                          {rel.src_id} → {rel.tgt_id}
                        </Tag>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ),
          }]}
        />
      ) : null;

      // 分析消息只显示简短标签，不显示完整提示词
      if (message.role === 'user' && message.analysisType) {
        const label = message.analysisType === 'decision' ? '决策辅助' : '风险预警';
        return (
          <div
            className={`message ${message.role}-message`}
            style={{
              maxWidth: '80%',
              padding: '8px 12px',
              borderRadius: '10px',
              lineHeight: 1.4,
              alignSelf: 'flex-end',
              backgroundColor: '#007bff',
              color: 'white',
              borderBottomRightRadius: '2px',
              marginBottom: '10px',
              fontSize: '13px',
            }}
          >
            {label}
          </div>
        );
      }

      return (
        <div
          className={`message ${message.role}-message`}
          style={{
            maxWidth: '80%',
            padding: '10px 15px',
            borderRadius: '10px',
            lineHeight: 1.4,
            wordWrap: 'break-word',
            overflowWrap: 'break-word',
            alignSelf: message.role === 'user' ? 'flex-end' : 'flex-start',
            backgroundColor: message.role === 'user' ? '#007bff' : '#f1f0f0',
            color: message.role === 'user' ? 'white' : '#333',
            borderBottomRightRadius: message.role === 'user' ? '2px' : '10px',
            borderBottomLeftRadius: message.role === 'user' ? '10px' : '2px',
            marginBottom: '10px',
          }}
        >
          {renderedContent}
          {message.role === 'user' && message.attachedFileNames && message.attachedFileNames.length > 0 && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px', marginTop: '6px' }}>
              {message.attachedFileNames.map((name, i) => (
                <Tag key={i} style={{ fontSize: '10px', backgroundColor: 'rgba(255,255,255,0.2)', color: 'white', border: '1px solid rgba(255,255,255,0.3)', margin: 0 }}>
                  {name}
                </Tag>
              ))}
            </div>
          )}
          {referencesSection}
          {contextSection}

          {/* Message controls */}
          <div
            className="message-controls"
            style={{
              marginTop: '10px',
              display: 'flex',
              gap: '5px'
            }}
          >
            <Button
              size="small"
              onClick={() => handleCopyMessage(message.content)}
              style={{ padding: '2px 5px', fontSize: '10px' }}
            >
              {t('copy')}
            </Button>
            {message.role === 'user' && (
              <Button
                size="small"
                onClick={() => handleRegenerateMessage(message.content)}
                style={{ padding: '2px 5px', fontSize: '10px' }}
              >
                {t('regenerate')}
              </Button>
            )}
            {message.prompt && (
              <Button
                size="small"
                onClick={() => handleShowContext(message)}
                title={t('showPromptAndContext')}
                style={{ padding: '2px 5px', fontSize: '10px' }}
              >
                💡
              </Button>
            )}
            <Button
              size="small"
              onClick={() => handleDeleteMessage(message.id)}
              title={t('deleteMessage')}
              style={{ padding: '2px 5px', fontSize: '10px', marginLeft: 'auto' }}
              danger
            >
              🗑️
            </Button>
          </div>
        </div>
      );
    };
    return MessageItemComponent;
  }, [handleCopyMessage, handleRegenerateMessage, handleShowContext, handleDeleteMessage, onNavigateToEntity, onNavigateToFile]);

  return (
    <div className="chat-pane-container">
      <style>{spinnerStyle}</style>
      <div className="pane-header">
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <Button
            type="text"
            size="small"
            icon={<PlusOutlined />}
            onClick={async () => {
              await createSession('新对话');
            }}
            title="新建对话"
          />
          <Button
            type="text"
            size="small"
            onClick={() => setSessionListOpen(true)}
            title="会话列表"
          >
            {sessions.find(s => s.id === currentSessionId)?.title || '对话'}
          </Button>
        </div>
        <SettingOutlined style={{ cursor: 'pointer', fontSize: 14, color: '#666' }} onClick={() => setAdvancedModalOpen(true)} />
      </div>

      {/* Session List Modal */}
      <Modal
        title="会话列表"
        open={sessionListOpen}
        onCancel={() => setSessionListOpen(false)}
        footer={null}
        width={400}
      >
        <List
          dataSource={sessions}
          renderItem={(session) => (
            <List.Item
              actions={[
                <Popconfirm
                  key="delete"
                  title="确定删除这个会话吗？"
                  onConfirm={async () => {
                    await deleteSession(session.id);
                  }}
                >
                  <Button type="text" danger icon={<DeleteOutlined />} size="small" />
                </Popconfirm>,
              ]}
              onClick={async () => {
                await switchSession(session.id);
                setSessionListOpen(false);
              }}
              style={{
                cursor: 'pointer',
                backgroundColor: session.id === currentSessionId ? '#f0f5ff' : undefined,
              }}
            >
              <List.Item.Meta
                title={session.title}
                description={new Date(session.updated_at).toLocaleString()}
              />
            </List.Item>
          )}
        />
      </Modal>

      {/* Advanced Options Modal */}
      <Modal
        title={t('advancedOptions')}
        open={advancedModalOpen}
        onCancel={() => setAdvancedModalOpen(false)}
        onOk={() => setAdvancedModalOpen(false)}
        width={520}
        zIndex={1100}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div>
            <Typography.Text style={{ fontSize: 12, color: '#888', marginBottom: 4, display: 'block' }}>{t('systemPrompt')}</Typography.Text>
            <Input.TextArea
              placeholder={t('enterSystemPromptHere')}
              value={systemPrompt}
              onChange={(e) => setSystemPrompt(e.target.value)}
              rows={3}
              style={{ fontSize: 12 }}
            />
          </div>
          <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <Typography.Text style={{ fontSize: 12, color: '#888' }}>{t('topK')}</Typography.Text>
              <Input
                size="small"
                type="number"
                min={1}
                max={100}
                placeholder={t('default')}
                value={topK ?? ''}
                onChange={(e) => setTopK(e.target.value ? parseInt(e.target.value) : null)}
                style={{ width: 80, fontSize: 12 }}
              />
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <Typography.Text style={{ fontSize: 12, color: '#888' }}>{t('responseType')}</Typography.Text>
              <Select
                size="small"
                value={responseType}
                onChange={setResponseType}
                options={[
                  { value: 'Multiple Paragraphs', label: t('multipleParagraphs') },
                  { value: 'Single Paragraph', label: t('singleParagraph') },
                  { value: 'Bullet Points', label: t('bulletPoints') },
                ]}
                style={{ width: 150, fontSize: 12 }}
              />
            </div>
          </div>
          <div>
            <Typography.Text style={{ fontSize: 12, color: '#888', marginBottom: 4, display: 'block' }}>{t('userPrompt')}</Typography.Text>
            <Input
              placeholder={t('extraInstructionsPlaceholder')}
              value={queryUserPrompt}
              onChange={(e) => setQueryUserPrompt(e.target.value)}
              style={{ fontSize: 12 }}
            />
          </div>
        </div>
      </Modal>

      <div className="chat-messages-wrapper">
        <div
          id="chat-messages"
          className="chat-messages"
          ref={messagesContainerRef}
          onScroll={handleMessagesScroll}
          onWheelCapture={handleMessagesWheelCapture}
          onKeyDownCapture={handleMessagesKeyDownCapture}
          tabIndex={0}
        >
          {messages && messages.length > 0 ? (
            messages.map((message) => (
              <MessageItem key={message.id} message={message} />
            ))
          ) : (
            <div className="empty-chat-message" style={{
              textAlign: 'center',
              padding: '20px',
              color: '#999',
              fontStyle: 'italic'
            }}>
              {t('noMessagesStartConversation')}
            </div>
          )}
          <div />
        </div>
        {showScrollToBottom && (
          <Button
            className="scroll-to-bottom-button"
            icon={<DownOutlined />}
            size="small"
            onClick={resumeFollowingMessages}
          >
            回到底部
          </Button>
        )}
      </div>

      <div id="chat-input-area" className="chat-input-area">
        {/* Hidden file input */}
        <input
          ref={fileInputRef}
          type="file"
          multiple
          style={{ display: 'none' }}
          onChange={handleFileSelect}
        />

        {/* Attachment bar for uploaded files */}
        {attachedFiles.length > 0 && (
          <div className="attachment-bar">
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

        {/* Referenced file paths - compact list */}
        {referencedFilePaths.length > 0 && (
          <div style={{
            padding: '4px 8px',
            fontSize: 11,
            color: '#52c41a',
            background: '#f6ffed',
            borderRadius: 4,
            marginBottom: 4,
            maxHeight: 80,
            overflowY: 'auto',
            display: 'flex',
            flexWrap: 'wrap',
            gap: 4,
            alignItems: 'center',
          }}>
            <FolderOpenOutlined style={{ flexShrink: 0 }} />
            {referencedFilePaths.map((filePath) => {
              const fileName = filePath.split('/').pop() || filePath;
              return (
                <Tag
                  key={filePath}
                  closable
                  closeIcon={<CloseOutlined />}
                  onClose={(e) => { e.preventDefault(); toggleReferencedFile(filePath); }}
                  color="green"
                  style={{ fontSize: 11, margin: 0, lineHeight: '16px', maxWidth: 200, display: 'inline-flex', alignItems: 'center' }}
                  title={filePath}
                >
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {fileName}
                  </span>
                </Tag>
              );
            })}
          </div>
        )}

        <div style={{ position: 'relative', flex: 1 }}>
          {/* Action buttons above input */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 4, marginBottom: 4 }}>
            <FileSelectorPopover
              open={refFileOpen}
              onOpenChange={setRefFileOpen}
              placement="topLeft"
              mode="multi"
              selectedPaths={referencedFilePaths}
              onFileToggle={toggleReferencedFile}
              trigger={
                <Tooltip
                  placement="top"
                  title="从知识库选择：用于已经上传并解析入库的文件。"
                >
                  <Button
                    type="text"
                    size="small"
                    icon={<FolderOpenOutlined />}
                    disabled={isGenerating}
                    aria-label={t('referenceFiles')}
                    style={{ padding: '0 4px', color: referencedFilePaths.length > 0 ? '#52c41a' : '#666' }}
                  />
                </Tooltip>
              }
            />
            <Tooltip
              placement="top"
              title="从本地选择：用于电脑上尚未进入知识库的临时文件。"
            >
              <Button
                type="text"
                size="small"
                icon={<PaperClipOutlined />}
                onClick={() => fileInputRef.current?.click()}
                disabled={isGenerating}
                aria-label={t('attachFile')}
                style={{ padding: '0 4px', color: attachedFiles.length > 0 ? '#52c41a' : '#666' }}
              />
            </Tooltip>
            <Button
              type="text"
              size="small"
              icon={<CheckCircleOutlined />}
              onClick={handleDecisionSupport}
              disabled={isGenerating || (referencedFilePaths.length === 0 && !previewFilePath)}
              title="决策辅助"
              style={{ padding: '0 4px', color: (referencedFilePaths.length > 0 || previewFilePath) ? '#1890ff' : '#666' }}
            />
            <Button
              type="text"
              size="small"
              icon={<WarningOutlined />}
              onClick={handleRiskWarning}
              disabled={isGenerating || (referencedFilePaths.length === 0 && !previewFilePath)}
              title="风险预警"
              style={{ padding: '0 4px', color: (referencedFilePaths.length > 0 || previewFilePath) ? '#faad14' : '#666' }}
            />
            <Space size="small" align="center" style={{ marginLeft: 'auto' }}>
                <Typography.Text style={{ fontSize: 11 }}>检索</Typography.Text>
                <Select
                  size="small"
                   value={retrievalMode}
                   onChange={(value) => {
                     setRetrievalMode(value);
                     if (value === 'exact') setKnowledgeSource('kg');
                   }}
                   options={[
                     { value: 'semantic', label: '相关' },
                     { value: 'exact', label: '精准' },
                     { value: 'expanded', label: '扩展' },
                  ]}
                  style={{ width: 80, fontSize: 12 }}
                  title={
                    retrievalMode === 'exact'
                      ? '精准检索先召回关键词候选，再按文本匹配度筛选，可容忍少量错别字'
                      : retrievalMode === 'expanded'
                        ? '扩展检索会补充同义表达和相关概念，融合多路检索结果'
                        : '相关检索会按语义查找相关内容'
                  }
                />
                {attachedFiles.length === 0 && referencedFilePaths.length === 0 && (
                  <>
                    <Typography.Text style={{ fontSize: 11 }}>{t('knowledgeSource')}</Typography.Text>
                    <Select
                       size="small"
                       value={knowledgeSource}
                       onChange={(value) => {
                         setKnowledgeSource(value);
                       }}
                       options={[
                         { value: 'kg', label: t('localKnowledge') },
                         { value: 'web', label: t('web'), disabled: retrievalMode === 'exact' },
                         { value: 'both', label: t('both'), disabled: retrievalMode === 'exact' },
                      ]}
                      style={{ width: 72, fontSize: 12 }}
                    />
                  </>
                )}
            </Space>
          </div>
          <div style={{ position: 'relative' }}>
            <Input.TextArea
              id="chat-input"
              placeholder={
                retrievalMode === 'exact'
                  ? '请输入文本'
                  : t('askQuestionPlaceholder')
              }
              value={inputValue}
              onChange={(e) => setInputValue(e.target.value)}
              onKeyDown={handleKeyDown}
              disabled={isGenerating}
              style={{
                resize: 'none',
                minHeight: 40,
                paddingRight: '135px',
              }}
            />
            {/* Send button overlay */}
            <div style={{
              position: 'absolute',
              right: '8px',
              bottom: '8px',
              zIndex: 10,
              display: 'flex',
              alignItems: 'center',
              gap: 4,
            }}>
              <Switch
                size="small"
                checked={includeSelfAssessmentReports}
                onChange={setIncludeSelfAssessmentReports}
                disabled={isGenerating}
                className="self-assessment-switch"
                aria-label="参考自评报告"
                title="参考自评报告"
              />
              <Button
                id="send-btn"
                onClick={isGenerating ? handleStopGeneration : handleSendMessage}
                disabled={!isGenerating && (!inputValue.trim() || isGenerating)}
                type={isGenerating ? "primary" : "default"}
                danger={isGenerating}
                style={{
                  backgroundColor: (!inputValue.trim() && !isGenerating) ? '#f5f5f5' : (isGenerating ? '#ff4d4f' : undefined),
                  borderColor: (!inputValue.trim() && !isGenerating) ? '#d9d9d9' : (isGenerating ? '#ff4d4f' : undefined),
                  color: (!inputValue.trim() && !isGenerating) ? 'rgba(0, 0, 0, 0.25)' : (isGenerating ? '#fff' : 'rgba(0, 0, 0, 0.85)')
                }}
              >
                {isGenerating ? t('stop') : t('send')}
              </Button>
            </div>
          </div>
        </div>
      </div>

      <ModalComponent
        open={parseModalOpen}
        title={t('sentContextAndPrompt')}
        content={parseContent}
        onClose={() => setParseModalOpen(false)}
        onOk={handleCopyConversationHistory}
        okText={t('copy')}
      />
    </div>
  );
};

export default ChatPane;
