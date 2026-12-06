import { create } from 'zustand'

interface FileSelectionState {
  selectedPaths: Set<string>
  togglePath: (path: string) => void
  selectAll: (paths: string[]) => void
  deselectAll: (paths: string[]) => void
  setFilePaths: (paths: string[]) => void  // 直接设置选中文件（替换而非追加）
  clear: () => void
  isSelected: (path: string) => boolean
  selectedArray: () => string[]
}

const useFileSelectionStore = create<FileSelectionState>()((set, get) => ({
  selectedPaths: new Set<string>(),

  togglePath: (path: string) => {
    set(state => {
      const next = new Set(state.selectedPaths)
      if (next.has(path)) {
        next.delete(path)
      } else {
        next.add(path)
      }
      return { selectedPaths: next }
    })
  },

  selectAll: (paths: string[]) => {
    set(state => {
      const next = new Set(state.selectedPaths)
      for (const p of paths) {
        next.add(p)
      }
      return { selectedPaths: next }
    })
  },

  deselectAll: (paths: string[]) => {
    set(state => {
      const next = new Set(state.selectedPaths)
      for (const p of paths) {
        next.delete(p)
      }
      return { selectedPaths: next }
    })
  },

  setFilePaths: (paths: string[]) => {
    set({ selectedPaths: new Set(paths) })
  },

  clear: () => {
    set({ selectedPaths: new Set<string>() })
  },

  isSelected: (path: string) => {
    return get().selectedPaths.has(path)
  },

  selectedArray: () => {
    return Array.from(get().selectedPaths)
  },
}))

export { useFileSelectionStore }
