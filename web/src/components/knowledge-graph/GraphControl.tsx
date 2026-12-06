import { useRegisterEvents, useSetSettings, useSigma } from '@react-sigma/core'
import useGraphStore from '@/stores/graphStore'
import { useSettingsStore } from '@/stores/settingsStore'
import * as Constants from '@/utils/constants'
import { useEffect, useRef } from 'react'

interface GraphControlProps {
  disableHoverEffect?: boolean
  hoverDelay?: number // Delay in milliseconds before triggering hover effect
}

/**
 * GraphControl component that manages:
 * 1. Node selection and highlighting
 * 2. Neighbor highlighting (selected node and its neighbors)
 * 3. Dimming non-neighboring nodes
 * 4. Edge highlighting
 * 5. Delayed hover effect to avoid flickering
 */
const GraphControl: React.FC<GraphControlProps> = ({
  disableHoverEffect = false,
  hoverDelay = 1000 // Default 1 second delay
}) => {
  const sigma = useSigma()
  const registerEvents = useRegisterEvents()
  const setSettings = useSetSettings()

  const selectedNode = useGraphStore((state) => state.selectedNode)
  const focusedNode = useGraphStore((state) => state.focusedNode)
  const selectedEdge = useGraphStore((state) => state.selectedEdge)
  const focusedEdge = useGraphStore((state) => state.focusedEdge)
  const theme = useSettingsStore((state) => state.theme)

  // Refs for managing hover timeouts
  const nodeHoverTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const edgeHoverTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  // Register events when component mounts
  useEffect(() => {
    const { setFocusedNode, setSelectedNode, setFocusedEdge, setSelectedEdge, clearSelection } =
      useGraphStore.getState()

    // Build events object conditionally
    const events: Record<string, any> = {
      clickNode: ({ node }: { node: string }) => {
        // Clear any pending hover timeout when clicking
        if (nodeHoverTimeoutRef.current) {
          clearTimeout(nodeHoverTimeoutRef.current)
          nodeHoverTimeoutRef.current = null
        }
        const graph = sigma.getGraph()
        if (graph.hasNode(node)) {
          setSelectedNode(node, true)
          setSelectedEdge(null)
        }
      },
      clickStage: () => clearSelection(),
      clickEdge: ({ edge }: { edge: string }) => {
        setSelectedEdge(edge)
        setSelectedNode(null)
      }
    }

    // Only add hover events if not disabled
    if (!disableHoverEffect) {
      events.enterNode = ({ node }: { node: string }) => {
        // Clear any existing timeout
        if (nodeHoverTimeoutRef.current) {
          clearTimeout(nodeHoverTimeoutRef.current)
        }
        // Set new timeout for delayed hover effect
        nodeHoverTimeoutRef.current = setTimeout(() => {
          setFocusedNode(node)
        }, hoverDelay)
      }

      events.leaveNode = () => {
        // Clear timeout and immediately clear focus
        if (nodeHoverTimeoutRef.current) {
          clearTimeout(nodeHoverTimeoutRef.current)
          nodeHoverTimeoutRef.current = null
        }
        setFocusedNode(null)
      }

      events.enterEdge = ({ edge }: { edge: string }) => {
        // Clear any existing timeout
        if (edgeHoverTimeoutRef.current) {
          clearTimeout(edgeHoverTimeoutRef.current)
        }
        // Set new timeout for delayed hover effect
        edgeHoverTimeoutRef.current = setTimeout(() => {
          setFocusedEdge(edge)
        }, hoverDelay)
      }

      events.leaveEdge = () => {
        // Clear timeout and immediately clear focus
        if (edgeHoverTimeoutRef.current) {
          clearTimeout(edgeHoverTimeoutRef.current)
          edgeHoverTimeoutRef.current = null
        }
        setFocusedEdge(null)
      }
    }

    registerEvents(events)

    // Cleanup function to clear timeouts on unmount
    return () => {
      if (nodeHoverTimeoutRef.current) {
        clearTimeout(nodeHoverTimeoutRef.current)
      }
      if (edgeHoverTimeoutRef.current) {
        clearTimeout(edgeHoverTimeoutRef.current)
      }
    }
  }, [registerEvents, sigma, hoverDelay, disableHoverEffect])

  // Set up nodeReducer and edgeReducer for highlighting
  useEffect(() => {
    const isDarkTheme = theme === 'dark' ||
      (theme === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches)

    const labelColor = isDarkTheme ? Constants.labelColorDarkTheme : Constants.labelColorLightTheme
    const edgeColor = isDarkTheme ? Constants.edgeColorDarkTheme : undefined

    setSettings({
      nodeReducer: (node, data) => {
        const graph = sigma.getGraph()

        if (!graph.hasNode(node)) {
          return { ...data, highlighted: false, labelColor }
        }

        const newData: any = {
          ...data,
          highlighted: false,
          labelColor
        }

        // === Always apply click selection highlighting (selectedNode/selectedEdge) ===
        if (selectedNode && graph.hasNode(selectedNode)) {
          try {
            if (node === selectedNode || graph.neighbors(selectedNode).includes(node)) {
              newData.highlighted = true
              if (node === selectedNode) {
                newData.borderColor = Constants.nodeBorderColorSelected
              }
            }
          } catch (error) {
            console.error('Error in nodeReducer:', error)
          }
        }
        else if (selectedEdge && graph.hasEdge(selectedEdge)) {
          try {
            if (graph.extremities(selectedEdge).includes(node)) {
              newData.highlighted = true
            }
          } catch (error) {
            console.error('Error in nodeReducer:', error)
          }
        }

        // === Only apply hover highlighting if not disabled (focusedNode/focusedEdge) ===
        if (!disableHoverEffect && !selectedNode && !selectedEdge) {
          const _focusedNode = focusedNode
          const _focusedEdge = focusedEdge

          // Highlight hovered node and its neighbors
          if (_focusedNode && graph.hasNode(_focusedNode)) {
            try {
              if (node === _focusedNode || graph.neighbors(_focusedNode).includes(node)) {
                newData.highlighted = true
              }
            } catch (error) {
              console.error('Error in nodeReducer:', error)
            }
          }
          // Highlight nodes connected to hovered edge
          else if (_focusedEdge && graph.hasEdge(_focusedEdge)) {
            try {
              if (graph.extremities(_focusedEdge).includes(node)) {
                newData.highlighted = true
              }
            } catch (error) {
              console.error('Error accessing edge extremities in nodeReducer:', error)
            }
          }
        }

        // Apply highlighting effects
        if (newData.highlighted) {
          if (isDarkTheme) {
            newData.labelColor = Constants.LabelColorHighlightedDarkTheme
          }
        } else if (selectedNode || selectedEdge || (!disableHoverEffect && (focusedNode || focusedEdge))) {
          // Dim non-highlighted nodes when something is selected/focused
          newData.color = Constants.nodeColorDisabled
        }

        return newData
      },

      edgeReducer: (edge, data) => {
        const graph = sigma.getGraph()

        if (!graph.hasEdge(edge)) {
          return { ...data, hidden: false, labelColor, color: edgeColor }
        }

        const newData: any = { ...data, hidden: false, labelColor, color: edgeColor }

        // === Always apply click selection highlighting ===
        if (selectedNode && graph.hasNode(selectedNode)) {
          try {
            if (graph.extremities(edge).includes(selectedNode)) {
              newData.color = Constants.edgeColorHighlightedDarkTheme
            } else {
              newData.color = '#DDDDDD'
            }
          } catch (error) {
            console.error('Error in edgeReducer:', error)
          }
        }
        else if (selectedEdge && graph.hasEdge(selectedEdge)) {
          if (edge === selectedEdge) {
            newData.color = Constants.edgeColorSelected
          } else {
            newData.color = '#DDDDDD'
          }
        }
        // === Only apply hover highlighting if not disabled ===
        else if (!disableHoverEffect) {
          const _focusedNode = focusedNode
          const _focusedEdge = focusedEdge
          const edgeHighlightColor = Constants.edgeColorHighlightedDarkTheme

          // Highlight edges connected to focused node
          if (_focusedNode && graph.hasNode(_focusedNode)) {
            try {
              if (graph.extremities(edge).includes(_focusedNode)) {
                newData.color = edgeHighlightColor
              } else {
                // Dim edges not connected to focused node
                newData.color = '#DDDDDD'
              }
            } catch (error) {
              console.error('Error in edgeReducer:', error)
              return { ...data, hidden: false, labelColor, color: edgeColor }
            }
          }
          // Highlight hovered/selected edge
          else if (_focusedEdge) {
            if (edge === _focusedEdge) {
              newData.color = edgeHighlightColor
            } else {
              newData.color = '#DDDDDD'
            }
          }
        }

        return newData
      }
    })
  }, [
    selectedNode,
    focusedNode,
    selectedEdge,
    focusedEdge,
    setSettings,
    sigma,
    disableHoverEffect,
    theme
  ])

  // Animate camera to selected node when moveToSelectedNode is true
  const moveToSelectedNode = useGraphStore((state) => state.moveToSelectedNode)
  useEffect(() => {
    if (moveToSelectedNode && selectedNode) {
      const graph = sigma.getGraph()
      if (graph.hasNode(selectedNode)) {
        const nodeAttributes = graph.getNodeAttributes(selectedNode)
        sigma.getCamera().animate(
          { x: nodeAttributes.x, y: nodeAttributes.y, ratio: 0.5 },
          { duration: 500 }
        )
      }
      // Reset the flag after animating
      useGraphStore.getState().setMoveToSelectedNode(false)
    }
  }, [moveToSelectedNode, selectedNode, sigma])

  return null
}

export default GraphControl
