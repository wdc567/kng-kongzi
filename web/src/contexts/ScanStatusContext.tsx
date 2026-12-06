import { createContext, useContext, useState, useEffect, type ReactNode, type Dispatch, type SetStateAction } from 'react';
import apiService from '@/services/apiService';

export interface FileProgress {
  stage: string;
  progress: number;
  // Parsing progress
  parsing_current?: number;
  parsing_total?: number;
  parsing_stage?: string;
  parsing_stage_progress?: number;
  parsing_progress?: number;
  parsing_cumulative_progress?: number;
  parsing_stages_history?: Array<{ stage: string; progress: number; start_progress?: number }>;
  // Text Insert progress
  text_insert_total?: number;
  text_insert_processed?: number;
  text_insert_progress?: number;
  // Multimodal progress
  multimodal_total?: number;
  multimodal_completed?: number;
  multimodal_progress?: number;
  // Entity Extraction progress
  ee_total?: number;
  ee_processed?: number;
  ee_started_chunks?: number;
  ee_progress?: number;
  // Entity Merge progress
  em_total?: number;
  em_processed?: number;
  em_progress?: number;
  em_phase1_total?: number;
  em_phase1_processed?: number;
  em_phase1_started?: number;
  em_phase1_progress?: number;
  em_phase2_total?: number;
  em_phase2_processed?: number;
  em_phase2_started?: number;
  em_phase2_progress?: number;
  em_phase3_total?: number;
  em_phase3_processed?: number;
  em_phase3_progress?: number;
  // Relation Merge progress
  rm_total?: number;
  rm_processed?: number;
  rm_progress?: number;
  // Multimodal Entity Extraction progress
  mm_ee_total?: number;
  mm_ee_processed?: number;
  mm_ee_started_chunks?: number;
  mm_ee_progress?: number;
  // Multimodal Entity Merge progress
  mm_em_total?: number;
  mm_em_processed?: number;
  mm_em_progress?: number;
  mm_em_phase1_total?: number;
  mm_em_phase1_processed?: number;
  mm_em_phase1_started?: number;
  mm_em_phase1_progress?: number;
  mm_em_phase2_total?: number;
  mm_em_phase2_processed?: number;
  mm_em_phase2_started?: number;
  mm_em_phase2_progress?: number;
  mm_em_phase3_total?: number;
  mm_em_phase3_processed?: number;
  mm_em_phase3_progress?: number;
  // Multimodal Relation Merge progress
  mm_rm_total?: number;
  mm_rm_processed?: number;
  mm_rm_progress?: number;
  // Model API call progress
  llm_calls_started?: number;
  llm_calls_completed?: number;
  embed_calls_started?: number;
  embed_calls_completed?: number;
  // Error info
  error?: string;
}

export interface ScanConfig {
  enable_image: boolean;
  enable_table: boolean;
  enable_equation: boolean;
  parser: string | null;
  mineru_api_url: string | null;
  docling_api_url: string | null;
  skip_entity_extraction: boolean;
}

export interface SystemStatusData {
  scanning: boolean;
  last_scan_start_time: number;
  last_scan_end_time: number;
  scan_error: string | null;
  uptime_seconds: number;
  scan_config: ScanConfig | null;
  progress?: {
    total_files: number;
    processed_files: number;
    failed_files: number;
    current_file: string;
    overall_progress: number;
    current_file_stage: string;
    current_file_stage_progress: number;
    file_progress: Record<string, FileProgress>;
  };
}

interface ScanStatusContextType {
  status: SystemStatusData | null;
  fileProgressMap: Map<string, FileProgress>;
  setFileProgressMap: (updater: (prev: Map<string, FileProgress>) => Map<string, FileProgress>) => void;
  isScanning: boolean;
  progressExpanded: boolean;
  setProgressExpanded: Dispatch<SetStateAction<boolean>>;
  refreshStatus: () => Promise<void>;
  clearFileProgress: () => void;
}

const ScanStatusContext = createContext<ScanStatusContextType | undefined>(undefined);

export const ScanStatusProvider: React.FC<{ children: ReactNode }> = ({ children }) => {
  const [status, setStatus] = useState<SystemStatusData | null>(null);
  const [fileProgressMap, setFileProgressMap] = useState<Map<string, FileProgress>>(new Map());
  const [isScanning, setIsScanning] = useState(false);
  const [progressExpanded, setProgressExpanded] = useState(false);

  const loadStatus = async () => {
    try {
      const data = await apiService.getStatus();
      setStatus(data);
      setIsScanning(data.scanning);

      // Update file progress map from status
      // Backend sends accumulated file_progress during scanning
      if (data.progress?.file_progress && Object.keys(data.progress.file_progress).length > 0) {
        const newMap = new Map<string, FileProgress>();
        for (const [filePath, progress] of Object.entries(data.progress.file_progress)) {
          newMap.set(filePath, progress as FileProgress);
        }
        setFileProgressMap(newMap);
      }
      // Keep fileProgressMap when scanning is complete to show final state
    } catch (error) {
      console.error('Failed to load status:', error);
    }
  };

  const clearFileProgress = () => {
    setFileProgressMap(new Map());
  };

  useEffect(() => {
    loadStatus();
    // Poll for status every 1 second
    const interval = setInterval(loadStatus, 1000);
    return () => clearInterval(interval);
  }, []);

  return (
    <ScanStatusContext.Provider value={{ status, fileProgressMap, setFileProgressMap, isScanning, progressExpanded, setProgressExpanded, refreshStatus: loadStatus, clearFileProgress }}>
      {children}
    </ScanStatusContext.Provider>
  );
};

export const useScanStatus = () => {
  const context = useContext(ScanStatusContext);
  if (context === undefined) {
    throw new Error('useScanStatus must be used within a ScanStatusProvider');
  }
  return context;
};
