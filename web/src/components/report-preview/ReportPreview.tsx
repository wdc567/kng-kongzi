import React, { useEffect, useRef, useState } from 'react';
import { renderAsync } from 'docx-preview';
import JSZip from 'jszip';
import * as XLSX from 'xlsx';
import apiService, { type FileInfo, type PreviewResponse } from '@/services/apiService';
import { t } from '@/i18n';
import './ReportPreview.less';
import { do_request } from '@/services/common';
import PdfDocumentPreview from '../file-preview/PdfDocumentPreview';

interface ReportPreviewProps {
  schoolPath: string | null;
  treePosition?: 'left' | 'top';
}

type OfficeKind = 'doc' | 'docx' | 'xls' | 'xlsx' | 'ppt' | 'pptx';

interface SheetData {
  name: string;
  rows: string[][];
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

interface ReportTreeNode {
  title: string;
  key: string;
  isLeaf: boolean;
  fileInfo: FileInfo;
}

const ReportPreview: React.FC<ReportPreviewProps> = ({ schoolPath, treePosition = 'left' }) => {
  const [previewContent, setPreviewContent] = useState<string>('');
  const [previewType, setPreviewType] = useState<string>('');
  const [previewZoom, setPreviewZoom] = useState(1);

  const [officeKind, setOfficeKind] = useState<OfficeKind | null>(null);
  const [officeLoading, setOfficeLoading] = useState(false);
  const [officeError, setOfficeError] = useState('');
  const [officeApproxText, setOfficeApproxText] = useState('');
  const [officeSheets, setOfficeSheets] = useState<SheetData[]>([]);
  const [activeSheetIndex, setActiveSheetIndex] = useState(0);
  const [officeSlides, setOfficeSlides] = useState<SlideData[]>([]);
  const [slideImageUrls, setSlideImageUrls] = useState<string[]>([]);

  const [reportTreeData, setReportTreeData] = useState<ReportTreeNode[]>([]);
  const [selectedReportFile, setSelectedReportFile] = useState<FileInfo | null>(null);

  const officeDocxRef = useRef<HTMLDivElement>(null);

  const resetOfficeState = () => {
    slideImageUrls.forEach((url) => URL.revokeObjectURL(url));
    setSlideImageUrls([]);
    setOfficeKind(null);
    setOfficeLoading(false);
    setOfficeError('');
    setOfficeApproxText('');
    setOfficeSheets([]);
    setActiveSheetIndex(0);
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
            .slice(0, 300)
            .map((row) => row.map((cell) => String(cell ?? '')));

          return { name, rows };
        });

        setOfficeSheets(sheets);
        setActiveSheetIndex(0);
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

  // The report belongs to the school selected in the virtual material tree.
  useEffect(() => {
    let cancelled = false;

    setReportTreeData([]);
    setSelectedReportFile(null);

    if (!schoolPath) {
      return;
    }

    const findReportDirectory = async () => {
      try {
        const schoolResponse = await apiService.getFiles(schoolPath);
        const reportDir = schoolResponse.files.find(
          file => file.is_dir && file.name.includes('自评报告')
        );
        if (!reportDir) {
          return;
        }

        const reportResponse = await apiService.getFiles(reportDir.path);
        if (cancelled) return;

        const treeData = reportResponse.files.map(file => ({
          title: file.name,
          key: file.path,
          isLeaf: !file.is_dir,
          fileInfo: file,
        }));
        setReportTreeData(treeData);

        const firstFile = reportResponse.files.find(file => !file.is_dir);
        setSelectedReportFile(firstFile || null);
      } catch (error) {
        if (cancelled) return;
        console.error('Failed to find report directory:', error);
        setReportTreeData([]);
        setSelectedReportFile(null);
      }
    };

    findReportDirectory();
    return () => {
      cancelled = true;
    };
  }, [schoolPath]);

  // Load report file preview
  useEffect(() => {
    let cancelled = false;

    const loadReportFileContent = async (file?: FileInfo | null) => {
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
          setPreviewContent((t('cannotPreview') + (response.message || '')) || t('unknownError'));
          setPreviewType('error');
        } else {
          setPreviewContent(response.message || t('unknownPreviewType', { type: response.type }));
          setPreviewType('unknown');
        }
      } catch (error) {
        console.error('Failed to load report file content', error);
        setPreviewContent(t('errorLoadingContent'));
        setPreviewType('error');
      }
    };

