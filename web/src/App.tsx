import { Layout, theme } from 'antd';
import KnowledgeLayout from './components/knowledge-layout/KnowledgeLayout';
import './App.less';
import { Spin } from 'antd';
import LoginPage from './components/auth/LoginPage';
import { useAuth } from './contexts/AuthContext';
import { useEffect } from 'react';

const { Content } = Layout;

function App() {
  const { user, loading } = useAuth();
  const path = window.location.pathname.replace(/\/+$/, '') || '/';
  const isLoginPage = path === '/login';
  const {
    token: { colorBgContainer, borderRadiusLG },
  } = theme.useToken();

  useEffect(() => {
    if (loading) return;
    if (!user && !isLoginPage) {
      window.location.replace('/login');
    } else if (user && isLoginPage) {
      window.location.replace('/web');
    }
  }, [isLoginPage, loading, user]);

  if (loading) {
    return <div className="app-loading"><Spin size="large" /></div>;
  }
  if (isLoginPage && !user) {
    return <LoginPage />;
  }
  if (!user || isLoginPage) {
    return <div className="app-loading"><Spin size="large" /></div>;
  }
  return (
    <Layout className="layout">
      <Content
        style={{
          minHeight: 280,
          background: colorBgContainer,
          borderRadius: borderRadiusLG,
          overflow: 'hidden',
          display: 'flex',
        }}
      >
        <KnowledgeLayout />
      </Content>
    </Layout>
  );
}

export default App;
