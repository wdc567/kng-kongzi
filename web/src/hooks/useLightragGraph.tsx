import { useEffect, useCallback, useRef } from 'react'
import useGraphStore from '@/stores/graphStore'
import { convertVisDataToSigmaFormat, validateGraphData, createEmptyGraph } from '@/utils/graphDataConverter'
import type { FileInfo } from '@/services/apiService';
import { do_request } from '@/services/common';

/**
 * Fetch graph data from the new API endpoint
 */
const fetchGraphFromAPI = async (
  maxNodes: number = 1000,
  selectedFile?: FileInfo | null,
): Promise<{
  nodes: Array<{ id: string; labels: string[]; properties: Record<string, any> }>
  edges: Array<{ id: string; source: string; target: string; type: string; properties: Record<string, any> }>
}> => {
  let url = `/api/graphs?max_nodes=${maxNodes}`;

  // If a file is selected, add the file path to the URL
  if (selectedFile) {
    // Use just the filename for matching with stored file paths in the graph
    const fileName = selectedFile.path;
    url = `/api/graphs/${encodeURIComponent(fileName)}?max_nodes=${maxNodes}`;
  }

  const response = await do_request(url);
  if (!response.ok) {
    throw new Error(`HTTP error! status: ${response.status}`);
  }
  return response.json();
};

export interface UseKnowledgeGraphProps {
  selectedFile?: { name: string } | null
  currentPath?: string
}

/**
 * Hook to manage knowledge graph data fetching and state
 */
export const useKnowledgeGraph = (selectedFile?: FileInfo | null) => {
  const setSigmaGraph = useGraphStore((state) => state.setSigmaGraph)
  const setRawGraph = useGraphStore((state) => state.setRawGraph)
  const setIsFetching = useGraphStore((state) => state.setIsFetching)
  const setGraphIsEmpty = useGraphStore((state) => state.setGraphIsEmpty)
  const setGraphDataFetchAttempted = useGraphStore((state) => state.setGraphDataFetchAttempted)
  const graphDataFetchAttempted = useGraphStore((state) => state.graphDataFetchAttempted)
  const reloadTrigger = useGraphStore((state) => state.reloadTrigger)
  const triggerReload = useGraphStore((state) => state.triggerReload)

  // Use a ref to prevent infinite loops
  const isLoadingRef = useRef(false)

  /**
   * Load graph data from API
   * @param forceReload - Force reload even if graph was already loaded
   */
  const loadGraph = useCallback(async (forceReload: boolean = false) => {
    // Prevent concurrent loads
    if (isLoadingRef.current) {
      console.log('Graph load already in progress, skipping')
      return
    }

    // Read from store directly, NOT from closure, to avoid stale values
    const attempted = useGraphStore.getState().graphDataFetchAttempted
    if (!forceReload && attempted && selectedFile) {
      console.log('Graph data already fetched, skipping reload')
      return
    }

    // Set loading state
    isLoadingRef.current = true
    setIsFetching(true)
    setGraphDataFetchAttempted(true)

    try {
      // Fetch graph data from the new API endpoint with file path if specified
      const data = await fetchGraphFromAPI(1000, selectedFile)

      // Convert to Vis.js format for data converter
      const visFormatData = {
        nodes: data.nodes.map(node => ({
          id: node.id,
          label: node.properties.entity_id || node.labels[0],
          group: node.properties.entity_type || node.labels[0],
          // Store original data
          entity_type: node.properties.entity_type || node.labels[0],
          description: node.properties.description || ''
        })),
        edges: data.edges.map(edge => ({
          id: edge.id,
          from: edge.source,  // Backend uses 'source', we need 'from' for Vis.js format
          to: edge.target,   // Backend uses 'target', we need 'to' for Vis.js format
          label: edge.properties.keywords
        }))
      }

      // Validate data
      if (!validateGraphData(visFormatData)) {
        console.warn('Invalid graph data received')
        const emptyGraph = createEmptyGraph()
        setSigmaGraph(emptyGraph)
        setRawGraph(null)
        setGraphIsEmpty(true)
        return
      }

      // Convert Vis.js format to Sigma.js format
      const { rawGraph, sigmaGraph } = convertVisDataToSigmaFormat(visFormatData)

      // Update store
      setRawGraph(rawGraph)
      setSigmaGraph(sigmaGraph)
      setGraphIsEmpty(false)

      console.log('Graph loaded successfully:', {
        nodes: rawGraph.nodes.length,
        edges: rawGraph.edges.length
      })
    } catch (error) {
      console.error('Failed to load graph:', error)

      // Show empty graph on error
      const emptyGraph = createEmptyGraph()
      setSigmaGraph(emptyGraph)
      setRawGraph(null)
      setGraphIsEmpty(true)
    } finally {
      setIsFetching(false)
      isLoadingRef.current = false
    }
  }, [
    selectedFile,
    setIsFetching,
    setGraphDataFetchAttempted,
    setSigmaGraph,
    setRawGraph,
    setGraphIsEmpty
  ])

  /**
   * Reload graph (force reload by calling loadGraph with forceReload=true)
   */
  const reloadGraph = useCallback(async () => {
    console.log('reloadGraph called')
    // Reset loading ref
    isLoadingRef.current = false
    // Force reload graph
    await loadGraph(true)
    // Increment reload trigger to notify other components
    triggerReload()
  }, [loadGraph, triggerReload])

  // Load graph when selectedFile or currentPath changes or reload is triggered
  useEffect(() => {
    if (selectedFile && !isLoadingRef.current) {
      console.log('Triggering graph load for file:', selectedFile.name, 'at path:', selectedFile.path)
      // Reset the fetch attempted flag when file or path changes to ensure fresh load
      setGraphDataFetchAttempted(false)
      loadGraph(false)
    } else if (!selectedFile && graphDataFetchAttempted) {
      // Clear graph when file is deselected
      setSigmaGraph(null)
      setRawGraph(null)
      setGraphDataFetchAttempted(false)
      isLoadingRef.current = false
    }
  }, [selectedFile, graphDataFetchAttempted, reloadTrigger, loadGraph, setGraphDataFetchAttempted])

  return {
    loadGraph,
    reloadGraph
  }
}

export default useKnowledgeGraph