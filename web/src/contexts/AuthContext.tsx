/* eslint-disable react-refresh/only-export-components */
import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { do_request } from '@/services/common';

export interface AuthUser {
  id: string;
  username: string;
  display_name: string;
  role: 'admin' | 'user';
  show_other_annotations: boolean;
  default_preview_layout: 'vertical' | 'horizontal';
  interface_density: 'comfortable' | 'compact';
  default_top_k: number;
  default_response_type: 'Multiple Paragraphs' | 'Single Paragraph' | 'Bullet Points';
  created_at?: string;
}

interface AuthContextValue {
  user: AuthUser | null;
  loading: boolean;
  login: (username: string, password: string) => Promise<void>;
  register: (
    username: string,
    password: string,
    displayName: string,
    inviteCode: string,
  ) => Promise<void>;
  logout: () => Promise<void>;
  updateSettings: (settings: Partial<Pick<AuthUser,
    'display_name' | 'show_other_annotations' | 'default_preview_layout' |
    'interface_density' | 'default_top_k' | 'default_response_type'
  >>) => Promise<void>;
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

async function readError(response: Response): Promise<string> {
  try {
    const data = await response.json();
    return data.detail || '请求失败';
  } catch {
    return '请求失败';
  }
}

export const AuthProvider: React.FC<React.PropsWithChildren> = ({ children }) => {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [loading, setLoading] = useState(true);

  const loadUser = useCallback(async () => {
    try {
      const response = await do_request('/api/auth/me');
      if (!response.ok) {
        setUser(null);
        return;
      }
      const data = await response.json();
      setUser(data.user);
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadUser();
    const handleExpired = () => setUser(null);
    window.addEventListener('kng:authentication-required', handleExpired);
    return () => window.removeEventListener('kng:authentication-required', handleExpired);
  }, [loadUser]);

  const submitAuth = async (path: string, payload: Record<string, string>) => {
    const response = await do_request(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!response.ok) throw new Error(await readError(response));
    const data = await response.json();
    setUser(data.user);
  };

  const value = useMemo<AuthContextValue>(() => ({
    user,
    loading,
    login: (username, password) => submitAuth('/api/auth/login', { username, password }),
    register: (username, password, displayName, inviteCode) =>
      submitAuth('/api/auth/register', {
        username,
        password,
        display_name: displayName,
        invite_code: inviteCode,
      }),
    logout: async () => {
      try {
        await do_request('/api/auth/logout', { method: 'POST' });
      } finally {
        setUser(null);
      }
    },
    updateSettings: async (settings) => {
      const response = await do_request('/api/auth/settings', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(settings),
      });
      if (!response.ok) throw new Error(await readError(response));
      const data = await response.json();
      setUser(data.user);
      window.dispatchEvent(new CustomEvent('kng:annotation-visibility-changed'));
    },
    changePassword: async (currentPassword, newPassword) => {
      const response = await do_request('/api/auth/password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });
      if (!response.ok) throw new Error(await readError(response));
    },
  }), [loading, user]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error('useAuth must be used inside AuthProvider');
  return value;
}
