// apiService.ts

export type { Node as GraphNode, Edge as GraphEdge } from 'vis-network';
import type { Node as GraphNode, Edge as GraphEdge } from 'vis-network';
import { do_request } from './common';

export interface GraphData {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface FileInfo {
  name: string;
  path: string;
  logical_file_key?: string;
  is_dir: boolean;
  files_count: number;
  last_modified_timestamp: number;
  size: number;
  doc_status: any; // Using 'any' for now as the exact type isn't clear from the backend code
}

export interface VirtualMaterialDirectoryNode {
  key: string;
  title: string;
  children: VirtualMaterialDirectoryNode[];
  files: FileInfo[];
  school_path?: string;
}

export interface Chunk {
  id: string;
  content: string;
  enabled: boolean;
  file_path?: string;
  page_number?: number;
}

export interface PreviewResponse {
  type: 'text' | 'html' | 'pdf' | 'image' | 'unknown' | 'error' | 'office';
  content?: string;
  url?: string;
  message?: string;
  office_kind?: 'doc' | 'docx' | 'xls' | 'xlsx' | 'ppt' | 'pptx';
}

export interface CypherResponse {
  cypher: string;
}

export interface ChunkUpdate {
  id: string;
  enabled: boolean;
  content: string;
}

export interface MessageContext {
  entities?: Array<Record<string, unknown>>;
  relationships?: Array<Record<string, unknown>>;
  chunks?: Array<Record<string, unknown>>;
}

class ApiService {
  constructor() {
  }

  async getFiles(file_path: string = "/"): Promise<{ files: FileInfo[] }> {
    // The file_path parameter is part of the route, so we need to append it directly
    // FastAPI handles the path parameter {file_path:path} by capturing everything after /files/list/
    const normalizedPath = file_path.startsWith('/') ? file_path.substring(1) : file_path; // Remove leading slash if present
    const encodedPath = normalizedPath ? encodeURIComponent(normalizedPath) : '';
    const apiUrl = encodedPath ? `/api/files/list/${encodedPath}` : `/api/files/list/`;

    const response = await do_request(apiUrl);
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    const data = await response.json();
    const dir = file_path.endsWith('/') ? file_path : file_path + '/';
    return {files: data.files.map((file: any) => ({ ...file, path: dir + file.name }))};
  }

