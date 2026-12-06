import React, { useEffect, useRef, useState } from 'react';
import { renderAsync } from 'docx-preview';
import JSZip from 'jszip';
import * as XLSX from 'xlsx';
import { CloseOutlined, ClearOutlined } from '@ant-design/icons';
import { App as AntdApp } from 'antd';
import apiService, { type FileInfo, type PreviewResponse } from '@/services/apiService';
import { t } from '@/i18n';
import './FilePreview.less';
import { do_request } from '@/services/common';
import PdfDocumentPreview from './PdfDocumentPreview';
import { buildSearchSnippets, findTextMatch, normalizeSearchText } from './textSearch';
import { useAuth } from '@/contexts/AuthContext';
import { createUuid } from '@/utils/uuid';

interface AnnotationOwner {
  id: string;
  owner_user_id?: string | null;
  owner_display_name?: string;
  is_owner?: boolean;
  created_at?: string;
  updated_at?: string;
}

interface RectAnnotation extends AnnotationOwner {
  type: 'rect';
  x: number;
  y: number;
  width: number;
  height: number;
  color: string;
  zoom?: number;
}

interface TextAnnotation extends AnnotationOwner {
  type: 'text';
  x: number;
  y: number;
  width: number;
  height: number;
  color: string;
  text: string;
  fontSize: number;
  zoom?: number;
}

type Annotation = RectAnnotation | TextAnnotation;

interface FilePreviewProps {
  selectedFile: FileInfo | null;
  openFiles: FileInfo[];
  activeFilePath: string | null;
  onTabClick: (path: string) => void;
  onTabClose: (path: string) => void;
  targetPageNumber?: number | null;
  targetPageFilePath?: string | null;
  targetChunkContent?: string | null;
  targetPageRequestId?: number;
}

type OfficeKind = 'doc' | 'docx' | 'xls' | 'xlsx' | 'ppt' | 'pptx';

interface SheetData {
  name: string;
  rows: string[][];
}

interface SheetLocation {
  sheetIndex: number;
  rowIndex: number;
  cellIndex: number | null;
  requestId: number;
}

interface SlideTextElement {
  type: 'text';
  id: string;
  x: number;
  y: number;
  width: number;
  height: number;
  paragraphs: Array<{
    text: string;
    fontSize?: number;
    bold?: boolean;
    italic?: boolean;
    underline?: boolean;
    color?: string;
    isBullet?: boolean;
    bulletLevel?: number;
  }>;
  align?: 'left' | 'center' | 'right' | 'justify';
  backgroundColor?: string;
  borderColor?: string;
  borderWidth?: number;
}

interface SlideImageElement {
  type: 'image';
  id: string;
  x: number;
  y: number;
  width: number;
  height: number;
  src: string;
}

interface SlideShapeElement {
  type: 'shape';
  id: string;
  x: number;
  y: number;
  width: number;
  height: number;
  backgroundColor?: string;
  borderColor?: string;
  borderWidth?: number;
}

type SlideElement = SlideTextElement | SlideImageElement | SlideShapeElement;

interface SlideData {
  index: number;
  title: string;
  width: number;
  height: number;
  backgroundColor?: string;
  elements: SlideElement[];
}

const OFFICE_EXTENSIONS: OfficeKind[] = ['doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx'];

const isOfficeExt = (name: string): name is OfficeKind => OFFICE_EXTENSIONS.includes(name as OfficeKind);

const ImageDocumentPreview = ({ fileUrl, alt, disablePointerEvents }: { fileUrl: string; alt: string; disablePointerEvents: boolean }) => {
  const [objectUrl, setObjectUrl] = useState('');
  const [loadError, setLoadError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let createdObjectUrl = '';

    void do_request(fileUrl)
      .then((response) => {
        if (!response.ok) throw new Error(`Failed to load image: ${response.status}`);
        return response.blob();
      })
      .then((blob) => {
        if (cancelled) return;
        createdObjectUrl = URL.createObjectURL(blob);
        setObjectUrl(createdObjectUrl);
      })
      .catch((error) => {
        if (!cancelled) {
          console.error('Failed to render image', error);
          setLoadError(true);
        }
      });

    return () => {
      cancelled = true;
      if (createdObjectUrl) URL.revokeObjectURL(createdObjectUrl);
    };
  }, [fileUrl]);

  if (loadError) return <div className="preview-message preview-error">Image rendering failed.</div>;
  if (!objectUrl) return <div className="preview-message">Rendering image...</div>;

  return (
    <img
      id="preview-image"
      className="preview-image"
      src={objectUrl}
      alt={alt}
      draggable={false}
      style={{ pointerEvents: disablePointerEvents ? 'none' : 'auto' }}
    />
  );
};

