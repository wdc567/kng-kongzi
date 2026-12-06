import { UndirectedGraph } from 'graphology'
import { resolveNodeColor } from './graphColor'
import { minNodeSize, maxNodeSize, nodeBorderColor } from './constants'
import { RawGraph } from '@/stores/graphStore'
import type { GraphData } from '@/services/apiService'

/**
 * Convert Vis.js graph data format to Sigma.js (Graphology) format
 */
export const convertVisDataToSigmaFormat = (visData: GraphData): {
  rawGraph: RawGraph
  sigmaGraph: UndirectedGraph
} => {
  const nodeIdMap: Record<string, number> = {}
  const edgeIdMap: Record<string, number> = {}

  // Process nodes
  const nodes = visData.nodes.map((node, index) => {
    const nodeId = String(node.id)
    nodeIdMap[nodeId] = index

    // Get entity_type from group or default to 'concept'
    const entityType = (node as any).entity_type || node.group || 'concept'
    const color = resolveNodeColor(entityType, undefined).color

    // Use circular distribution for initial positioning
    // This will distribute nodes in a circular pattern like stars in space
    const angle = Math.random() * 2 * Math.PI; // Random angle between 0 and 2π
    const radius = Math.sqrt(Math.random()); // Square root for uniform distribution in circle
    const centerX = 0.5;
    const centerY = 0.5;
    const maxRadius = 0.4; // Limit the spread

    const x = centerX + maxRadius * radius * Math.cos(angle);
    const y = centerY + maxRadius * radius * Math.sin(angle);

    return {
      id: nodeId,
      labels: [nodeId],  // Display ID instead of entity_type
      properties: {
        entity_id: nodeId,
        entity_type: (node as any).entity_type || node.group || 'concept',
        description: (node as any).description || ''
      },
      size: 10, // Will be calculated later based on degree
      x,
      y,
      color,
      degree: 0 // Will be calculated
    }
  })

  // Process edges
  const edges = visData.edges.map((edge, index) => {
    const edgeId = String(edge.id)
    edgeIdMap[edgeId] = index

    return {
      id: edgeId,
      source: String(edge.from),
      target: String(edge.to),
      type: 'related',
      properties: {
        keywords: edge.label,
        weight: 1
      },
      dynamicId: '' // Will be set when adding to sigma graph
    }
  })

  // Calculate node degrees
  for (const edge of edges) {
    const sourceIndex = nodeIdMap[edge.source]
    const targetIndex = nodeIdMap[edge.target]

    if (sourceIndex !== undefined && targetIndex !== undefined) {
      nodes[sourceIndex].degree += 1
      nodes[targetIndex].degree += 1
    }
  }

  // Calculate node sizes based on degree
  let minDegree = Number.MAX_SAFE_INTEGER
  let maxDegree = 0

  for (const node of nodes) {
    minDegree = Math.min(minDegree, node.degree)
    maxDegree = Math.max(maxDegree, node.degree)
  }

  const range = maxDegree - minDegree
  if (range > 0) {
    const sizeRange = maxNodeSize - minNodeSize
    for (const node of nodes) {
      node.size = Math.round(
        minNodeSize + sizeRange * Math.pow((node.degree - minDegree) / range, 0.5)
      )
    }
  }

  // Create RawGraph
  const rawGraph = new RawGraph()
  rawGraph.nodes = nodes
  rawGraph.edges = edges
  rawGraph.nodeIdMap = nodeIdMap
  rawGraph.edgeIdMap = edgeIdMap

  // Create Sigma Graph
  const sigmaGraph = new UndirectedGraph()

  // Add nodes
  for (const node of nodes) {
    sigmaGraph.addNode(node.id, {
      label: node.labels.join(', '),
      color: node.color,
      x: node.x,
      y: node.y,
      size: node.size,
      borderColor: nodeBorderColor,
      borderSize: 0.2
    })
  }

  // Debug: log first few nodes
  console.log('graphDataConverter: Created sigma graph', {
    nodeCount: sigmaGraph.order,
    edgeCount: sigmaGraph.size,
    sampleNodes: sigmaGraph.nodes().slice(0, 3).map(id => ({
      id,
      attributes: sigmaGraph.getNodeAttributes(id)
    }))
  })

  // Add edges
  for (const edge of edges) {
    const weight = edge.properties?.weight !== undefined ? Number(edge.properties.weight) : 1

    edge.dynamicId = sigmaGraph.addEdge(edge.source, edge.target, {
      label: edge.properties?.keywords || undefined,
      size: weight,
      originalWeight: weight,
      type: 'curvedNoArrow'
    })
  }

  // Build dynamic edge map
  rawGraph.buildDynamicMap()

  return { rawGraph, sigmaGraph }
}

/**
 * Validate graph data structure
 */
export const validateGraphData = (data: GraphData): boolean => {
  if (!data || !Array.isArray(data.nodes) || !Array.isArray(data.edges)) {
    return false
  }

  if (data.nodes.length === 0) {
    return false
  }

  for (const node of data.nodes) {
    if (!node.id) {
      return false
    }
  }

  for (const edge of data.edges) {
    if (!edge.id || !edge.from || !edge.to) {
      return false
    }
  }

  return true
}

/**
 * Create an empty graph with a placeholder node
 */
export const createEmptyGraph = (): UndirectedGraph => {
  const emptyGraph = new UndirectedGraph()
  emptyGraph.addNode('empty-graph-node', {
    label: 'No Data Available',
    color: '#5D6D7E',
    x: 0.5,
    y: 0.5,
    size: 15,
    borderColor: nodeBorderColor,
    borderSize: 0.2
  })
  return emptyGraph
}
