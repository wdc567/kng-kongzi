import React, { useEffect, useRef, useState } from 'react'
import { SigmaContainer, useRegisterEvents, useSigma } from '@react-sigma/core'
import type { Settings as SigmaSettings } from 'sigma/settings'
import { NodeBorderProgram } from '@sigma/node-border'
import { createEdgeCurveProgram } from '@sigma/edge-curve'
import useGraphStore from '@/stores/graphStore'
import { useSettingsStore } from '@/stores/settingsStore'
import { labelColorDarkTheme, labelColorLightTheme } from '@/utils/constants'
import { useKnowledgeGraph } from '@/hooks/useLightragGraph'
import PropertiesView from './PropertiesView'
import GraphControl from './GraphControl'
import EntityEditDialog from './EntityEditDialog'
import RelationEditDialog from './RelationEditDialog'
import { t } from '@/i18n'
import '@react-sigma/core/lib/style.css'
import type { FileInfo } from '@/services/apiService'

interface KnowledgeGraphViewerProps {
  selectedFile?: FileInfo | null
  searchQuery?: string
}

/**
 * Graph events handler component
 */
const GraphEvents = () => {
  const registerEvents = useRegisterEvents()
  const sigma = useSigma()
  const { setSigmaInstance, setSelectedNode, setSelectedEdge, clearSelection, sigmaGraph } = useGraphStore()
  const isInitialized = useRef(false)

  // Store sigma instance when it becomes available (only once)
  useEffect(() => {
    if (sigma && !isInitialized.current) {
      setSigmaInstance(sigma)
      isInitialized.current = true
    }
  }, [sigma, setSigmaInstance])

  // Center camera when graph is loaded
  useEffect(() => {
    if (sigma && sigmaGraph && sigmaGraph.order > 0) {
      console.log('GraphEvents: Graph ready, scheduling camera center')

      // Wait for Sigma to fully initialize
      const timer = setTimeout(() => {
        console.log('Executing camera center...')
        try {
          const camera = sigma.getCamera()
          const state = camera.getState()
          console.log('Camera state before reset:', state)
          camera.animatedReset({ duration: 500 })
          console.log('Camera centered successfully')

          // Log canvas dimensions
          const canvas = sigma.getCanvases()?.[0]
          if (canvas) {
            console.log('Canvas dimensions:', {
              width: canvas.width,
              height: canvas.height
            })
          }
        } catch (e) {
          console.error('Error centering camera:', e)
        }
      }, 500) // Increased delay

      return () => clearTimeout(timer)
    }
  }, [sigma, sigmaGraph])

  useEffect(() => {
    if (!sigma) return

    registerEvents({
      clickNode: ({ node }) => {
        setSelectedNode(node, true)
      },
      clickEdge: ({ edge }) => {
        setSelectedEdge(edge)
      },
      clickStage: () => {
        clearSelection()
      },
      enterNode: ({ node }) => {
        sigma.getGraph().setNodeAttribute(node, 'highlighted', true)
      },
      leaveNode: ({ node }) => {
        sigma.getGraph().setNodeAttribute(node, 'highlighted', false)
      }
    })
  }, [registerEvents, sigma, setSelectedNode, setSelectedEdge, clearSelection, sigmaGraph])

  return null
}

/**
 * Main Knowledge Graph Viewer Component
 */
