import { pathToFileURL } from 'node:url'

export const runtimeWebPreferences = {
  sandbox: true,
  contextIsolation: true,
  nodeIntegration: false,
  backgroundThrottling: false,
} as const

export function resolvePrimaryRendererUrl(packaged: boolean, developmentUrl: string | undefined, rendererFile: string): string {
  return !packaged && developmentUrl ? new URL(developmentUrl).href : pathToFileURL(rendererFile).href
}

export function isPrimaryRendererUrl(actual: string, expected: string): boolean {
  try {
    const loaded = new URL(actual), entry = new URL(expected)
    loaded.hash = ''
    entry.hash = ''
    return loaded.href === entry.href
  } catch { return false }
}
