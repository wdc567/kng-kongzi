import { useEffect, useRef, useState } from 'react';
import {
  GlobalWorkerOptions,
  getDocument,
  type PDFDocumentLoadingTask,
  type PDFDocumentProxy,
  type PDFPageProxy,
  type RenderTask,
} from 'pdfjs-dist/legacy/build/pdf.mjs';
import pdfWorkerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url';
import { do_request } from '@/services/common';
import { buildSearchSnippets, normalizeSearchText } from './textSearch';

GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

interface PdfDocumentPreviewProps {
  fileUrl: string;
  targetPageNumber?: number | null;
  targetText?: string | null;
  targetPageRequestId?: number;
}

interface PdfPageProps {
  document: PDFDocumentProxy;
  pageNumber: number;
  locationTop?: number | null;
}

const PDF_SCALE = 1.35;

const PdfPage = ({ document, pageNumber, locationTop }: PdfPageProps) => {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    let page: PDFPageProxy | null = null;
    let renderTask: RenderTask | null = null;
    let cancelled = false;

    const renderPage = async () => {
      page = await document.getPage(pageNumber);
      if (cancelled || !canvasRef.current) return;

      const viewport = page.getViewport({ scale: PDF_SCALE });
      const pixelRatio = window.devicePixelRatio || 1;
      const canvas = canvasRef.current;
      const context = canvas.getContext('2d');
      if (!context) return;

      canvas.width = Math.floor(viewport.width * pixelRatio);
      canvas.height = Math.floor(viewport.height * pixelRatio);
      canvas.style.width = `${viewport.width}px`;
      canvas.style.height = `${viewport.height}px`;

      renderTask = page.render({
        canvasContext: context,
        viewport,
        transform: pixelRatio === 1 ? undefined : [pixelRatio, 0, 0, pixelRatio, 0, 0],
      });
      await renderTask.promise;
    };

    void renderPage().catch((error) => {
      if (!cancelled && error?.name !== 'RenderingCancelledException') {
        console.error(`Failed to render PDF page ${pageNumber}`, error);
      }
    });

    return () => {
      cancelled = true;
      renderTask?.cancel();
      page?.cleanup();
    };
  }, [document, pageNumber]);

  return (
    <div className="pdf-page" data-page-number={pageNumber}>
      <canvas ref={canvasRef} />
      {locationTop != null && (
        <span
          className="pdf-location-marker"
          data-pdf-location-marker="true"
          style={{ top: `${locationTop}px` }}
        />
      )}
    </div>
  );
};

