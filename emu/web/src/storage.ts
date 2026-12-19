export interface Region {
  id: string
  owner: string
  name: string
  size: number
  mapping: string
  access: string
  payload?: string
  offset?: number
  payload_size?: number
  override?: { file: string; start: number; end: number }
  present: boolean
  source?: string
  output?: string
  read?: number | null
  written?: number
}

export async function fetchStorage(): Promise<Region[]> {
  const response = await fetch('/api/storage', { cache: 'no-store' })
  if (!response.ok) throw new Error(response.statusText)
  return response.json()
}
