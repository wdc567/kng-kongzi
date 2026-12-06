import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './tailwind.css'  // Import Tailwind CSS first
import './index.css'     // Then Ant Design styles
import App from './App.tsx'
import { ScanStatusProvider } from './contexts/ScanStatusContext'
import { AuthProvider } from './contexts/AuthContext'
import { App as AntdApp } from 'antd'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AntdApp style={{ height: '100%' }}>
      <AuthProvider>
        <ScanStatusProvider>
          <App />
        </ScanStatusProvider>
      </AuthProvider>
    </AntdApp>
  </StrictMode>,
)
