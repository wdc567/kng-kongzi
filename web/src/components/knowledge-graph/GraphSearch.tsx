import React, { useState, useRef, useEffect, useCallback } from 'react'
import { List, Tag, Spin, Empty } from 'antd'
import { NodeIndexOutlined, LinkOutlined } from '@ant-design/icons'
import useGraphStore from '@/stores/graphStore'
import type { RawNodeType, RawEdgeType } from '@/stores/graphStore'
import { t } from '@/i18n'
import './GraphSearch.less'

interface SearchResult {
  id: string
  label: string
  type: 'node' | 'edge'
  description?: string
  source?: string
  target?: string
  relevance: number
}

interface GraphSearchProps {
  searchQuery: string
  onSelect?: (result: { id: string; label: string; type: 'node' | 'edge' }) => void
  onResultsHidden?: (result: { id: string; label: string; type: 'node' | 'edge' }) => void
}

const GraphSearch: React.FC<GraphSearchProps> = ({ searchQuery, onSelect, onResultsHidden }) => {
  const [searchResults, setSearchResults] = useState<SearchResult[]>([])
  const [isSearching, setIsSearching] = useState(false)
  const [selectedResultId, setSelectedResultId] = useState<string | null>(null)
  const searchTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const dropdownRef = useRef<HTMLDivElement>(null)
  const prevQueryRef = useRef<string>('')
  const hasClearedResultsRef = useRef(false)

  const { sigmaInstance, setSelectedNode, setSelectedEdge, rawGraph } = useGraphStore()

  // Extract node label from node data
  const getNodeLabel = useCallback((node: RawNodeType): string => {
    return node.properties?.name || node.labels?.[0] || node.id
  }, [])

  // Extract edge label from edge data
  const getEdgeLabel = useCallback((edge: RawEdgeType): string => {
    return edge.properties?.keywords || edge.properties?.label || edge.type || t('relation')
  }, [])

  // Get source and target node labels for an edge
  const getEdgeEndpoints = useCallback((edge: RawEdgeType): { source: string; target: string } => {
    const sourceNode = rawGraph?.getNode(edge.source)
    const targetNode = rawGraph?.getNode(edge.target)
    return {
      source: sourceNode ? getNodeLabel(sourceNode) : edge.source,
      target: targetNode ? getNodeLabel(targetNode) : edge.target
    }
  }, [rawGraph, getNodeLabel])

  // Calculate relevance score for a match - wrapped in useCallback
  const calculateRelevance = useCallback((
    queryLower: string,
    fieldLower: string
  ): number => {
    // No match at all
    if (!fieldLower.includes(queryLower)) {
      return 0
    }
    
    // Exact match gets highest score
    if (fieldLower === queryLower) {
      return 100
    }
    
    // Prefix match gets high score
    if (fieldLower.startsWith(queryLower)) {
      return 80
    }
    
    // Contains match - calculate score based on how much of the field matches
    const baseScore = 50
    // Prefer shorter matches and better match ratio
    const matchRatio = queryLower.length / fieldLower.length
    const lengthBonus = matchRatio * 20 // Up to 20 points for good match ratio
    
    return baseScore + lengthBonus
  }, [])

  // Perform search - wrapped in useCallback to avoid infinite loops
  const performSearch = useCallback((query: string) => {
    // Clear previous timeout
    if (searchTimeoutRef.current) {
      clearTimeout(searchTimeoutRef.current)
    }

    if (!query.trim()) {
      setSearchResults([])
      setSelectedResultId(null)
      setIsSearching(false)
      return
    }

    setIsSearching(true)

    // Debounce search
    searchTimeoutRef.current = setTimeout(() => {
      const results: SearchResult[] = []
      const searchQueryLower = query.toLowerCase().trim()

      if (rawGraph) {
        // Search nodes
        rawGraph.nodes.forEach((node) => {
          const label = getNodeLabel(node)
          const description = node.properties?.description || ''
          
          let bestRelevance = 0

          // Check ID match
          const idRelevance = calculateRelevance(searchQueryLower, node.id.toLowerCase())
          if (idRelevance > 0) {
            bestRelevance = Math.max(bestRelevance, idRelevance)
          }

          // Check name/label match
          const nameRelevance = calculateRelevance(searchQueryLower, label.toLowerCase())
          if (nameRelevance > 0) {
            bestRelevance = Math.max(bestRelevance, nameRelevance)
          }

          // Check description match
          if (description) {
            const descRelevance = calculateRelevance(searchQueryLower, description.toLowerCase())
            if (descRelevance > 0) {
              bestRelevance = Math.max(bestRelevance, descRelevance)
            }
          }

          // Check labels array
          if (node.labels) {
            for (const nodeLabel of node.labels) {
              const labelRelevance = calculateRelevance(searchQueryLower, nodeLabel.toLowerCase())
              if (labelRelevance > 0) {
                bestRelevance = Math.max(bestRelevance, labelRelevance)
              }
            }
          }

          // Only add if there's a match
          if (bestRelevance > 0) {
            results.push({
              id: node.id,
              label,
              type: 'node',
              description: description || undefined,
              relevance: bestRelevance
            })
          }
        })

        // Search edges
        rawGraph.edges.forEach((edge) => {
          const edgeLabel = getEdgeLabel(edge)
          const description = edge.properties?.description || ''
          const endpoints = getEdgeEndpoints(edge)

          let bestRelevance = 0

          // Check dynamicId
          if (edge.dynamicId) {
            const dynamicIdRelevance = calculateRelevance(searchQueryLower, edge.dynamicId.toLowerCase())
            if (dynamicIdRelevance > 0) {
              bestRelevance = Math.max(bestRelevance, dynamicIdRelevance)
            }
          }

          // Check id
          const idRelevance = calculateRelevance(searchQueryLower, edge.id.toLowerCase())
          if (idRelevance > 0) {
            bestRelevance = Math.max(bestRelevance, idRelevance)
          }

          // Check label/keywords
          const labelRelevance = calculateRelevance(searchQueryLower, edgeLabel.toLowerCase())
          if (labelRelevance > 0) {
            bestRelevance = Math.max(bestRelevance, labelRelevance)
          }

          // Check description
          if (description) {
            const descRelevance = calculateRelevance(searchQueryLower, description.toLowerCase())
            if (descRelevance > 0) {
              bestRelevance = Math.max(bestRelevance, descRelevance)
            }
          }

          // Check source endpoint
          const sourceRelevance = calculateRelevance(searchQueryLower, endpoints.source.toLowerCase())
          if (sourceRelevance > 0) {
            bestRelevance = Math.max(bestRelevance, sourceRelevance)
          }

          // Check target endpoint
          const targetRelevance = calculateRelevance(searchQueryLower, endpoints.target.toLowerCase())
          if (targetRelevance > 0) {
            bestRelevance = Math.max(bestRelevance, targetRelevance)
          }

          // Only add if there's a match
          if (bestRelevance > 0) {
            results.push({
              id: edge.dynamicId || edge.id,
              label: edgeLabel,
              type: 'edge',
              description: description || undefined,
              source: endpoints.source,
              target: endpoints.target,
              relevance: bestRelevance
            })
          }
        })
      }

      // Sort by relevance (highest first)
      results.sort((a, b) => b.relevance - a.relevance)

      // Batch state updates
      setSearchResults(results)
      setIsSearching(false)
      setSelectedResultId(null)
    }, 300) // 300ms debounce
  }, [rawGraph, getNodeLabel, calculateRelevance, getEdgeLabel, getEdgeEndpoints])

  // Trigger search when query changes
  useEffect(() => {
    // If query changed (user typed more), reset the cleared flag and search
    if (searchQuery !== prevQueryRef.current) {
      hasClearedResultsRef.current = false
      prevQueryRef.current = searchQuery
      
      // Clear any pending search
      if (searchTimeoutRef.current) {
        clearTimeout(searchTimeoutRef.current)
      }
      
      // Perform search with debounce
      searchTimeoutRef.current = setTimeout(() => {
        performSearch(searchQuery)
      }, 50)
    }
    
    return () => {
      if (searchTimeoutRef.current) {
        clearTimeout(searchTimeoutRef.current)
      }
    }
  }, [searchQuery, performSearch])

  // Handle result selection
  const handleSelectResult = (result: SearchResult) => {
    setSelectedResultId(result.id)

    if (result.type === 'node') {
      setSelectedNode(result.id, true)
      setSelectedEdge(null)
    } else {
      setSelectedEdge(result.id)
      setSelectedNode(null)
    }

    // Move camera to the selected element
    moveToElement(result)

    // Notify parent and hide results list
    onSelect?.({ id: result.id, label: result.label, type: result.type })
    setSearchResults([])
    hasClearedResultsRef.current = true
  }

  // Move camera to focus on selected element
  const moveToElement = (result: SearchResult) => {
    if (!sigmaInstance) return

    try {
      if (result.type === 'node') {
        const node = sigmaInstance.getGraph().getNodeAttributes(result.id)
        if (node) {
          const { x, y } = node
          const camera = sigmaInstance.getCamera()

          // Animate camera to center on the node
          camera.animatedAnimate(
            {
              x: x,
              y: y,
              ratio: 0.5 // Zoom level
            },
            { duration: 500 }
          )
        }
      } else {
        // For edges, center between source and target
        const edge = sigmaInstance.getGraph().getEdgeAttributes(result.id)
        if (edge) {
          const sourceNode = sigmaInstance.getGraph().getNodeAttributes(edge.source)
          const targetNode = sigmaInstance.getGraph().getNodeAttributes(edge.target)

          if (sourceNode && targetNode) {
            const midX = (sourceNode.x + targetNode.x) / 2
            const midY = (sourceNode.y + targetNode.y) / 2

            const camera = sigmaInstance.getCamera()
            camera.animatedAnimate(
              {
                x: midX,
                y: midY,
                ratio: 0.5
              },
              { duration: 500 }
            )
          }
        }
      }
    } catch (error) {
      console.error('Error moving camera to element:', error)
    }
  }

  // Close dropdown when clicking outside
  const handleClickOutside = useCallback((event: MouseEvent) => {
    if (dropdownRef.current && !dropdownRef.current.contains(event.target as Node)) {
      // Just hide results, don't clear the search query
      const hadResults = searchResults.length > 0
      const firstResult = searchResults.length > 0 ? searchResults[0] : null
      setSearchResults([])
      hasClearedResultsRef.current = true
      // Notify parent that results were hidden by clicking outside
      // Pass the first result so it can switch to button mode
      if (hadResults && firstResult && onResultsHidden) {
        onResultsHidden({ id: firstResult.id, label: firstResult.label, type: firstResult.type })
      }
    }
  }, [onResultsHidden, searchResults])

  // Attach global click listener for closing dropdown
  useEffect(() => {
    document.addEventListener('mousedown', handleClickOutside)
    return () => {
      document.removeEventListener('mousedown', handleClickOutside)
    }
  }, [handleClickOutside])

  // Cleanup timeout on unmount
  useEffect(() => {
    return () => {
      if (searchTimeoutRef.current) {
        clearTimeout(searchTimeoutRef.current)
      }
    }
  }, [])

  // Only render when there are results or searching
  if (!searchQuery.trim() && searchResults.length === 0 && !isSearching) {
    return null
  }

  return (
    <div className="graph-search-container" ref={dropdownRef}>
      {(searchResults.length > 0 || isSearching) && (
        <div className="graph-search-dropdown">
          {isSearching ? (
            <div className="search-loading">
              <Spin size="small" />
              <span>{t('searching')}</span>
            </div>
          ) : searchResults.length === 0 ? (
            <div className="search-empty">
              <Empty description={t('noResultsFound')} image={Empty.PRESENTED_IMAGE_SIMPLE} />
            </div>
          ) : (
            <List
              dataSource={searchResults}
              className="search-results-list"
              renderItem={(result) => (
                <List.Item
                  className={`search-result-item ${selectedResultId === result.id ? 'selected' : ''}`}
                  onClick={() => handleSelectResult(result)}
                >
                  <div className="result-content">
                    <div className="result-icon">
                      {result.type === 'node' ? (
                        <NodeIndexOutlined className="node-icon" />
                      ) : (
                        <LinkOutlined className="edge-icon" />
                      )}
                    </div>
                    <div className="result-info">
                      <div className="result-header">
                        <span className="result-label">{result.label}</span>
                        <div className="result-badges">
                          <Tag color={result.type === 'node' ? 'blue' : 'green'} className="result-type">
                            {result.type === 'node' ? t('node') : t('edge')}
                          </Tag>
                          {result.relevance >= 80 && (
                            <Tag color="orange" className="result-relevance">
                              ⭐ {t('match')}
                            </Tag>
                          )}
                        </div>
                      </div>
                      {result.description && (
                        <div className="result-description">{result.description}</div>
                      )}
                      {result.type === 'edge' && result.source && result.target && (
                        <div className="result-endpoints">
                          <span className="endpoint">{result.source}</span>
                          <span className="arrow">→</span>
                          <span className="endpoint">{result.target}</span>
                        </div>
                      )}
                    </div>
                  </div>
                </List.Item>
              )}
            />
          )}
        </div>
      )}
    </div>
  )
}

export default GraphSearch
