import { create } from 'zustand';
import { do_request } from '../services/common';

export interface Message {
  id: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  file_paths?: string[];
  context?: unknown;
  prompt?: Array<{ role: string; content: string }>;
  is_analysis?: boolean;
  analysis_type?: string;
  created_at: string;
}

export interface ChatSession {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

interface ChatState {
  sessions: ChatSession[];
  currentSessionId: string | null;
  messages: Message[];
  loading: boolean;

  // Actions
  loadSessions: () => Promise<ChatSession[]>;
  createSession: (title?: string) => Promise<ChatSession>;
  deleteSession: (sessionId: string) => Promise<void>;
  switchSession: (sessionId: string) => Promise<void>;
  loadMessages: (sessionId: string) => Promise<void>;
  addMessage: (sessionId: string, message: Omit<Message, 'id' | 'created_at'>) => Promise<Message>;
  getRecentMessages: (sessionId: string, limit?: number) => Promise<Message[]>;
  updateSessionTitle: (sessionId: string, title: string) => Promise<void>;
}

export const useChatStore = create<ChatState>((set) => ({
  sessions: [],
  currentSessionId: null,
  messages: [],
  loading: false,

  loadSessions: async () => {
    try {
      const response = await do_request('/api/chat/sessions');
      if (response.ok) {
        const data = await response.json();
        set((state) => {
          const sessions = data.sessions as ChatSession[];
          const currentSessionId = sessions.some((item) => item.id === state.currentSessionId)
            ? state.currentSessionId
            : null;
          return { sessions, currentSessionId, messages: currentSessionId ? state.messages : [] };
        });
        return data.sessions;
      }
      return [];
    } catch (error) {
      console.error('Failed to load chat sessions:', error);
      return [];
    }
  },

  createSession: async (title = '新对话') => {
    try {
      const response = await do_request('/api/chat/sessions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title }),
      });
      if (response.ok) {
        const data = await response.json();
        const session = data.session;
        set((state) => ({
          sessions: [session, ...state.sessions],
          currentSessionId: session.id,
          messages: [],
        }));
        return session;
      }
      throw new Error('Failed to create session');
    } catch (error) {
      console.error('Failed to create chat session:', error);
      throw error;
    }
  },

  deleteSession: async (sessionId: string) => {
    try {
      const response = await do_request(`/api/chat/sessions/${sessionId}`, {
        method: 'DELETE',
      });
      if (response.ok) {
        set((state) => {
          const sessions = state.sessions.filter((s) => s.id !== sessionId);
          const currentSessionId = state.currentSessionId === sessionId
            ? (sessions.length > 0 ? sessions[0].id : null)
            : state.currentSessionId;
          return {
            sessions,
            currentSessionId,
            messages: currentSessionId === sessionId ? [] : state.messages,
          };
        });
      }
    } catch (error) {
      console.error('Failed to delete chat session:', error);
      throw error;
    }
  },

  switchSession: async (sessionId: string) => {
    set({ currentSessionId: sessionId, loading: true });
    try {
      const response = await do_request(`/api/chat/sessions/${sessionId}/messages`);
      if (response.ok) {
        const data = await response.json();
        set({ messages: data.messages, loading: false });
      } else {
        set({ loading: false });
      }
    } catch (error) {
      console.error('Failed to load session messages:', error);
      set({ loading: false });
    }
  },

  loadMessages: async (sessionId: string) => {
    set({ loading: true });
    try {
      const response = await do_request(`/api/chat/sessions/${sessionId}/messages`);
      if (response.ok) {
        const data = await response.json();
        set({ messages: data.messages, loading: false });
      } else {
        set({ loading: false });
      }
    } catch (error) {
      console.error('Failed to load messages:', error);
      set({ loading: false });
    }
  },

  addMessage: async (sessionId: string, message) => {
    try {
      const response = await do_request(`/api/chat/sessions/${sessionId}/messages`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(message),
      });
      if (response.ok) {
        const data = await response.json();
        const newMessage = data.message;
        set((state) => ({
          messages: [...state.messages, newMessage],
        }));
        return newMessage;
      }
      throw new Error('Failed to add message');
    } catch (error) {
      console.error('Failed to add message:', error);
      throw error;
    }
  },

  getRecentMessages: async (sessionId: string, limit = 10) => {
    try {
      const response = await do_request(`/api/chat/sessions/${sessionId}/messages/recent?limit=${limit}`);
      if (response.ok) {
        const data = await response.json();
        return data.messages;
      }
      return [];
    } catch (error) {
      console.error('Failed to get recent messages:', error);
      return [];
    }
  },

  updateSessionTitle: async (sessionId: string, title: string) => {
    try {
      const response = await do_request(`/api/chat/sessions/${sessionId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title }),
      });
      if (response.ok) {
        set((state) => ({
          sessions: state.sessions.map((s) =>
            s.id === sessionId ? { ...s, title } : s
          ),
        }));
      }
    } catch (error) {
      console.error('Failed to update session title:', error);
    }
  },
}));