const PdfDocumentPreview = ({
  fileUrl,
  targetPageNumber,
  targetText,
  targetPageRequestId,
}: PdfDocumentPreviewProps) => {
  const [document, setDocument] = useState<PDFDocumentProxy | null>(null);
  const [error, setError] = useState('');
  const loadingTaskRef = useRef<PDFDocumentLoadingTask | null>(null);
  const documentViewerRef = useRef<HTMLDivElement>(null);
  const [locatedPosition, setLocatedPosition] = useState<{
    pageNumber: number;
    top: number;
  } | null>(null);

  useEffect(() => {
    let cancelled = false;

    const loadPdf = async () => {
      const response = await do_request(fileUrl);
      if (!response.ok) {
        throw new Error(`Failed to load PDF: ${response.status}`);
      }

      const data = new Uint8Array(await response.arrayBuffer());
      if (cancelled) return;

      const loadingTask = getDocument({ data });
      loadingTaskRef.current = loadingTask;
      const loadedDocument = await loadingTask.promise;
      if (cancelled) {
        await loadedDocument.destroy();
        return;
      }
      setDocument(loadedDocument);
    };

    void loadPdf().catch((loadError) => {
      if (!cancelled) {
        console.error('Failed to render PDF', loadError);
        setError('PDF rendering failed.');
      }
    });

    return () => {
      cancelled = true;
      const loadingTask = loadingTaskRef.current;
      loadingTaskRef.current = null;
      if (loadingTask) void loadingTask.destroy();
    };
  }, [fileUrl]);

  useEffect(() => {
    if (!document || (!targetText && !targetPageNumber)) {
      return;
    }

    let cancelled = false;

    const locateText = async () => {
      const snippets = buildSearchSnippets(targetText || '');
      const pages: Array<{
        pageNumber: number;
        normalizedText: string;
        itemOffsets: Array<{ start: number; end: number; y: number }>;
        viewportHeight: number;
      }> = [];

      if (snippets.length) {
        for (let pageNumber = 1; pageNumber <= document.numPages; pageNumber += 1) {
          const page = await document.getPage(pageNumber);
          const viewport = page.getViewport({ scale: PDF_SCALE });
          const textContent = await page.getTextContent();
          if (cancelled) return;

          let normalizedText = '';
          const itemOffsets: Array<{ start: number; end: number; y: number }> = [];
          for (const item of textContent.items) {
            if (!('str' in item) || !item.str) continue;
            const normalizedItem = normalizeSearchText(item.str);
            if (!normalizedItem) continue;
            const start = normalizedText.length;
            normalizedText += normalizedItem;
            const viewportPoint = viewport.convertToViewportPoint(0, item.transform[5]);
            itemOffsets.push({
              start,
              end: normalizedText.length,
              y: viewportPoint[1],
            });
          }

          pages.push({
            pageNumber,
            normalizedText,
            itemOffsets,
            viewportHeight: viewport.height,
          });
        }

        // Snippets are ordered longest-first. Search all pages for each
        // snippet so a long, distinctive match wins over an earlier generic
        // short match.
        for (const snippet of snippets) {
          for (const page of pages) {
            const offset = page.normalizedText.indexOf(snippet.text);
            if (offset < 0) continue;
            const item = page.itemOffsets.find(
              ({ start, end }) => offset >= start && offset < end
            );
            const top = Math.min(
              Math.max((item?.y ?? 0) - 36, 0),
              page.viewportHeight
            );
            if (!cancelled) {
              setLocatedPosition({ pageNumber: page.pageNumber, top });
            }
            return;
          }
        }
      }

      const fallbackPage = Math.min(
        Math.max(targetPageNumber || 1, 1),
        document.numPages
      );
      if (!cancelled) {
        setLocatedPosition({ pageNumber: fallbackPage, top: 0 });
      }
    };

    void locateText().catch((searchError) => {
      if (!cancelled) {
        console.warn('Failed to locate chunk text in PDF', searchError);
        const fallbackPage = Math.min(
          Math.max(targetPageNumber || 1, 1),
          document.numPages
        );
        setLocatedPosition({ pageNumber: fallbackPage, top: 0 });
      }
    });

    return () => {
      cancelled = true;
    };
  }, [document, targetPageNumber, targetPageRequestId, targetText]);

  useEffect(() => {
    if (!locatedPosition) return;
    requestAnimationFrame(() => {
      window.setTimeout(() => {
        const marker = documentViewerRef.current?.querySelector<HTMLElement>(
          '[data-pdf-location-marker="true"]'
        );
        const page = documentViewerRef.current?.querySelector<HTMLElement>(
          `[data-page-number="${locatedPosition.pageNumber}"]`
        );
        (marker || page)?.scrollIntoView({
          block: marker ? 'center' : 'start',
        });
      }, 0);
    });
  }, [locatedPosition, targetPageRequestId]);

  if (error) return <div className="pdf-message pdf-error">{error}</div>;
  if (!document) return <div className="pdf-message">Rendering PDF...</div>;

  return (
    <div ref={documentViewerRef} className="pdf-document">
      {Array.from({ length: document.numPages }, (_, index) => (
        <PdfPage
          key={index + 1}
          document={document}
          pageNumber={index + 1}
          locationTop={
            (targetText || targetPageNumber) &&
            locatedPosition?.pageNumber === index + 1
              ? locatedPosition.top
              : null
          }
        />
      ))}
    </div>
  );
};

export default PdfDocumentPreview;
