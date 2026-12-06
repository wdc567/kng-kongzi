import { useEffect, useState } from 'react'
import { Button, message, Popconfirm } from 'antd'
import useGraphStore, { type RawNodeType, type RawEdgeType } from '@/stores/graphStore'
import Text from '@/components/ui/Text'
import EntityEditDialog from './EntityEditDialog'
import RelationEditDialog from './RelationEditDialog'
import apiService from '@/services/apiService'
import { t } from '@/i18n'
import './PropertiesView.less'

interface PropertiesViewProps {
  visible?: boolean
  selectedFile?: { name: string } | null
  onReload?: () => void
}

type NodeType = RawNodeType & {
  relationships: {
    type: string
    id: string
    label: string
  }[]
}

type EdgeType = RawEdgeType & {
  sourceNode?: RawNodeType
  targetNode?: RawNodeType
}

const PropertiesView: React.FC<PropertiesViewProps> = ({ onReload }) => {
  const selectedNode = useGraphStore((state) => state.selectedNode)
  const focusedNode = useGraphStore((state) => state.focusedNode)
  const selectedEdge = useGraphStore((state) => state.selectedEdge)
  const focusedEdge = useGraphStore((state) => state.focusedEdge)
  const getNode = useGraphStore((state) => state.getNode)
  const getEdge = useGraphStore((state) => state.getEdge)
  const sigmaGraph = useGraphStore((state) => state.sigmaGraph)
  const rawGraph = useGraphStore((state) => state.rawGraph)

  const [currentElement, setCurrentElement] = useState<NodeType | EdgeType | null>(null)
  const [currentType, setCurrentType] = useState<'node' | 'edge' | null>(null)

  // Dialog states
  const [entityDialogVisible, setEntityDialogVisible] = useState(false)
  const [relationDialogVisible, setRelationDialogVisible] = useState(false)

  // Refine node properties to include relationships
  const refineNodeProperties = (node: RawNodeType): NodeType => {
    const relationships: { type: string; id: string; label: string }[] = []

    if (sigmaGraph && rawGraph) {
      try {
        if (!sigmaGraph.hasNode(node.id)) {
          console.warn('Node not found in sigmaGraph:', node.id)
          return { ...node, relationships: [] }
        }

        const edges = sigmaGraph.edges(node.id)

        for (const edgeId of edges) {
          if (!sigmaGraph.hasEdge(edgeId)) continue

          const edge = rawGraph.getEdge(edgeId, true)
          if (edge) {
            const isTarget = node.id === edge.source
            const neighbourId = isTarget ? edge.target : edge.source

            if (!sigmaGraph.hasNode(neighbourId)) continue

            const neighbour = rawGraph.getNode(neighbourId)
            if (neighbour) {
              relationships.push({
                type: t('neighbor'),
                id: neighbourId,
                label: neighbour.properties['entity_id'] || neighbour.labels.join(', ')
              })
            }
          }
        }
      } catch (error) {
        console.error('Error refining node properties:', error)
      }
    }

    return {
      ...node,
      relationships
    }
  }

  // Refine edge properties to include source/target nodes
  const refineEdgeProperties = (edge: RawEdgeType): EdgeType => {
    let sourceNode: RawNodeType | undefined = undefined
    let targetNode: RawNodeType | undefined = undefined

    if (sigmaGraph && rawGraph) {
      try {
        if (sigmaGraph.hasNode(edge.source)) {
          sourceNode = rawGraph.getNode(edge.source)
        }

        if (sigmaGraph.hasNode(edge.target)) {
          targetNode = rawGraph.getNode(edge.target)
        }
      } catch (error) {
        console.error('Error refining edge properties:', error)
      }
    }

    return {
      ...edge,
      sourceNode,
      targetNode
    }
  }

  // Update current element when selection changes
  useEffect(() => {
    let type: 'node' | 'edge' | null = null
    let element: RawNodeType | RawEdgeType | null = null

    if (focusedNode) {
      type = 'node'
      element = getNode(focusedNode)
    } else if (selectedNode) {
      type = 'node'
      element = getNode(selectedNode)
    } else if (focusedEdge) {
      type = 'edge'
      element = getEdge(focusedEdge, true)
    } else if (selectedEdge) {
      type = 'edge'
      element = getEdge(selectedEdge, true)
    }

    if (element) {
      if (type === 'node') {
        setCurrentElement(refineNodeProperties(element as any))
      } else {
        setCurrentElement(refineEdgeProperties(element as any))
      }
      setCurrentType(type)
    } else {
      setCurrentElement(null)
      setCurrentType(null)
    }
  }, [focusedNode, selectedNode, focusedEdge, selectedEdge, getNode, getEdge, sigmaGraph, rawGraph])

  if (!currentElement) {
    return null
  }

  const handleEditEntity = () => {
    if (currentElement && currentType === 'node') {
      setEntityDialogVisible(true)
    }
  }

  const handleDeleteEntity = async () => {
    if (currentElement && currentType === 'node') {
      try {
        const node = currentElement as NodeType
        const entityName = node.properties?.['entity_id'] || node.labels?.[0] || ''
        await apiService.deleteEntity(entityName)
        message.success(t('entityDeletedSuccess'))
        onReload?.() // Call parent's reload function
        useGraphStore.getState().clearSelection()
      } catch (error: any) {
        message.error(t('deleteFailed', { message: error.message || t('unknownError') }))
      }
    }
  }

  const handleEditRelation = () => {
    if (currentElement && currentType === 'edge') {
      setRelationDialogVisible(true)
    }
  }

  const handleDeleteRelation = async () => {
    if (currentElement && currentType === 'edge') {
      try {
        const edge = currentElement as EdgeType
        const sourceName = edge.sourceNode?.properties?.['entity_id'] || edge.source || ''
        const targetName = edge.targetNode?.properties?.['entity_id'] || edge.target || ''
        await apiService.deleteRelation(sourceName, targetName)
        message.success(t('relationDeletedSuccess'))
        onReload?.() // Call parent's reload function
        useGraphStore.getState().clearSelection()
      } catch (error: any) {
        message.error(t('deleteFailed', { message: error.message || t('unknownError') }))
      }
    }
  }

  return (
    <>
      <div className="properties-view-panel">
        {currentType === 'node' && currentElement ? (
          <NodePropertiesView
            node={currentElement as NodeType}
            onEdit={handleEditEntity}
            onDelete={handleDeleteEntity}
          />
        ) : currentType === 'edge' && currentElement ? (
          <EdgePropertiesView
            edge={currentElement as EdgeType}
            onEdit={handleEditRelation}
            onDelete={handleDeleteRelation}
          />
        ) : null}
      </div>

      {/* Entity Edit Dialog */}
      <EntityEditDialog
        visible={entityDialogVisible}
        onClose={() => setEntityDialogVisible(false)}
        onSuccess={() => onReload?.()}
        entityName={currentType === 'node' && currentElement ? ((currentElement as NodeType)?.properties?.['entity_id'] || (currentElement as NodeType)?.labels?.[0] || '') : ''}
        entityType={currentType === 'node' && currentElement ? ((currentElement as NodeType)?.properties?.['entity_type'] || (currentElement as NodeType)?.labels?.[0] || '') : ''}
        description={currentType === 'node' && currentElement ? ((currentElement as NodeType)?.properties?.['description'] || '') : ''}
      />

      {/* Relation Edit Dialog */}
      <RelationEditDialog
        visible={relationDialogVisible}
        onClose={() => setRelationDialogVisible(false)}
        onSuccess={() => onReload?.()}
        source={currentType === 'edge' && currentElement ? ((currentElement as EdgeType)?.sourceNode?.properties?.['entity_id'] || (currentElement as EdgeType)?.source || '') : ''}
        target={currentType === 'edge' && currentElement ? ((currentElement as EdgeType)?.targetNode?.properties?.['entity_id'] || (currentElement as EdgeType)?.target || '') : ''}
        description={currentType === 'edge' && currentElement ? ((currentElement as EdgeType)?.properties?.['description'] || '') : ''}
        keywords={currentType === 'edge' && currentElement ? ((currentElement as EdgeType)?.properties?.['keywords'] || '') : ''}
        weight={currentType === 'edge' && currentElement ? ((currentElement as EdgeType)?.properties?.['weight'] || 1.0) : 1.0}
      />
    </>
  )
}

