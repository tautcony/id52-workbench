import { inject, type InjectionKey } from 'vue'
import type { useEmulator } from './composables/useEmulator'

export const consoleKey: InjectionKey<ReturnType<typeof useEmulator>> = Symbol('ID-52')

export function useConsole() {
  const instance = inject(consoleKey)
  if (!instance) throw new Error('Missing emulator session')
  return instance
}

export const fmt = (n = 0) => n.toLocaleString('en-US')
export const hex = (n: number, width = 8) => n.toString(16).toUpperCase().padStart(width, '0')