    loadReportFileContent(selectedReportFile);
    return () => {
      cancelled = true;
    };
  }, [selectedReportFile]);

  const handleReportFileSelect = (file: FileInfo) => {
    setSelectedReportFile(file);
  };

  const activeSheet = officeSheets[activeSheetIndex];

  return (
    <div className={`report-preview-container report-tree-${treePosition}`}>
      <div className="report-preview-header">
        <span className="report-title">自评报告</span>
      </div>
      <div className="report-preview-content">
        <div className="report-tree-section">
          <div className="report-tree-list">
            {reportTreeData.map(node => (
              <div
                key={node.key}
                className={`report-tree-item ${selectedReportFile?.path === node.key ? 'active' : ''}`}
                onClick={() => handleReportFileSelect(node.fileInfo)}
              >
                <span className="report-tree-item-icon">
                  {node.isLeaf ? '📄' : ''}
                </span>
                <span className="report-tree-item-title">{node.title}</span>
              </div>
            ))}
          </div>
        </div>
        <div className="report-file-preview">
          {selectedReportFile ? (
            <>
              <div
                className={`report-document ${previewType === 'pdf' ? 'report-document-pdf' : ''}`}
                style={{ zoom: previewZoom }}
              >
              {previewType === 'pdf' && previewContent && (
                <PdfDocumentPreview key={previewContent} fileUrl={previewContent} />
              )}

              {previewType === 'image' && previewContent && (
                <img className="report-preview-image" src={previewContent} alt={t('reportPreview')} draggable={false} />
              )}

              <div id="report-preview-text" style={{ display: previewType === 'text' ? 'block' : 'none' }}>
                <pre style={{ margin: 0, wordWrap: 'break-word', whiteSpace: 'pre-wrap', padding: '10px' }}>{previewContent}</pre>
              </div>

              <div id="report-preview-html" style={{ display: previewType === 'html' ? 'block' : 'none', padding: '10px' }}>
                <div dangerouslySetInnerHTML={{ __html: previewContent }} />
              </div>

              <div id="report-preview-office" className="office-preview" style={{ display: previewType === 'office' ? 'block' : 'none' }}>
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
                          {(activeSheet?.rows || []).map((row, rowIndex) => (
                            <tr key={`${activeSheet?.name || 'sheet'}-${rowIndex}`}>
                              {row.map((cell, cellIndex) => (
                                <td key={`${rowIndex}-${cellIndex}`}>{cell}</td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                {!officeLoading && !officeError && officeKind === 'pptx' && (
                  <div className="office-slides">
                    {officeSlides.map((slide) => (
                      <div key={slide.index} className="office-slide-card">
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
                id="report-preview-error"
                style={{
                  display: previewType === 'error' ? 'block' : 'none',
                  width: '100%',
                  height: '100%',
                  overflow: 'auto',
                  padding: '10px',
                  color: '#ff4d4f',
                  fontStyle: 'italic',
                }}
              >
                {previewContent}
              </div>

              <div
                id="report-preview-unknown"
                style={{
                  display: previewType === 'unknown' ? 'block' : 'none',
                  width: '100%',
                  height: '100%',
                  overflow: 'auto',
                  textAlign: 'center',
                  paddingTop: '50px',
                  color: '#888',
                }}
              >
                {previewContent || t('noPreviewForType')}
              </div>
              </div>
            </>
          ) : (
            <div className="report-empty-message">
              {t('selectReportFileToPreview')}
            </div>
          )}
        </div>
      </div>
      {selectedReportFile && (
        <div className="report-floating-zoom">
          <button onClick={() => setPreviewZoom((zoom) => Math.max(0.1, Number((zoom - 0.1).toFixed(2))))} title="缩小 10%">−</button>
          <button onClick={() => setPreviewZoom(1)} title="恢复 100%">{Math.round(previewZoom * 100)}%</button>
          <button onClick={() => setPreviewZoom((zoom) => Math.min(2, Number((zoom + 0.1).toFixed(2))))} title="放大 10%">+</button>
        </div>
      )}
    </div>
  );
};

export default ReportPreview;