const PropertyRow: React.FC<{
  name: string
  value: any
  onClick?: () => void
  tooltip?: string
}> = ({ name, value, onClick, tooltip }) => {
  // Format value to convert <SEP> to newlines
  const formatValue = (val: any): string => {
    if (typeof val === 'string') {
      return val.replace(/<SEP>/g, ';\n')
    }
    return typeof val === 'string' ? val : JSON.stringify(val, null, 2)
  }

  const formattedValue = formatValue(value)
  const formattedTooltip = tooltip || formatValue(value)

  return (
    <div className="property-row">
      <span className="property-name">{name}:</span>
      <Text
        className="property-value"
        text={formattedValue}
        tooltip={formattedTooltip}
        side="left"
        onClick={onClick}
      />
    </div>
  )
}

const NodePropertiesView: React.FC<{
  node: NodeType
  onEdit: () => void
  onDelete: () => void
}> = ({ node, onEdit, onDelete }) => {
  return (
    <div className="node-properties-view">
      <div className="properties-actions">
        <Button size="small" onClick={onEdit}>
          {t('edit')}
        </Button>
        <Popconfirm
          title={t('confirmDeleteEntity')}
          description={t('deleteEntityAlsoRelations')}
          onConfirm={onDelete}
          okText={t('ok')}
          cancelText={t('cancel')}
        >
          <Button size="small" danger>
            {t('delete')}
          </Button>
        </Popconfirm>
      </div>
      <h3 className="properties-header properties-header-node">{t('node')}</h3>
      <div className="properties-section">
        <PropertyRow name={t('id')} value={String(node.id)} />
        <PropertyRow
          name={t('labels')}
          value={node.labels.join(', ')}
          onClick={() => {
            useGraphStore.getState().setSelectedNode(node.id, true)
          }}
        />
        <PropertyRow name={t('degree')} value={node.degree} />
      </div>

      <h3 className="properties-header properties-header-properties">{t('properties')}</h3>
      <div className="properties-section">
        {Object.keys(node.properties)
          .sort()
          .map((name) => {
            if (name === 'created_at' || name === 'truncate') return null
            return (
              <PropertyRow
                key={name}
                name={name}
                value={node.properties[name]}
              />
            )
          })}
      </div>

      {node.relationships.length > 0 && (
        <>
          <h3 className="properties-header properties-header-relations">{t('relations')}</h3>
          <div className="properties-section">
            {node.relationships.map(({ type, id, label }) => (
              <PropertyRow
                key={id}
                name={type}
                value={label}
                onClick={() => {
                  useGraphStore.getState().setSelectedNode(id, true)
                }}
              />
            ))}
          </div>
        </>
      )}
    </div>
  )
}