const decodeXmlEntities = (text: string): string => text
  .replace(/&lt;/g, '<')
  .replace(/&gt;/g, '>')
  .replace(/&amp;/g, '&')
  .replace(/&quot;/g, '"')
  .replace(/&#39;/g, "'");

const getElementsByLocalName = (node: ParentNode, name: string): Element[] =>
  Array.from(node.querySelectorAll('*')).filter((el) => el.localName === name);

const getDirectChildByLocalName = (node: ParentNode | null, name: string): Element | null => {
  if (!node) return null;
  return Array.from(node.childNodes)
    .find((child) => child.nodeType === Node.ELEMENT_NODE && (child as Element).localName === name) as Element | undefined || null;
};

const getFirstByLocalName = (node: ParentNode, name: string): Element | null =>
  getElementsByLocalName(node, name)[0] || null;

const parsePptxShapeRect = (shapeNode: Element): { x: number; y: number; width: number; height: number } | null => {
  const xfrm = getFirstByLocalName(shapeNode, 'xfrm');
  if (!xfrm) {
    return null;
  }

  const off = getFirstByLocalName(xfrm, 'off');
  const ext = getFirstByLocalName(xfrm, 'ext');
  if (!off || !ext) {
    return null;
  }

  const x = Number(off.getAttribute('x') || 0);
  const y = Number(off.getAttribute('y') || 0);
  const cx = Number(ext.getAttribute('cx') || 0);
  const cy = Number(ext.getAttribute('cy') || 0);

  return {
    x,
    y,
    width: cx,
    height: cy,
  };
};

interface PlaceholderRectMap {
  byIdx: Record<string, { x: number; y: number; width: number; height: number }>;
  byType: Record<string, { x: number; y: number; width: number; height: number }>;
}

const parsePlaceholderRectMap = (layoutDoc: Document): PlaceholderRectMap => {
  const map: PlaceholderRectMap = { byIdx: {}, byType: {} };
  const layoutShapes = getElementsByLocalName(layoutDoc, 'sp');

  layoutShapes.forEach((shape) => {
    const rect = parsePptxShapeRect(shape);
    if (!rect) {
      return;
    }

    const ph = getFirstByLocalName(shape, 'ph');
    if (!ph) {
      return;
    }

    const idx = ph.getAttribute('idx');
    const type = ph.getAttribute('type');

    if (idx) {
      map.byIdx[idx] = rect;
    }
    if (type) {
      map.byType[type] = rect;
    }
  });

  return map;
};

const resolveShapeRect = (
  shapeNode: Element,
  placeholderMap?: PlaceholderRectMap,
): { x: number; y: number; width: number; height: number } | null => {
  const directRect = parsePptxShapeRect(shapeNode);
  if (directRect) {
    return directRect;
  }
  if (!placeholderMap) {
    return null;
  }

  const ph = getFirstByLocalName(shapeNode, 'ph');
  if (!ph) {
    return null;
  }

  const idx = ph.getAttribute('idx');
  if (idx && placeholderMap.byIdx[idx]) {
    return placeholderMap.byIdx[idx];
  }

  const type = ph.getAttribute('type');
  if (type && placeholderMap.byType[type]) {
    return placeholderMap.byType[type];
  }

  return null;
};

const parseAlignment = (shapeNode: Element): SlideTextElement['align'] => {
  const pPr = getFirstByLocalName(shapeNode, 'pPr');
  const align = pPr?.getAttribute('algn') || '';
  if (align === 'ctr') return 'center';
  if (align === 'r') return 'right';
  if (align === 'just') return 'justify';
  return 'left';
};

interface ThemeColorMap {
  [key: string]: string;
}

const parseThemeColorMap = async (zip: JSZip): Promise<ThemeColorMap> => {
  const relFile = zip.files['ppt/_rels/presentation.xml.rels'];
  if (!relFile) {
    return {};
  }

  const relXml = await relFile.async('text');
  const relDoc = new DOMParser().parseFromString(relXml, 'application/xml');
  const relNodes = getElementsByLocalName(relDoc, 'Relationship');
  const themeTarget = relNodes
    .find((node) => (node.getAttribute('Type') || '').includes('/theme'))
    ?.getAttribute('Target');

  if (!themeTarget) {
    return {};
  }

  const themePath = resolveZipTarget('ppt/presentation.xml', themeTarget);
  const themeFile = zip.files[themePath];
  if (!themeFile) {
    return {};
  }

  const themeXml = await themeFile.async('text');
  const themeDoc = new DOMParser().parseFromString(themeXml, 'application/xml');
  const clrScheme = getFirstByLocalName(themeDoc, 'clrScheme');
  if (!clrScheme) {
    return {};
  }

  const keys = ['dk1', 'lt1', 'dk2', 'lt2', 'accent1', 'accent2', 'accent3', 'accent4', 'accent5', 'accent6', 'hlink', 'folHlink'];
  const map: ThemeColorMap = {};

  keys.forEach((key) => {
    const holder = getDirectChildByLocalName(clrScheme, key);
    if (!holder) {
      return;
    }

    const srgb = getFirstByLocalName(holder, 'srgbClr');
    if (srgb?.getAttribute('val')) {
      map[key] = `#${srgb.getAttribute('val')}`;
      return;
    }

    const sys = getFirstByLocalName(holder, 'sysClr');
    if (sys?.getAttribute('lastClr')) {
      map[key] = `#${sys.getAttribute('lastClr')}`;
    }
  });

  map.tx1 = map.dk1 || '#000000';
  map.tx2 = map.dk2 || '#1f1f1f';
  map.bg1 = map.lt1 || '#ffffff';
  map.bg2 = map.lt2 || '#f2f2f2';

  return map;
};

const parseColor = (node: Element | null, themeColors?: ThemeColorMap): string | undefined => {
  if (!node) return undefined;
  const srgb = getFirstByLocalName(node, 'srgbClr');
  if (srgb) {
    const val = srgb.getAttribute('val');
    return val ? `#${val}` : undefined;
  }
  const scheme = getFirstByLocalName(node, 'schemeClr');
  if (scheme) {
    const key = scheme.getAttribute('val') || '';
    if (themeColors?.[key]) {
      return themeColors[key];
    }
    const fallback: Record<string, string> = {
      tx1: '#000000',
      tx2: '#1f1f1f',
      bg1: '#ffffff',
      bg2: '#f2f2f2',
      accent1: '#4472c4',
      accent2: '#ed7d31',
      accent3: '#a5a5a5',
      accent4: '#ffc000',
      accent5: '#5b9bd5',
      accent6: '#70ad47',
    };
    return fallback[key];
  }
  return undefined;
};

const parseTextElement = (
  shapeNode: Element,
  id: string,
  placeholderMap?: PlaceholderRectMap,
  themeColors?: ThemeColorMap,
): SlideTextElement | null => {
  const rect = resolveShapeRect(shapeNode, placeholderMap);
  if (!rect) return null;

  const spPr = getFirstByLocalName(shapeNode, 'spPr');
  const solidFill = getDirectChildByLocalName(spPr, 'solidFill');
  const ln = getDirectChildByLocalName(spPr, 'ln');

  const paragraphs: SlideTextElement['paragraphs'] = [];
  const pNodes = getElementsByLocalName(shapeNode, 'p');

  for (const pNode of pNodes) {
    const pPr = getFirstByLocalName(pNode, 'pPr');
    const buChar = getFirstByLocalName(pPr || pNode, 'buChar');
    const isBullet = !!buChar;
    const lvl = Number(pPr?.getAttribute('lvl') || 0);

    const rNodes = getElementsByLocalName(pNode, 'r');
    const textParts: string[] = [];
    let firstRPr: Element | null = null;

    for (const rNode of rNodes) {
      const tNode = getFirstByLocalName(rNode, 't');
      if (!tNode || !tNode.textContent) continue;

      textParts.push(decodeXmlEntities(tNode.textContent));
      if (!firstRPr) {
        firstRPr = getFirstByLocalName(rNode, 'rPr');
      }
    }

    const text = textParts.join('');
    if (!text) {
      continue;
    }

    const sz = firstRPr?.getAttribute('sz');
    paragraphs.push({
      text,
      fontSize: sz ? Number(sz) / 100 : undefined,
      bold: firstRPr?.getAttribute('b') === '1',
      italic: firstRPr?.getAttribute('i') === '1',
      underline: firstRPr?.getAttribute('u') === 'sng',
      color: parseColor(firstRPr, themeColors),
      isBullet,
      bulletLevel: lvl,
    });
  }

  if (!paragraphs.length) return null;

  return {
    type: 'text',
    id,
    ...rect,
    paragraphs,
    align: parseAlignment(shapeNode),
    backgroundColor: parseColor(solidFill, themeColors),
    borderColor: parseColor(ln, themeColors),
    borderWidth: ln ? Number(ln.getAttribute('w') || 0) / 12700 : undefined,
  };
};

const normalizeZipPath = (path: string): string => {
  const parts = path.split('/');
  const normalized: string[] = [];
  for (const part of parts) {
    if (!part || part === '.') continue;
    if (part === '..') {
      normalized.pop();
      continue;
    }
    normalized.push(part);
  }
  return normalized.join('/');
};

const resolveZipTarget = (baseFilePath: string, target: string): string => {
  const baseDir = baseFilePath.slice(0, baseFilePath.lastIndexOf('/') + 1);
  return normalizeZipPath(`${baseDir}${target}`);
};

const parseSlideRelationships = async (zip: JSZip, slidePath: string): Promise<Record<string, string>> => {
  const relPath = slidePath.replace('slides/', 'slides/_rels/') + '.rels';
  const relFile = zip.files[relPath];
  if (!relFile) {
    return {};
  }

  const relXml = await relFile.async('text');
  const relDoc = new DOMParser().parseFromString(relXml, 'application/xml');
  const relationships = getElementsByLocalName(relDoc, 'Relationship');
  const relMap: Record<string, string> = {};

  relationships.forEach((relNode) => {
    const id = relNode.getAttribute('Id');
    const target = relNode.getAttribute('Target');
    if (id && target) {
      relMap[id] = resolveZipTarget(slidePath, target);
    }
  });

  return relMap;
};

const extractReadableTextFromBuffer = (buffer: ArrayBuffer): string => {
  const raw = new TextDecoder('latin1').decode(new Uint8Array(buffer));
  const cleaned = raw
    .replace(/[^\x09\x0A\x0D\x20-\x7E\u00A0-\u00FF]/g, ' ')
    .replace(/[ \t]{2,}/g, ' ')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 2)
    .slice(0, 500);

  return cleaned.join('\n') || 'No readable text extracted from this file.';
};

const waitForNextFrame = () => new Promise<void>((resolve) => {
  requestAnimationFrame(() => resolve());
});

const ANNOTATION_COLORS = ['#ff0000', '#00ff00', '#0000ff', '#ffff00', '#ff00ff', '#00ffff'];

