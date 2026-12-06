import { create } from 'zustand'
import { persist, createJSONStorage } from 'zustand/middleware'

type Theme = 'dark' | 'light' | 'system'

interface SettingsState {
  // Graph viewer settings
  showPropertyPanel: boolean
  showNodeSearchBar: boolean
  showLegend: boolean
  setShowLegend: (show: boolean) => void

  showNodeLabel: boolean
  enableNodeDrag: boolean

  showEdgeLabel: boolean
  enableHideUnselectedEdges: boolean
  enableEdgeEvents: boolean

  minEdgeSize: number
  setMinEdgeSize: (size: number) => void

  maxEdgeSize: number
  setMaxEdgeSize: (size: number) => void

  graphQueryMaxDepth: number
  setGraphQueryMaxDepth: (depth: number) => void

  graphMaxNodes: number
  setGraphMaxNodes: (nodes: number) => void

  graphLayoutMaxIterations: number
  setGraphLayoutMaxIterations: (iterations: number) => void

  // App settings
  theme: Theme
  setTheme: (theme: Theme) => void

  // Query label for graph filtering
  queryLabel: string
  setQueryLabel: (queryLabel: string) => void
}

const useSettingsStore = create<SettingsState>()(
  persist(
    (set) => ({
      theme: 'system',
      showPropertyPanel: true,
      showNodeSearchBar: true,
      showLegend: false,

      showNodeLabel: true,
      enableNodeDrag: true,

      showEdgeLabel: false,
      enableHideUnselectedEdges: true,
      enableEdgeEvents: false,

      minEdgeSize: 1,
      maxEdgeSize: 4,

      graphQueryMaxDepth: 3,
      graphMaxNodes: 1000,
      graphLayoutMaxIterations: 15,

      queryLabel: '',

      setTheme: (theme: Theme) => set({ theme }),

      setGraphLayoutMaxIterations: (iterations: number) =>
        set({
          graphLayoutMaxIterations: iterations
        }),

      setQueryLabel: (queryLabel: string) =>
        set({
          queryLabel
        }),

      setGraphQueryMaxDepth: (depth: number) => set({ graphQueryMaxDepth: depth }),
      setGraphMaxNodes: (nodes: number) => set({ graphMaxNodes: nodes }),
      setMinEdgeSize: (size: number) => set({ minEdgeSize: size }),
      setMaxEdgeSize: (size: number) => set({ maxEdgeSize: size }),
      setShowLegend: (show: boolean) => set({ showLegend: show }),
    }),
    {
      name: 'kng-settings-storage',
      storage: createJSONStorage(() => localStorage),
      version: 2
    }
  )
)

export { useSettingsStore, type Theme }