const EdgePropertiesView: React.FC<{
  edge: EdgeType
  onEdit: () => void
  onDelete: () => void
}> = ({ edge, onEdit, onDelete }) => {
  return (
    <div className="edge-properties-view">
      <div className="properties-actions">
        <Button size="small" onClick={onEdit}>
          {t('edit')}
        </Button>
        <Popconfirm
          title={t('confirmDeleteRelation')}
          onConfirm={onDelete}
          okText={t('ok')}
          cancelText={t('cancel')}
        >
          <Button size="small" danger>
            {t('delete')}
          </Button>
        </Popconfirm>
      </div>
      <h3 className="properties-header properties-header-edge">{t('edge')}</h3>
      <div className="properties-section">
        <PropertyRow name={t('id')} value={edge.id} />
        {edge.type && <PropertyRow name={t('type')} value={edge.type} />}
        <PropertyRow
          name={t('source')}
          value={edge.sourceNode ? edge.sourceNode.labels.join(', ') : edge.source}
          onClick={() => {
            useGraphStore.getState().setSelectedNode(edge.source, true)
          }}
        />
        <PropertyRow
          name={t('target')}
          value={edge.targetNode ? edge.targetNode.labels.join(', ') : edge.target}
          onClick={() => {
            useGraphStore.getState().setSelectedNode(edge.target, true)
          }}
        />
      </div>

      <h3 className="properties-header properties-header-properties">{t('properties')}</h3>
      <div className="properties-section">
        {Object.keys(edge.properties)
          .sort()
          .map((name) => {
            if (name === 'created_at' || name === 'truncate') return null
            return (
              <PropertyRow
                key={name}
                name={name}
                value={edge.properties[name]}
              />
            )
          })}
      </div>
    </div>
  )
}

export default PropertiesView