const KnowledgeGraphViewer: React.FC<KnowledgeGraphViewerProps> = ({ selectedFile }) => {
  const { isFetching, sigmaGraph } = useGraphStore()
  const theme = useSettingsStore().theme
  const { reloadGraph } = useKnowledgeGraph(selectedFile)
  const containerRef = useRef<HTMLDivElement>(null)

  // Dialog states
  const [entityDialogVisible, setEntityDialogVisible] = useState(false)
  const [relationDialogVisible, setRelationDialogVisible] = useState(false)


  // Debug: log when sigmaGraph changes
  useEffect(() => {
    if (sigmaGraph) {
      console.log('KnowledgeGraphViewer: sigmaGraph changed', {
        hasGraph: !!sigmaGraph,
        nodeCount: sigmaGraph?.order,
        edgeCount: sigmaGraph?.size,
        nodes: sigmaGraph?.nodes(),
        edges: sigmaGraph?.edges()
      })

      // Check container size
      if (containerRef.current) {
        const rect = containerRef.current.getBoundingClientRect()
        console.log('Container size:', {
          width: rect.width,
          height: rect.height,
          offsetWidth: containerRef.current.offsetWidth,
          offsetHeight: containerRef.current.offsetHeight
        })
      }
    }
  }, [sigmaGraph])

  // Create Sigma settings - use high contrast color for all labels
  const createSigmaSettings = (): Partial<SigmaSettings> => {
    const isDarkTheme = theme === 'dark' || (theme === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches)

    console.log('Creating Sigma settings', { theme, isDarkTheme })

    return {
      allowInvalidContainer: true,
      defaultNodeType: 'default',
      defaultEdgeType: 'curvedNoArrow',
      renderEdgeLabels: false,
      edgeProgramClasses: {
        curvedNoArrow: createEdgeCurveProgram()
      },
      nodeProgramClasses: {
        default: NodeBorderProgram
      },
      labelRenderedSizeThreshold: 6,
      enableEdgeEvents: true,
      // Use high contrast color for all labels to ensure visibility
      labelColor: {
        color: '#000000'  // Always use black for high contrast
      },
      edgeLabelColor: {
        color: isDarkTheme ? labelColorDarkTheme : labelColorLightTheme
      },
      labelSize: 12,
      edgeLabelSize: 8
    }
  }

  // Cleanup sigma instance on unmount
  useEffect(() => {
    return () => {
      const sigma = useGraphStore.getState().sigmaInstance
      if (sigma) {
        try {
          sigma.kill()
          useGraphStore.getState().setSigmaInstance(null)
        } catch (error) {
          console.error('Error cleaning up sigma instance:', error)
        }
      }
    }
  }, [])

  // Show empty state if no graph data
  if (!sigmaGraph) {
    return (
      <div className="kg-flex kg-flex-col kg-items-center kg-justify-center kg-h-full kg-w-full kg-bg-background kg-text-gray-500">
        {!selectedFile ? (
          <>
            <p className="kg-text-lg kg-mb-2">{t('noFileSelected')}</p>
            <p className="kg-text-sm">{t('pleaseSelectFileToViewKnowledgeGraph')}</p>
          </>
        ) : isFetching ? (
          <div className="kg-text-center">
            <div className="kg-h-8 kg-w-8 kg-animate-spin kg-rounded-full kg-border-4 kg-border-primary kg-border-t-transparent kg-mx-auto kg-mb-2" />
            <p className="kg-text-sm">{t('loadingGraph')}</p>
          </div>
        ) : (
          <>
            <p className="kg-text-lg kg-mb-4">{t('noKnowledgeGraphDataAvailable')}</p>
            <button
              onClick={reloadGraph}
              className="kg-px-4 kg-py-2 kg-bg-white kg-border kg-border-gray-300 kg-rounded kg-shadow kg-hover:kg-bg-gray-50"
            >
              {t('retryLoadingGraph')}
            </button>
          </>
        )}
      </div>
    )
  }

  return (
    <div ref={containerRef} style={{ flex: 1, position: 'relative', overflow: 'hidden', backgroundColor: '#f0f0f0', minHeight: 200 }}>
      <SigmaContainer
        graph={sigmaGraph || undefined}
        settings={createSigmaSettings()}
        className="kg-!bg-background kg-!size-full kg-overflow-hidden"
        style={{ width: '100%', height: '100%' }}
      >
        <GraphEvents />
        <GraphControl disableHoverEffect={true} />

        {/* Loading overlay */}
        {isFetching && (
          <div className="kg-absolute kg-inset-0 kg-flex kg-items-center kg-justify-center kg-bg-background/80 kg-z-10">
            <div className="kg-text-center">
              <div className="kg-mb-2 kg-h-8 kg-w-8 kg-animate-spin kg-rounded-full kg-border-4 kg-border-primary kg-border-t-transparent kg-mx-auto" />
              <p className="kg-text-sm kg-text-gray-600">{t('loadingGraph')}</p>
            </div>
          </div>
        )}
      </SigmaContainer>

      {/* Properties panel */}
      <PropertiesView selectedFile={selectedFile} onReload={reloadGraph} />

      {/* Entity Create/Edit Dialog */}
      <EntityEditDialog
        visible={entityDialogVisible}
        onClose={() => setEntityDialogVisible(false)}
        onSuccess={reloadGraph}
      />

      {/* Relation Create/Edit Dialog */}
      <RelationEditDialog
        visible={relationDialogVisible}
        onClose={() => setRelationDialogVisible(false)}
        onSuccess={reloadGraph}
      />
    </div>
  )
}

export default KnowledgeGraphViewer