const FilePreview: React.FC<FilePreviewProps> = ({
  selectedFile,
  openFiles,
  activeFilePath,
  onTabClick,
  onTabClose,
  targetPageNumber,
  targetPageFilePath,
  targetChunkContent,
  targetPageRequestId,
}) => {
  const { modal } = AntdApp.useApp();
  const { user } = useAuth();
  const [previewContent, setPreviewContent] = useState<string>('');
  const [previewType, setPreviewType] = useState<string>('');
  const [previewZoom, setPreviewZoom] = useState(1);
  const [isDragging, setIsDragging] = useState(false);

  const [officeKind, setOfficeKind] = useState<OfficeKind | null>(null);
  const [officeLoading, setOfficeLoading] = useState(false);
  const [officeError, setOfficeError] = useState('');
  const [officeApproxText, setOfficeApproxText] = useState('');
  const [officeSheets, setOfficeSheets] = useState<SheetData[]>([]);
  const [activeSheetIndex, setActiveSheetIndex] = useState(0);
  const [officeRowLimits, setOfficeRowLimits] = useState<Record<number, number>>({});
  const [sheetLocation, setSheetLocation] = useState<SheetLocation | null>(null);
  const [officeSlides, setOfficeSlides] = useState<SlideData[]>([]);
  const [slideImageUrls, setSlideImageUrls] = useState<string[]>([]);

  // Annotation state
  const [annotations, setAnnotations] = useState<Map<string, Annotation[]>>(new Map());
  const [currentColor, setCurrentColor] = useState<string>('#ff0000');
  const [isDrawing, setIsDrawing] = useState(false);
  const [drawStart, setDrawStart] = useState<{ x: number; y: number } | null>(null);
  const [currentRect, setCurrentRect] = useState<Annotation | null>(null);
  const [drawMode, setDrawMode] = useState(false);
  const [annotationMode, setAnnotationMode] = useState<'rect' | 'text'>('rect');
  const [editingTextId, setEditingTextId] = useState<string | null>(null);
  const [draggingTextId, setDraggingTextId] = useState<string | null>(null);
  const [dragOffset, setDragOffset] = useState<{ x: number; y: number } | null>(null);
  const [resizingTextId, setResizingTextId] = useState<string | null>(null);
  const [resizeStart, setResizeStart] = useState<{ x: number; y: number; width: number; height: number } | null>(null);

  const officeDocxRef = useRef<HTMLDivElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const contentWrapperRef = useRef<HTMLDivElement>(null);

  const getContentCoordinates = (event: React.MouseEvent) => {
    const wrapper = contentWrapperRef.current;
    if (!wrapper) return null;

    const rect = wrapper.getBoundingClientRect();
    return {
      x: (event.clientX - rect.left) / previewZoom,
      y: (event.clientY - rect.top) / previewZoom,
    };
  };

  useEffect(() => {
    const handleDragStart = () => setIsDragging(true);
    const handleDragEnd = () => setIsDragging(false);

    document.addEventListener('mousedown', handleDragStart);
    document.addEventListener('mouseup', handleDragEnd);

    return () => {
      document.removeEventListener('mousedown', handleDragStart);
      document.removeEventListener('mouseup', handleDragEnd);
    };
  }, []);

  // Handle annotation drawing on content container
  const handleContentMouseDown = (e: React.MouseEvent) => {
    if (!drawMode) return;

    // 如果点击的是标注相关元素或工具栏，不创建新标注
    const target = e.target as HTMLElement;
    if (target.closest('.annotation-rect') || target.closest('.annotation-delete-btn') || target.closest('.annotation-resize-handle') || target.closest('.annotation-toolbar')) return;

    const coordinates = getContentCoordinates(e);
    if (!coordinates) return;
    const { x, y } = coordinates;

    // 文本框模式：点击放置，不拖拽绘制
    if (annotationMode === 'text') {
      const newId = createUuid();
      const newTextAnnotation: TextAnnotation = {
        id: newId,
        type: 'text',
        x,
        y,
        width: 200,
        height: 100,
        color: currentColor,
        text: '',
        fontSize: 14,
        zoom: previewZoom,
        owner_user_id: user?.id,
        owner_display_name: user?.display_name,
        is_owner: true,
      };
      
      if (selectedFile) {
        setAnnotations((prev) => {
          const newMap = new Map(prev);
          const fileAnnotations = newMap.get(selectedFile.path) || [];
          newMap.set(selectedFile.path, [...fileAnnotations, newTextAnnotation]);
          return newMap;
        });
        setEditingTextId(newId);
      }
      return;
    }

    // 矩形模式：拖拽绘制
    setIsDrawing(true);
    setDrawStart({ x, y });
    setCurrentRect({
      id: createUuid(), type: 'rect', x, y, width: 0, height: 0,
      color: currentColor, zoom: previewZoom, owner_user_id: user?.id,
      owner_display_name: user?.display_name, is_owner: true,
    });
  };

  const handleContentMouseMove = (e: React.MouseEvent) => {
    const coordinates = getContentCoordinates(e);
    if (!coordinates) return;
    const { x, y } = coordinates;

    // 处理文本框拖动
    if (draggingTextId !== null && dragOffset && selectedFile) {
      setAnnotations((prev) => {
        const newMap = new Map(prev);
        const fileAnnotations = newMap.get(selectedFile.path) || [];
        newMap.set(selectedFile.path, fileAnnotations.map((ann) => 
          ann.id === draggingTextId 
            ? { ...ann, x: x - dragOffset.x, y: y - dragOffset.y }
            : ann
        ));
        return newMap;
      });
      return;
    }

    // 处理文本框调整大小
    if (resizingTextId !== null && resizeStart && selectedFile) {
      const deltaX = x - resizeStart.x;
      const deltaY = y - resizeStart.y;
      setAnnotations((prev) => {
        const newMap = new Map(prev);
        const fileAnnotations = newMap.get(selectedFile.path) || [];
        newMap.set(selectedFile.path, fileAnnotations.map((ann) => 
          ann.id === resizingTextId 
            ? { ...ann, width: Math.max(50, resizeStart.width + deltaX), height: Math.max(30, resizeStart.height + deltaY) }
            : ann
        ));
        return newMap;
      });
      return;
    }

    // 处理矩形绘制
    if (!isDrawing || !drawStart) return;

    setCurrentRect((prev) => prev ? {
      ...prev,
      x: Math.min(drawStart.x, x),
      y: Math.min(drawStart.y, y),
      width: Math.abs(x - drawStart.x),
      height: Math.abs(y - drawStart.y),
    } : null);
  };

  const handleContentMouseUp = () => {
    // 结束文本框拖动或调整大小
    if (draggingTextId !== null) {
      setDraggingTextId(null);
      setDragOffset(null);
      return;
    }
    if (resizingTextId !== null) {
      setResizingTextId(null);
      setResizeStart(null);
      return;
    }

    if (!isDrawing || !currentRect || !selectedFile) {
      setIsDrawing(false);
      setDrawStart(null);
      setCurrentRect(null);
      return;
    }

    // Only save if rectangle is large enough
    if (currentRect.width > 5 && currentRect.height > 5) {
      setAnnotations((prev) => {
        const newMap = new Map(prev);
        const fileAnnotations = newMap.get(selectedFile.path) || [];
        newMap.set(selectedFile.path, [...fileAnnotations, currentRect]);
        return newMap;
      });
    }

    setIsDrawing(false);
    setDrawStart(null);
    setCurrentRect(null);
  };

  // 文本框拖动开始
  const handleTextMouseDown = (e: React.MouseEvent, annId: string) => {
    if (!drawMode) return; // 非标注模式下不允许拖动
    if (editingTextId === annId) return; // 编辑模式下不拖动
    e.stopPropagation();
    const coordinates = getContentCoordinates(e);
    if (!coordinates) return;
    const { x, y } = coordinates;

    const ann = annotations.get(selectedFile?.path || '')?.find(a => a.id === annId);
    if (ann && ann.type === 'text' && ann.is_owner !== false) {
      setDraggingTextId(annId);
      setDragOffset({ x: x - ann.x, y: y - ann.y });
    }
  };

  // 文本框调整大小开始
  const handleResizeMouseDown = (e: React.MouseEvent, annId: string) => {
    if (!drawMode) return; // 非标注模式下不允许调整大小
    e.stopPropagation();
    const coordinates = getContentCoordinates(e);
    if (!coordinates) return;
    const { x, y } = coordinates;

    const ann = annotations.get(selectedFile?.path || '')?.find(a => a.id === annId);
    if (ann && ann.type === 'text' && ann.is_owner !== false) {
      setResizingTextId(annId);
      setResizeStart({ x, y, width: ann.width, height: ann.height });
    }
  };

  const clearAnnotations = () => {
    if (!selectedFile) return;
    const filePath = selectedFile.path;
    modal.confirm({
      title: t('clearAnnotationsConfirmTitle'),
      content: t('clearAnnotationsConfirmContent'),
      okText: t('ok'),
      cancelText: t('cancel'),
      okType: 'danger',
      zIndex: 1100,
      onOk: async () => {
        setAnnotations((prev) => {
          const newMap = new Map(prev);
          const fileAnnotations = newMap.get(filePath) || [];
          newMap.set(filePath, fileAnnotations.filter((ann) => !ann.is_owner));
          return newMap;
        });

        try {
          const response = await do_request('/api/annotations/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ file_path: filePath, annotations: [] }),
          });
          if (!response.ok) console.error('Failed to clear annotations');
        } catch (error) {
          console.error('Failed to clear annotations:', error);
        }
      },
    });
  };

  const deleteAnnotation = async (annId: string) => {
    if (!selectedFile) return;
    const target = (annotations.get(selectedFile.path) || []).find((ann) => ann.id === annId);
    if (!target?.is_owner) return;
    
    // 从前端状态中删除
    setAnnotations((prev) => {
      const newMap = new Map(prev);
      const fileAnnotations = newMap.get(selectedFile.path) || [];
      newMap.set(selectedFile.path, fileAnnotations.filter(a => a.id !== annId));
      return newMap;
    });
    
    // 从后端JSON文件中删除
    try {
      const response = await do_request('/api/annotations/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          file_path: selectedFile.path,
          annotation_id: annId
        })
      });
      
      if (!response.ok) {
        console.error('Failed to delete annotation from file');
      }
    } catch (error) {
      console.error('Failed to delete annotation:', error);
    }
  };

  const saveAnnotations = async () => {
    if (!selectedFile) return;
    
    const fileAnnotations = annotations.get(selectedFile.path) || [];
    if (fileAnnotations.length === 0) {
      return;
    }

    try {
      const response = await do_request('/api/annotations/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          file_path: selectedFile.path,
          annotations: fileAnnotations
        })
      });

      if (!response.ok) {
        console.error('Failed to auto-save annotations');
      }
    } catch (error) {
      console.error('Failed to auto-save annotations:', error);
    }
  };

  const loadAnnotations = async (filePath: string) => {
    try {
      const response = await do_request(`/api/annotations/load?file_path=${encodeURIComponent(filePath)}`);
      
      if (response.ok) {
        const data = await response.json();
        if (data.success && Array.isArray(data.annotations)) {
          setAnnotations((prev) => {
            const newMap = new Map(prev);
            newMap.set(filePath, data.annotations);
            return newMap;
          });
        }
      }
    } catch (error) {
      console.error('Failed to load annotations:', error);
    }
  };

  useEffect(() => {
    const reload = () => {
      if (selectedFile) void loadAnnotations(selectedFile.path);
    };
    window.addEventListener('kng:annotation-visibility-changed', reload);
    return () => window.removeEventListener('kng:annotation-visibility-changed', reload);
  }, [selectedFile]);

  // 自动保存标注
  useEffect(() => {
    if (!selectedFile) return;
    
    const fileAnnotations = annotations.get(selectedFile.path) || [];
    if (fileAnnotations.length > 0) {
      const timer = setTimeout(() => {
        saveAnnotations();
      }, 500); // 延迟500ms，避免频繁保存
      
      return () => clearTimeout(timer);
    }
  }, [annotations, selectedFile]);

  const resetOfficeState = () => {
    slideImageUrls.forEach((url) => URL.revokeObjectURL(url));
    setSlideImageUrls([]);
    setOfficeKind(null);
    setOfficeLoading(false);
    setOfficeError('');
    setOfficeApproxText('');
    setOfficeSheets([]);
    setActiveSheetIndex(0);
    setOfficeRowLimits({});
    setSheetLocation(null);
    setOfficeSlides([]);
    if (officeDocxRef.current) {
      officeDocxRef.current.innerHTML = '';
    }
  };

  const waitForDocxContainer = async (): Promise<boolean> => {
    for (let i = 0; i < 8; i += 1) {
      if (officeDocxRef.current) {
        return true;
      }
      await waitForNextFrame();
    }
    return false;
  };

  const renderOfficePreview = async (fileUrl: string, kind: OfficeKind) => {
    setOfficeLoading(true);
    setOfficeError('');
    setOfficeApproxText('');
    setOfficeSheets([]);
    setOfficeSlides([]);
    if (officeDocxRef.current) {
      officeDocxRef.current.innerHTML = '';
    }

    try {
      const response = await do_request(fileUrl);
      if (!response.ok) {
        throw new Error(`Failed to load file content: ${response.status}`);
      }

      const buffer = await response.arrayBuffer();

      if (kind === 'docx') {
        const containerReady = await waitForDocxContainer();
        if (!containerReady || !officeDocxRef.current) {
          throw new Error('DOCX preview container not ready.');
        }

        await renderAsync(buffer, officeDocxRef.current, undefined, {
          inWrapper: true,
          ignoreHeight: false,
          ignoreWidth: false,
        });
        return;
      }

      if (kind === 'xlsx' || kind === 'xls') {
        const workbook = XLSX.read(buffer, { type: 'array' });
        const sheets: SheetData[] = workbook.SheetNames.map((name) => {
          const sheet = workbook.Sheets[name];
          const rows = XLSX.utils.sheet_to_json<(string | number | boolean | null)[]>(sheet, {
            header: 1,
            raw: false,
            defval: '',
          })
            .map((row) => row.map((cell) => String(cell ?? '')));

          return { name, rows };
        });

        setOfficeSheets(sheets);
        setActiveSheetIndex(0);
        setOfficeRowLimits({});
        setSheetLocation(null);
        return;
      }

      if (kind === 'pptx') {
        const zip = await JSZip.loadAsync(buffer);
        const themeColors = await parseThemeColorMap(zip);

        let slideWidth = 9144000;
        let slideHeight = 6858000;

        const presentationFile = zip.files['ppt/presentation.xml'];
        if (presentationFile) {
          const presentationXml = await presentationFile.async('text');
          const presentationDoc = new DOMParser().parseFromString(presentationXml, 'application/xml');
          const sldSz = getFirstByLocalName(presentationDoc, 'sldSz');
          if (sldSz) {
            const cx = Number(sldSz.getAttribute('cx') || 0);
            const cy = Number(sldSz.getAttribute('cy') || 0);
            if (cx > 0 && cy > 0) {
              slideWidth = cx;
              slideHeight = cy;
            }
          }
        }

        const slideKeys = Object.keys(zip.files)
          .filter((k) => /^ppt\/slides\/slide\d+\.xml$/.test(k))
          .sort((a, b) => {
            const aNum = Number((a.match(/slide(\d+)\.xml$/) || [])[1] || 0);
            const bNum = Number((b.match(/slide(\d+)\.xml$/) || [])[1] || 0);
            return aNum - bNum;
          });

        const slides: SlideData[] = [];
        const imageUrls: string[] = [];

        for (let i = 0; i < slideKeys.length; i += 1) {
          const slidePath = slideKeys[i];
          const xml = await zip.files[slidePath].async('text');
          const slideDoc = new DOMParser().parseFromString(xml, 'application/xml');
          const relMap = await parseSlideRelationships(zip, slidePath);

          const slideLayoutPath = Object.values(relMap).find((target) => target.startsWith('ppt/slideLayouts/'));
          let placeholderMap: PlaceholderRectMap | undefined;
          if (slideLayoutPath && zip.files[slideLayoutPath]) {
            const layoutXml = await zip.files[slideLayoutPath].async('text');
            const layoutDoc = new DOMParser().parseFromString(layoutXml, 'application/xml');
            placeholderMap = parsePlaceholderRectMap(layoutDoc);
          }

          const cSld = getFirstByLocalName(slideDoc, 'cSld');
          const bg = getFirstByLocalName(cSld || slideDoc, 'bg');
          const bgPr = getFirstByLocalName(bg || slideDoc, 'bgPr');
          const slideBackgroundColor = parseColor(getDirectChildByLocalName(bgPr, 'solidFill'), themeColors);

          const elements: SlideElement[] = [];
          const spShapes = getElementsByLocalName(slideDoc, 'sp');

          spShapes.forEach((spNode, idx) => {
            const textEl = parseTextElement(spNode, `text-${i}-${idx}`, placeholderMap, themeColors);
            if (textEl) {
              elements.push(textEl);
            } else {
              const rect = resolveShapeRect(spNode, placeholderMap);
              if (!rect) {
                return;
              }

              const spPr = getFirstByLocalName(spNode, 'spPr');
              const solidFill = getDirectChildByLocalName(spPr, 'solidFill');
              const ln = getDirectChildByLocalName(spPr, 'ln');
              const fillColor = parseColor(solidFill, themeColors);
              const borderColor = parseColor(ln, themeColors);
              const borderWidth = ln ? Number(ln.getAttribute('w') || 0) / 12700 : undefined;

              if (!fillColor && !borderColor) {
                return;
              }

              elements.push({
                type: 'shape',
                id: `shape-${i}-${idx}`,
                ...rect,
                backgroundColor: fillColor,
                borderColor,
                borderWidth,
              });
            }
          });

          const picShapes = getElementsByLocalName(slideDoc, 'pic');
          for (let j = 0; j < picShapes.length; j += 1) {
            const picNode = picShapes[j];
            const rect = parsePptxShapeRect(picNode);
            if (!rect) continue;

            const blip = getFirstByLocalName(picNode, 'blip');
            const embedId = blip?.getAttribute('r:embed') || blip?.getAttributeNS('http://schemas.openxmlformats.org/officeDocument/2006/relationships', 'embed');
            if (!embedId || !relMap[embedId]) continue;

            const imagePath = relMap[embedId];
            const imageFile = zip.files[imagePath];
            if (!imageFile) continue;

            const imageBlob = await imageFile.async('blob');
            const imageUrl = URL.createObjectURL(imageBlob);
            imageUrls.push(imageUrl);

            elements.push({
              type: 'image',
              id: `image-${i}-${j}`,
              ...rect,
              src: imageUrl,
            });
          }

          const title = elements.find((el) => el.type === 'text')?.paragraphs[0]?.text || `Slide ${i + 1}`;

          slides.push({
            index: i + 1,
            title,
            width: slideWidth,
            height: slideHeight,
            backgroundColor: slideBackgroundColor,
            elements,
          });
        }

        setSlideImageUrls(imageUrls);
        setOfficeSlides(slides);
        return;
      }

      // legacy .doc / .ppt fallback (approximate text preview)
      setOfficeApproxText(extractReadableTextFromBuffer(buffer));
    } catch (error) {
      console.error('Failed to render office preview', error);
      setOfficeError(error instanceof Error ? error.message : 'Failed to render office file.');
    } finally {
      setOfficeLoading(false);
    }
  };

  useEffect(() => {
    let cancelled = false;

    const loadFileContent = async (file?: FileInfo & { path: string } | null) => {
      try {
        resetOfficeState();

        if (!file) {
          setPreviewContent('');
          setPreviewType('');
          return;
        }

        if (file.is_dir) {
          return;
        }

        const response: PreviewResponse = await apiService.getPreview(file.path);
        if (cancelled) return;

        const ext = file.name.split('.').pop()?.toLowerCase() || '';
        const inferredOffice = isOfficeExt(ext) ? ext : null;
        const kind = (response.office_kind && isOfficeExt(response.office_kind))
          ? response.office_kind
          : inferredOffice;

        const shouldUseOfficeRenderer = (response.type === 'office' || response.type === 'unknown')
          && !!kind
          && !!response.url;

        if (response.type === 'text') {
          setPreviewContent(response.content || '');
          setPreviewType('text');
        } else if (response.type === 'html') {
          setPreviewContent(response.content || '');
          setPreviewType('html');
        } else if (response.type === 'pdf' || response.type === 'image') {
          setPreviewContent(response.url || '');
          setPreviewType(response.type);
        } else if (shouldUseOfficeRenderer) {
          setPreviewType('office');
          setPreviewContent(response.url || '');
          setOfficeKind(kind);
          await renderOfficePreview(response.url!, kind);
        } else if (response.type === 'error') {
          setPreviewContent(t('cannotPreview') + response.message || t('unknownError'));
          setPreviewType('error');
        } else {
          setPreviewContent(response.message || t('unknownPreviewType', { type: response.type }));
          setPreviewType('unknown');
        }

        // 自动加载标注
        await loadAnnotations(file.path);
      } catch (error) {
        console.error('Failed to load file content', error);
        setPreviewContent(t('errorLoadingContent'));
        setPreviewType('error');
      }
    };

    loadFileContent(selectedFile);
    return () => {
      cancelled = true;
    };
  }, [selectedFile]);

  // Locate a retrieved DOCX chunk in the rendered document. Page numbers are
  // retained only as a fallback because Office pagination varies by renderer.
  useEffect(() => {
    if (
      !selectedFile ||
      selectedFile.path !== targetPageFilePath ||
      previewType === 'pdf' ||
      (previewType === 'office' && (officeKind === 'xlsx' || officeKind === 'xls')) ||
      officeLoading
    ) return;

    const pageNumber = targetPageNumber && targetPageNumber > 0
      ? targetPageNumber
      : 1;

    const timer = window.setTimeout(() => {
      let target: HTMLElement | null = null;

      if (previewType === 'office' && officeKind === 'docx') {
        const docxContainer = officeDocxRef.current;
        const snippets = buildSearchSnippets(targetChunkContent || '');
        if (docxContainer && snippets.length) {
          const selector = 'p, li, td, th, h1, h2, h3, h4, h5, h6';
          const blocks = Array.from(
            docxContainer.querySelectorAll<HTMLElement>(selector)
          ).filter((element) => !element.querySelector(selector));
          const searchableBlocks = blocks
            .map((element) => ({
              element,
              text: normalizeSearchText(element.textContent || ''),
            }))
            .filter(({ text }) => text.length > 0);

          let combinedText = '';
          const blockOffsets = searchableBlocks.map(({ element, text }) => {
            const start = combinedText.length;
            combinedText += text;
            return { element, start, end: combinedText.length };
          });
          const match = findTextMatch(combinedText, snippets);
          if (match) {
            target = blockOffsets.find(
              ({ start, end }) => match.offset >= start && match.offset < end
            )?.element || null;
          }
        }

        if (!target) {
          const pages = docxContainer?.querySelectorAll<HTMLElement>(
            '.docx-wrapper > section, section.docx'
          );
          if (pages?.length) {
            target = pages[Math.min(pageNumber, pages.length) - 1];
          }
        }
      } else if (previewType === 'office' && officeKind === 'pptx') {
        const slideNumber = Math.min(pageNumber, Math.max(officeSlides.length, 1));
        target = containerRef.current?.querySelector<HTMLElement>(
          `[data-slide-number="${slideNumber}"]`
        ) || null;
      }

      if (target) {
        officeDocxRef.current
          ?.querySelector('.chunk-location-target')
          ?.classList.remove('chunk-location-target');
        target.classList.add('chunk-location-target');
        target.scrollIntoView({ block: 'center' });
        window.setTimeout(() => target?.classList.remove('chunk-location-target'), 1800);
      } else {
        // Text, HTML, images and spreadsheets do not expose stable pages.
        // Opening their chunk therefore means showing the document from the top.
        containerRef.current?.scrollTo({ top: 0, left: 0 });
      }
    }, 0);

    return () => window.clearTimeout(timer);
  }, [
    selectedFile,
    targetPageFilePath,
    previewType,
    officeKind,
    officeLoading,
    officeSlides.length,
    targetPageNumber,
    targetChunkContent,
    targetPageRequestId,
  ]);

  // XLS/XLSX chunks are generated per data row in the form
  // "<sheet> row=N <column>=<value>". Prefer that stable row marker, then
  // fall back to normalized text matching across every sheet.
  useEffect(() => {
    if (
      !selectedFile ||
      selectedFile.path !== targetPageFilePath ||
      previewType !== 'office' ||
      (officeKind !== 'xlsx' && officeKind !== 'xls') ||
      officeLoading ||
      !targetChunkContent ||
      !officeSheets.length
    ) return;

    const timer = window.setTimeout(() => {
      const source = targetChunkContent.trim();
      const normalizedSource = normalizeSearchText(source);
      let location: Omit<SheetLocation, 'requestId'> | null = null;

    const findCellIndex = (row: string[]): number | null => {
      let bestIndex: number | null = null;
      let bestLength = 0;
      row.forEach((cell, cellIndex) => {
        const normalizedCell = normalizeSearchText(cell);
        if (
          normalizedCell.length >= 3 &&
          normalizedSource.includes(normalizedCell) &&
          normalizedCell.length > bestLength
        ) {
          bestIndex = cellIndex;
          bestLength = normalizedCell.length;
        }
      });
      return bestIndex;
    };

    // Fast and exact path for chunks produced by _format_tabular_row_text().
    for (let sheetIndex = 0; sheetIndex < officeSheets.length; sheetIndex += 1) {
      const sheet = officeSheets[sheetIndex];
      const marker = `${sheet.name} row=`;
      const markerOffset = source.toLocaleLowerCase().indexOf(marker.toLocaleLowerCase());
      if (markerOffset < 0) continue;
      const rowNumberText = source.slice(markerOffset + marker.length).match(/^\d+/)?.[0];
      const rowIndex = rowNumberText ? Number(rowNumberText) : -1;
      if (rowIndex > 0 && rowIndex < sheet.rows.length) {
        location = {
          sheetIndex,
          rowIndex,
          cellIndex: findCellIndex(sheet.rows[rowIndex]),
        };
        break;
      }
    }

    if (!location) {
      const candidates: Array<{
        sheetIndex: number;
        rowIndex: number;
        normalizedText: string;
      }> = [];

      officeSheets.forEach((sheet, sheetIndex) => {
        const headers = sheet.rows[0] || [];
        for (let rowIndex = 1; rowIndex < sheet.rows.length; rowIndex += 1) {
          const row = sheet.rows[rowIndex];
          const parts = row
            .map((cell, cellIndex) => {
              const value = cell.trim();
              if (!value) return '';
              const header = (headers[cellIndex] || '').trim();
              return header ? `${header}=${value}` : value;
            })
            .filter(Boolean);
          const backendStyle = `${sheet.name} row=${rowIndex} ${parts.join(' | ')}`;
          candidates.push({
            sheetIndex,
            rowIndex,
            normalizedText:
              normalizeSearchText(backendStyle) +
              normalizeSearchText(row.join(' ')),
          });
        }
      });

      const snippets = buildSearchSnippets(source);
      outer:
      for (const snippet of snippets) {
        for (const candidate of candidates) {
          if (!candidate.normalizedText.includes(snippet.text)) continue;
          const row = officeSheets[candidate.sheetIndex].rows[candidate.rowIndex];
          location = {
            sheetIndex: candidate.sheetIndex,
            rowIndex: candidate.rowIndex,
            cellIndex: findCellIndex(row),
          };
          break outer;
        }
      }
    }

      if (!location) {
        setSheetLocation(null);
        containerRef.current?.scrollTo({ top: 0, left: 0 });
        return;
      }

      setActiveSheetIndex(location.sheetIndex);
      setOfficeRowLimits((current) => ({
        ...current,
        [location.sheetIndex]: Math.max(
          current[location.sheetIndex] || 300,
          location.rowIndex + 30
        ),
      }));
      setSheetLocation({
        ...location,
        requestId: targetPageRequestId || 0,
      });
    }, 0);

    return () => window.clearTimeout(timer);
  }, [
    officeLoading,
    officeSheets,
    officeKind,
    previewType,
    selectedFile,
    targetChunkContent,
    targetPageFilePath,
    targetPageRequestId,
  ]);

  useEffect(() => {
    if (!sheetLocation || activeSheetIndex !== sheetLocation.sheetIndex) return;
    const timer = window.setTimeout(() => {
      const target = containerRef.current?.querySelector<HTMLElement>(
        `[data-sheet-row="${sheetLocation.rowIndex}"]`
      );
      target?.scrollIntoView({ block: 'center', inline: 'nearest' });
    }, 0);
    return () => window.clearTimeout(timer);
  }, [activeSheetIndex, officeRowLimits, sheetLocation]);

  const activeSheet = officeSheets[activeSheetIndex];

  return (
    <div className="file-preview-container">
      <div className="editor-tabs">
        {openFiles.map(file => (
          <div
            key={file.path}
            className={`editor-tab ${file.path === activeFilePath ? 'active' : ''}`}
            onClick={() => onTabClick(file.path)}
          >
            <span className="tab-title">{file.name}</span>
            <CloseOutlined
              className="tab-close"
              onClick={e => { e.stopPropagation(); onTabClose(file.path); }}
            />
          </div>
        ))}
      </div>

      <div
        id="file-content"
        className="file-content"
        ref={containerRef}
        onMouseDown={handleContentMouseDown}
        onMouseMove={handleContentMouseMove}
        onMouseUp={handleContentMouseUp}
        onMouseLeave={handleContentMouseUp}
      >
        {selectedFile ? (
          <>
            <div
              ref={contentWrapperRef}
              className={`content-wrapper ${previewType === 'pdf' ? 'content-wrapper-pdf' : ''}`}
              style={{ zoom: previewZoom }}
            >
            {previewType === 'pdf' && previewContent && (
              <PdfDocumentPreview
                key={previewContent}
                fileUrl={previewContent}
                targetPageNumber={selectedFile.path === targetPageFilePath ? targetPageNumber : null}
                targetText={selectedFile.path === targetPageFilePath ? targetChunkContent : null}
                targetPageRequestId={targetPageRequestId}
              />
            )}

            {previewType === 'image' && previewContent && (
              <ImageDocumentPreview
                key={previewContent}
                fileUrl={previewContent}
                alt={t('contentPreview')}
                disablePointerEvents={isDragging || drawMode}
              />
            )}

            <div id="preview-text" style={{ display: previewType === 'text' ? 'block' : 'none' }}>
              <pre style={{ margin: 0, wordWrap: 'break-word', whiteSpace: 'pre-wrap', padding: '10px' }}>{previewContent}</pre>
            </div>

            <div id="preview-html" style={{ display: previewType === 'html' ? 'block' : 'none', padding: '10px' }}>
              <div dangerouslySetInnerHTML={{ __html: previewContent }} />
            </div>

            <div id="preview-office" className="file-office-preview" style={{ display: previewType === 'office' ? 'block' : 'none' }}>
              <div className="office-preview-header">
                <h3>Office Preview ({(officeKind || '').toUpperCase() || 'UNKNOWN'})</h3>
              </div>

              {officeLoading && <div className="office-loading">Rendering office file...</div>}
              {officeError && <div className="office-error">{officeError}</div>}

              {officeKind === 'docx' && (
                <div ref={officeDocxRef} className="office-docx-container" />
              )}

              {!officeLoading && !officeError && (officeKind === 'xlsx' || officeKind === 'xls') && (
                <div className="office-sheet-wrapper">
                  <div className="office-sheet-tabs">
                    {officeSheets.map((sheet, idx) => (
                      <button
                        key={sheet.name}
                        className={idx === activeSheetIndex ? 'active' : ''}
                        onClick={() => setActiveSheetIndex(idx)}
                      >
                        {sheet.name}
                      </button>
                    ))}
                  </div>
                  <div className="office-table-wrap">
                    <table className="office-table">
                      <tbody>
                        {(activeSheet?.rows || [])
                          .slice(0, officeRowLimits[activeSheetIndex] || 300)
                          .map((row, rowIndex) => (
                          <tr
                            key={`${activeSheet?.name || 'sheet'}-${rowIndex}`}
                            data-sheet-row={rowIndex}
                            className={
                              sheetLocation?.sheetIndex === activeSheetIndex &&
                              sheetLocation.rowIndex === rowIndex
                                ? 'sheet-location-target'
                                : undefined
                            }
                          >
                            {row.map((cell, cellIndex) => (
                              <td
                                key={`${rowIndex}-${cellIndex}`}
                                data-sheet-cell={cellIndex}
                                className={
                                  sheetLocation?.sheetIndex === activeSheetIndex &&
                                  sheetLocation.rowIndex === rowIndex &&
                                  sheetLocation.cellIndex === cellIndex
                                    ? 'sheet-cell-location-target'
                                    : undefined
                                }
                              >
                                {cell}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {(activeSheet?.rows.length || 0) > (officeRowLimits[activeSheetIndex] || 300) && (
                      <button
                        className="office-load-more"
                        onClick={() => setOfficeRowLimits((current) => ({
                          ...current,
                          [activeSheetIndex]: (current[activeSheetIndex] || 300) + 300,
                        }))}
                      >
                        Load 300 more rows
                      </button>
                    )}
                  </div>
                </div>
              )}

              {!officeLoading && !officeError && officeKind === 'pptx' && (
                <div className="office-slides">
                  {officeSlides.map((slide) => (
                    <div
                      key={slide.index}
                      className="office-slide-card"
                      data-slide-number={slide.index}
                    >
                      <div className="office-slide-header">Slide {slide.index}</div>
                      <div
                        className="office-slide-canvas"
                        style={{
                          position: 'relative',
                          width: '100%',
                          paddingBottom: `${(slide.height / slide.width) * 100}%`,
                          backgroundColor: slide.backgroundColor || '#fff',
                          border: '1px solid #ddd',
                          overflow: 'hidden',
                        }}
                      >
                        <div
                          style={{
                            position: 'absolute',
                            top: 0,
                            left: 0,
                            width: '100%',
                            height: '100%',
                          }}
                        >
                          {slide.elements.map((el) => {
                            const leftPct = (el.x / slide.width) * 100;
                            const topPct = (el.y / slide.height) * 100;
                            const widthPct = (el.width / slide.width) * 100;
                            const heightPct = (el.height / slide.height) * 100;

                            if (el.type === 'text') {
                              return (
                                <div
                                  key={el.id}
                                  className="office-slide-text"
                                  style={{
                                    position: 'absolute',
                                    left: `${leftPct}%`,
                                    top: `${topPct}%`,
                                    width: `${widthPct}%`,
                                    height: `${heightPct}%`,
                                    textAlign: el.align || 'left',
                                    overflow: 'hidden',
                                    padding: '2%',
                                    boxSizing: 'border-box',
                                    backgroundColor: el.backgroundColor,
                                    border: el.borderWidth ? `${el.borderWidth}px solid ${el.borderColor || '#000'}` : undefined,
                                  }}
                                >
                                  {el.paragraphs.map((para, pIdx) => (
                                    <div
                                      key={pIdx}
                                      style={{
                                        marginBottom: '0.3em',
                                        fontSize: para.fontSize ? `${para.fontSize}pt` : `${Math.max(10, el.height / 20)}px`,
                                        fontWeight: para.bold ? 'bold' : 'normal',
                                        fontStyle: para.italic ? 'italic' : 'normal',
                                        textDecoration: para.underline ? 'underline' : 'none',
                                        color: para.color || '#000',
                                        paddingLeft: para.isBullet ? `${(para.bulletLevel || 0) * 20 + 20}px` : '0',
                                      }}
                                    >
                                      {para.isBullet && '• '}
                                      {para.text}
                                    </div>
                                  ))}
                                </div>
                              );
                            }

                            if (el.type === 'shape') {
                              return (
                                <div
                                  key={el.id}
                                  className="office-slide-shape"
                                  style={{
                                    position: 'absolute',
                                    left: `${leftPct}%`,
                                    top: `${topPct}%`,
                                    width: `${widthPct}%`,
                                    height: `${heightPct}%`,
                                    backgroundColor: el.backgroundColor,
                                    border: el.borderWidth ? `${el.borderWidth}px solid ${el.borderColor || '#000'}` : undefined,
                                  }}
                                />
                              );
                            }

                            if (el.type === 'image') {
                              return (
                                <img
                                  key={el.id}
                                  src={el.src}
                                  alt=""
                                  className="office-slide-image"
                                  style={{
                                    position: 'absolute',
                                    left: `${leftPct}%`,
                                    top: `${topPct}%`,
                                    width: `${widthPct}%`,
                                    height: `${heightPct}%`,
                                    objectFit: 'contain',
                                  }}
                                />
                              );
                            }

                            return null;
                          })}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {!officeLoading && !officeError && (officeKind === 'doc' || officeKind === 'ppt') && (
                <pre className="office-approx-text">{officeApproxText}</pre>
              )}
            </div>

            <div
              id="preview-error"
              style={{
                display: previewType === 'error' ? 'block' : 'none',
                width: '100%',
                padding: '10px',
                color: '#ff4d4f',
                fontStyle: 'italic',
              }}
            >
              {previewContent}
            </div>

            <div
              id="preview-unknown"
              style={{
                display: previewType === 'unknown' ? 'block' : 'none',
                width: '100%',
                textAlign: 'center',
                paddingTop: '50px',
                color: '#888',
              }}
            >
              {previewContent || t('noPreviewForType')}
            </div>

            {/* Annotation overlay */}
            <div className="annotation-layer">
              {(annotations.get(selectedFile.path) || [])
                .filter((ann) => Math.abs((ann.zoom ?? 1) - previewZoom) < 0.001)
                .map((ann) => (
                <div
                  key={ann.id}
                  title={`由 ${ann.owner_display_name || '历史用户'} 标注`}
                  className={`annotation-rect ${ann.type === 'text' ? 'annotation-text' : ''} ${draggingTextId === ann.id ? 'dragging' : ''} ${!drawMode ? 'view-only' : ''} ${ann.is_owner ? 'own-annotation' : 'foreign-annotation'}`}
                  style={{
                    left: ann.x,
                    top: ann.y,
                    width: ann.width,
                    height: ann.height,
                    borderColor: ann.color,
                    backgroundColor: ann.type === 'text' ? '#ffffff' : ann.color + '20',
                    cursor: drawMode && ann.is_owner && ann.type === 'text' && editingTextId !== ann.id ? 'move' : 'default',
                  }}
                >
                  <span className="annotation-owner">
                    {ann.is_owner ? '我的标注' : `${ann.owner_display_name || '历史用户'}的标注`}
                  </span>
                  {ann.type === 'text' && editingTextId === ann.id ? (
                    <>
                      <div className="annotation-text-toolbar">
                        <button
                          className="annotation-fontsize-btn"
                          onMouseDown={(e) => {
                            e.stopPropagation();
                            e.preventDefault(); // 防止 textarea 失去焦点
                          }}
                          onClick={(e) => {
                            e.stopPropagation();
                            setAnnotations((prev) => {
                              const newMap = new Map(prev);
                              const fileAnnotations = newMap.get(selectedFile.path) || [];
                              newMap.set(selectedFile.path, fileAnnotations.map((a) => {
                                if (a.id === ann.id && a.type === 'text') {
                                  const ta = a as TextAnnotation;
                                  return { ...ta, fontSize: Math.max(10, ta.fontSize - 2) };
                                }
                                return a;
                              }));
                              return newMap;
                            });
                          }}
                          title="缩小字号"
                        >
                          A-
                        </button>
                        <button
                          className="annotation-fontsize-btn"
                          onMouseDown={(e) => {
                            e.stopPropagation();
                            e.preventDefault(); // 防止 textarea 失去焦点
                          }}
                          onClick={(e) => {
                            e.stopPropagation();
                            setAnnotations((prev) => {
                              const newMap = new Map(prev);
                              const fileAnnotations = newMap.get(selectedFile.path) || [];
                              newMap.set(selectedFile.path, fileAnnotations.map((a) => {
                                if (a.id === ann.id && a.type === 'text') {
                                  const ta = a as TextAnnotation;
                                  return { ...ta, fontSize: Math.min(72, ta.fontSize + 2) };
                                }
                                return a;
                              }));
                              return newMap;
                            });
                          }}
                          title="增大字号"
                        >
                          A+
                        </button>
                      </div>
                      <textarea
                        className="annotation-text-input"
                        autoFocus
                        value={ann.text}
                        onChange={(e) => {
                          const newText = e.target.value;
                          setAnnotations((prev) => {
                            const newMap = new Map(prev);
                            const fileAnnotations = newMap.get(selectedFile.path) || [];
                            newMap.set(selectedFile.path, fileAnnotations.map((a) => a.id === ann.id ? { ...a, text: newText } : a));
                            return newMap;
                          });
                        }}
                        onClick={(e) => e.stopPropagation()}
                        onMouseDown={(e) => e.stopPropagation()}
                        onBlur={() => {
                          // 延迟执行，让按钮的 onClick 先触发
                          setTimeout(() => {
                            setEditingTextId((currentId) => {
                              // 如果当前编辑的 ID 已经不是 ann.id，说明已经切换了
                              if (currentId !== ann.id) return currentId;
                              return null;
                            });
                          }, 100);
                        }}
                        onKeyDown={(e) => {
                          if (e.key === 'Escape') {
                            (e.target as HTMLTextAreaElement).blur();
                          }
                        }}
                        style={{ borderColor: ann.color, fontSize: ann.fontSize }}
                      />
                    </>
                  ) : ann.type === 'text' ? (
                    <>
                      <div
                        className="annotation-text-content"
                        onMouseDown={(e) => handleTextMouseDown(e, ann.id)}
                        onDoubleClick={(e) => {
                          if (!drawMode || !ann.is_owner) return;
                          e.stopPropagation();
                          setEditingTextId(ann.id);
                        }}
                        style={{ fontSize: ann.fontSize }}
                      >
                        {ann.text}
                      </div>
                      <div
                        className="annotation-resize-handle"
                        onMouseDown={(e) => handleResizeMouseDown(e, ann.id)}
                      />
                    </>
                  ) : null}
                  {ann.is_owner && (
                    <div
                      className="annotation-delete-btn"
                      onMouseDown={(e) => e.stopPropagation()}
                      onClick={(e) => {
                        e.stopPropagation();
                        if (!drawMode) return;
                        deleteAnnotation(ann.id);
                      }}
                    >
                      ×
                    </div>
                  )}
                </div>
              ))}
              {currentRect && (
                <div
                  className="annotation-rect annotation-rect-drawing"
                  style={{
                    left: currentRect.x,
                    top: currentRect.y,
                    width: currentRect.width,
                    height: currentRect.height,
                    borderColor: currentRect.color,
                    backgroundColor: currentRect.color + '20',
                  }}
                />
              )}
            </div>
            </div>

            {false && <>
            {/* Legacy in-content toolbars retained temporarily for source compatibility; never rendered. */}
            <div className="annotation-toolbar">
              <div className="annotation-toolbar-header">标注工具</div>
              <div className="annotation-colors">
                {ANNOTATION_COLORS.map((color) => (
                  <div
                    key={color}
                    className={`annotation-color-btn ${currentColor === color ? 'active' : ''}`}
                    style={{ backgroundColor: color }}
                    onClick={(e) => {
                      e.stopPropagation();
                      setCurrentColor(color);
                      setDrawMode(true);
                    }}
                  />
                ))}
              </div>
              <div className="annotation-toolbar-actions">
                <button
                  className={`annotation-type-btn ${annotationMode === 'rect' ? 'active' : ''}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    setAnnotationMode('rect');
                  }}
                  title="矩形标注"
                >
                  ▭
                </button>
                <button
                  className={`annotation-type-btn ${annotationMode === 'text' ? 'active' : ''}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    setAnnotationMode('text');
                  }}
                  title="文本框标注"
                >
                  T
                </button>
                <button
                  className={`annotation-mode-btn ${drawMode ? 'active' : ''}`}
                  onMouseDown={(e) => e.stopPropagation()}
                  onClick={(e) => {
                    e.stopPropagation();
                    setDrawMode(!drawMode);
                  }}
                  title={drawMode ? '退出标注模式' : '进入标注模式'}
                >
                  {drawMode ? '✓' : '✎'}
                </button>
                <button
                  className="annotation-clear-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    void clearAnnotations();
                  }}
                  title="清除所有标注"
                >
                  <ClearOutlined />
                </button>
              </div>
            </div>
            <div className="preview-zoom-toolbar" onMouseDown={(e) => e.stopPropagation()}>
              <button onClick={() => setPreviewZoom((zoom) => Math.max(0.1, Number((zoom - 0.1).toFixed(2))))} title="缩小 10%">−</button>
              <button onClick={() => setPreviewZoom(1)} title="恢复 100%">{Math.round(previewZoom * 100)}%</button>
              <button onClick={() => setPreviewZoom((zoom) => Math.min(2, Number((zoom + 0.1).toFixed(2))))} title="放大 10%">+</button>
            </div>
            </>}
          </>
        ) : (
          <div id="preview-message" className="preview-message">
            {t('selectFileToPreview')}
          </div>
        )}
      </div>
      {selectedFile && (
        <>
          <div className="file-preview-floating-toolbar">
            <div className="annotation-toolbar-header">标注工具</div>
            <div className="annotation-colors">
              {ANNOTATION_COLORS.map((color) => (
                <button
                  key={color}
                  className={`annotation-color-btn ${currentColor === color ? 'active' : ''}`}
                  style={{ backgroundColor: color }}
                  onClick={() => setCurrentColor(color)}
                  title="选择标注颜色"
                />
              ))}
            </div>
            <div className="annotation-toolbar-actions">
              <button className={annotationMode === 'rect' ? 'active' : ''} onClick={() => setAnnotationMode('rect')} title="矩形标注">▢</button>
              <button className={annotationMode === 'text' ? 'active' : ''} onClick={() => setAnnotationMode('text')} title="文本标注">T</button>
              <button
                className={`annotation-mode ${drawMode ? 'active' : ''}`}
                onClick={() => setDrawMode((enabled) => !enabled)}
                title={drawMode ? '退出标注模式' : '进入标注模式'}
              >
                {drawMode ? '标注中' : '进入标注'}
              </button>
              <button className="clear" onClick={() => void clearAnnotations()} title="清除所有标注"><ClearOutlined /></button>
            </div>
          </div>
          <div className="file-preview-floating-zoom">
            <button onClick={() => setPreviewZoom((zoom) => Math.max(0.1, Number((zoom - 0.1).toFixed(2))))} title="缩小 10%">−</button>
            <button onClick={() => setPreviewZoom(1)} title="恢复 100%">{Math.round(previewZoom * 100)}%</button>
            <button onClick={() => setPreviewZoom((zoom) => Math.min(2, Number((zoom + 0.1).toFixed(2))))} title="放大 10%">+</button>
          </div>
        </>
      )}
    </div>
  );
};

export default FilePreview;