  async getVirtualMaterialDirectory(): Promise<{ tree: VirtualMaterialDirectoryNode[] }> {
    const response = await do_request('/api/virtual-material-directory');
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async getPreview(filePath: string): Promise<PreviewResponse> {
    // Note: folderName is not used in the backend implementation, filePath contains the full path
    // Properly normalize the file path to ensure consistent API calls
    // Handle both absolute and relative paths correctly
    let normalizedPath = filePath;

    // Ensure we have a leading slash for the API route
    if (!normalizedPath.startsWith('/')) {
      normalizedPath = '/' + normalizedPath;
    }

    // Double-check that the path doesn't have duplicate slashes when combined with the API route
    const apiUrl = `/api/files/preview${normalizedPath}`;

    const response = await do_request(apiUrl);
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async getGraph(_folderName?: string, filePath?: string): Promise<GraphData> {
    let url = `/api/graphs`;
    if (filePath) {
      // Use the new endpoint that accepts file_path as path parameter
      // The backend expects the full file path including the file name
      // Properly encode the file path to handle special characters
      const encodedFilePath = encodeURIComponent(filePath).replace(/%2F/g, '/');
      url = `/api/graphs/${encodedFilePath}`;
    }

    const response = await do_request(url);
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async getCypher(folderName: string): Promise<CypherResponse> {
    const response = await do_request(`/api/cypher/${folderName}`);
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async startServer(folderName: string): Promise<void> {
    const response = await do_request(`/api/server/${folderName}/start`, {
      method: 'POST',
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async stopServer(folderName: string): Promise<void> {
    const response = await do_request(`/api/server/${folderName}/stop`, {
      method: 'POST',
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async getSystemPrompt(folderName: string): Promise<{ prompt: string }> {
    const response = await do_request(`/api/prompt/${folderName}`);
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async saveSystemPrompt(folderName: string, prompt: string): Promise<void> {
    const response = await do_request(`/api/prompt/${folderName}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ prompt }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async getChunks(filePath: string): Promise<{ chunks: Chunk[] }> {
    const encodedFilePath = encodeURIComponent(filePath).replace(/%2F/g, '/');
    const response = await do_request(`/api/chunks/file/${encodedFilePath}`);
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async updateChunks(updates: ChunkUpdate[]): Promise<void> {
    const response = await do_request(`/api/chunks`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ updates }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async addChunk(content: string, filePath?: string): Promise<void> {
    const response = await do_request('/api/chunks/add', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ content, file_path: filePath }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async deleteChunk(chunkId: string): Promise<void> {
    const response = await do_request('/api/chunks/delete', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ chunk_id: chunkId }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async addGraphNode(name: string, type: string, description: string, port: number): Promise<void> {
    const response = await do_request(`http://${window.location.hostname}:${port}/api/graph/node/add`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ name, type, description }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async addGraphEdge(srcId: string, tgtId: string, keywords: string, description: string, port: number): Promise<void> {
    const response = await do_request(`http://${window.location.hostname}:${port}/api/graph/edge/add`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ src_id: srcId, tgt_id: tgtId, keywords, description }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async deleteGraphNode(name: string, port: number): Promise<void> {
    const response = await do_request(`http://${window.location.hostname}:${port}/api/graph/node/delete`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ name }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async deleteGraphEdge(srcId: string, tgtId: string, port: number): Promise<void> {
    const response = await do_request(`http://${window.location.hostname}:${port}/api/graph/edge/delete`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ src_id: srcId, tgt_id: tgtId }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  // ========== File Management Operations ==========

  async uploadFile(dirPath: string, file: File, onProgress?: (percent: number) => void): Promise<void> {
    const normalizedPath = dirPath.startsWith('/') ? dirPath.substring(1) : dirPath;
    const encodedPath = normalizedPath ? encodeURIComponent(normalizedPath) : '';
    const apiUrl = encodedPath ? `/api/files/upload/${encodedPath}` : `/api/files/upload/`;

    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', apiUrl);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && onProgress) {
          onProgress(Math.round((e.loaded / e.total) * 100));
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve();
        } else {
          reject(new Error(`Upload failed: ${xhr.status}`));
        }
      };
      xhr.onerror = () => reject(new Error('Upload failed: network error'));
      const formData = new FormData();
      formData.append('file', file);
      xhr.send(formData);
    });
  }

  async deleteFile(filePath: string): Promise<void> {
    const normalizedPath = filePath.startsWith('/') ? filePath.substring(1) : filePath;
    const encodedPath = encodeURIComponent(normalizedPath).replace(/%2F/g, '/');
    const response = await do_request(`/api/files/delete/${encodedPath}`, { method: 'DELETE' });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP error! status: ${response.status}`);
    }
  }

  async createDirectory(dirPath: string): Promise<void> {
    const normalizedPath = dirPath.startsWith('/') ? dirPath.substring(1) : dirPath;
    const encodedPath = encodeURIComponent(normalizedPath).replace(/%2F/g, '/');
    const response = await do_request(`/api/files/mkdir/${encodedPath}`, { method: 'POST' });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP error! status: ${response.status}`);
    }
  }

  async moveFile(src: string, dst: string): Promise<void> {
    const response = await do_request('/api/files/move', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ src, dst }),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP error! status: ${response.status}`);
    }
  }

  async copyFile(src: string, dst: string): Promise<void> {
    const response = await do_request('/api/files/copy', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ src, dst }),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP error! status: ${response.status}`);
    }
  }

  async renameFile(path: string, newName: string): Promise<void> {
    const response = await do_request('/api/files/rename', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, new_name: newName }),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || `HTTP error! status: ${response.status}`);
    }
  }

  getDownloadUrl(filePath: string): string {
    const normalizedPath = filePath.startsWith('/') ? filePath.substring(1) : filePath;
    return `/api/files/content/${normalizedPath}`;
  }

  async scan(options?: { is_force?: boolean; skip_entity_extraction?: boolean }): Promise<void> {
    const response = await do_request('/api/scan/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        is_force: options?.is_force ?? false,
        skip_entity_extraction: options?.skip_entity_extraction ?? false,
      }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async cancelScan(): Promise<void> {
    const response = await do_request('/api/scan/cancel', {
      method: 'POST',
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
  }

  async getStatus(): Promise<{
    scanning: boolean;
    last_scan_start_time: number;
    last_scan_end_time: number;
    scan_error: string | null;
    uptime_seconds: number;
    scan_config: {
      enable_image: boolean;
      enable_table: boolean;
      enable_equation: boolean;
      parser: string | null;
      mineru_api_url: string | null;
      docling_api_url: string | null;
      skip_entity_extraction: boolean;
    } | null;
    progress?: {
      total_files: number;
      processed_files: number;
      failed_files: number;
      current_file: string;
      overall_progress: number;
      current_file_stage: string;
      current_file_stage_progress: number;
      // Per-file progress map - contains detailed progress for each file
      file_progress: Record<string, {
        stage: string;
        progress: number;
        // Parsing progress
        parsing_current?: number;
        parsing_total?: number;
        parsing_stage?: string;
        parsing_stage_progress?: number;
        parsing_progress?: number;
        parsing_cumulative_progress?: number;
        parsing_stages_history?: Array<{ stage: string; progress: number }>;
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
        ee_progress?: number;
        // Entity Merge progress
        em_total?: number;
        em_processed?: number;
        em_progress?: number;
        em_phase1_total?: number;
        em_phase1_processed?: number;
        em_phase1_progress?: number;
        em_phase2_total?: number;
        em_phase2_processed?: number;
        em_phase2_progress?: number;
        em_phase3_total?: number;
        em_phase3_processed?: number;
        em_phase3_progress?: number;
        // Relation Merge progress
        rm_total?: number;
        rm_processed?: number;
        rm_progress?: number;
      }>;
    };
  }> {
    const response = await do_request('/api/status', {
      method: 'GET',
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async getDocuments(status?: string): Promise<{ documents: Array<{
    id: string;
    content_summary: string;
    content_length: number;
    status: string;
    created_at: string;
    updated_at: string;
    track_id: string | null;
    chunks_count: number | null;
    error_msg: string | null;
    metadata: Record<string, any>;
    file_path: string;
  }> }> {
    const url = status ? `/api/documents/list?status=${status}` : '/api/documents/list';
    const response = await do_request(url);
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  // ========== Entity CRUD Operations ==========

  async createEntity(entityName: string, entityType: string, description: string, filePath?: string): Promise<any> {
    const body: Record<string, string> = {
      entity_name: entityName,
      entity_type: entityType,
      description: description
    };
    if (filePath) {
      body.file_path = filePath;
    }
    const response = await do_request('/api/entities', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async updateEntity(entityName: string, data: { entity_name?: string; entity_type?: string; description?: string }): Promise<any> {
    const response = await do_request(`/api/entities/${encodeURIComponent(entityName)}`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(data),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async deleteEntity(entityName: string): Promise<any> {
    const response = await do_request(`/api/entities/${encodeURIComponent(entityName)}`, {
      method: 'DELETE',
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  // ========== Relation CRUD Operations ==========

  async createRelation(source: string, target: string, description: string, keywords: string, weight: number, filePath?: string): Promise<any> {
    const response = await do_request('/api/relations', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        source,
        target,
        description,
        keywords,
        weight,
        file_path: filePath || ''
      }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async updateRelation(source: string, target: string, data: { description?: string; keywords?: string; weight?: number }): Promise<any> {
    const response = await do_request('/api/relations', {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        source,
        target,
        ...data
      }),
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  async deleteRelation(source: string, target: string): Promise<any> {
    const response = await do_request(`/api/relations?source=${encodeURIComponent(source)}&target=${encodeURIComponent(target)}`, {
      method: 'DELETE',
    });
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
  }

  // ========== File Tags Operations ==========

  // Get all file tags
  async getAllFileTags(): Promise<Record<string, string[]>> {
    const response = await fetch('/api/files/tags')
    if (!response.ok) throw new Error('Failed to fetch file tags')
    const data = await response.json()
    return data.tags || {}
  }

  // Get tags for a specific file
  async getFileTags(filePath: string): Promise<string[]> {
    const response = await fetch(`/api/files/${encodeURIComponent(filePath)}/tags`)
    if (!response.ok) throw new Error('Failed to fetch file tags')
    const data = await response.json()
    return data.tags || []
  }

  // Set tags for a file
  async setFileTags(filePath: string, tags: string[]): Promise<string[]> {
    const response = await fetch(`/api/files/${encodeURIComponent(filePath)}/tags`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tags })
    })
    if (!response.ok) throw new Error('Failed to set file tags')
    const data = await response.json()
    return data.tags || []
  }

  // Remove tags for a file
  async removeFileTags(filePath: string): Promise<void> {
    const response = await fetch(`/api/files/${encodeURIComponent(filePath)}/tags`, {
      method: 'DELETE'
    })
    if (!response.ok) throw new Error('Failed to remove file tags')
  }

  // Auto-generate tags for a file
  async generateFileTags(filePath: string): Promise<string[]> {
    const response = await fetch(`/api/files/${encodeURIComponent(filePath)}/generate-tags`, {
      method: 'POST'
    })
    if (!response.ok) throw new Error('Failed to generate file tags')
    const data = await response.json()
    return data.tags || []
  }
}

export default new ApiService();
