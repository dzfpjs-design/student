import { validateTutorEndpoint } from './tutorExplanation'

export type DocumentVisionCommand =
  | { action: 'get' }
  | { action: 'save'; provider: 'dashscope'; confirmed: true }
  | { action: 'save'; provider: 'openai_compatible'; baseUrl: string; model: string; apiKey: string; pageInkEnabled: boolean; confirmed: true }

export type DocumentVisionSummary = {
  householdManaged?: boolean
  modelEnabled?: boolean
  provider: 'dashscope' | 'openai_compatible'
  dashscopeHost: string
  baseUrl: string
  model: string
  keyConfigured: boolean
  pageInkEnabled: boolean
  dedicatedKeyConflict?: boolean
  configurationUnreadable?: boolean
  runtimeApplied?: boolean
  appliedRuntimeEpoch?: number
  previousRuntimeMayStillRun?: boolean
}

export function normalizeDocumentVisionBaseUrl(value: unknown): string {
  try {
    const baseUrl = validateTutorEndpoint(value)
    const host = new URL(baseUrl).hostname
    if (/(?:^|\.)(?:internal|localdomain|home\.arpa)$/.test(host)) throw Error()
    return baseUrl
  } catch { throw Error('DOCUMENT_VISION_URL_INVALID') }
}

export function validateDocumentVisionModel(value: unknown): string {
  if (typeof value !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,179}$/.test(value)) throw Error('DOCUMENT_VISION_MODEL_INVALID')
  return value
}
