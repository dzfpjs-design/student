import { normalizeDocumentVisionBaseUrl, validateDocumentVisionModel } from '../shared/documentVisionSettings'
import type { CloudAsrConfig } from './asr-settings'

export type DedicatedDocumentVision = {
  provider: 'openai_compatible'
  baseUrl: string
  model: string
  apiKey: string
  pageInkEnabled: boolean
}

// An unreadable saved selection disables outbound vision. Only a missing
// selection uses the household's existing same-origin DashScope policy.
export type DocumentVisionSelection = DedicatedDocumentVision | { provider: 'unavailable' } | null

export type DocumentVisionConfig = {
  selection?: DocumentVisionSelection
  enabled?: boolean
  model?: 'qwen3-vl-plus' | 'qwen3-vl-flash'
  timeoutSeconds?: number
  maxOutputTokens?: number
  dailyRequestLimit?: number
  dailyTokenBudget?: number
  minIntervalSeconds?: number
}

export function dashscopeDocumentVisionBaseUrl(asr: CloudAsrConfig | null | undefined): string {
  const baseUrl = asr?.baseUrl.trim().replace(/\/+$/, '')
  const official = /^https:\/\/(?:dashscope\.aliyuncs\.com|dashscope-intl\.aliyuncs\.com|[a-z0-9][a-z0-9-]{0,62}\.(?:cn-beijing|ap-southeast-1|ap-northeast-1|us-east-1)\.maas\.aliyuncs\.com)\/compatible-mode\/v1$/
  return asr?.provider === 'dashscope' && asr.apiKey.trim() && baseUrl && official.test(baseUrl) ? baseUrl : ''
}

export function conflictsWithAsrKey(value: string, asr?: CloudAsrConfig | null): boolean {
  return !!asr && (value === asr.apiKey.trim() || value === asr.documentVisionApiKey?.trim())
}

export function validateDedicatedVisionKey(value: unknown, asr?: CloudAsrConfig | null): string {
  if (typeof value !== 'string' || !/^[!-~]{8,512}$/.test(value)) throw Error('DOCUMENT_VISION_KEY_INVALID')
  if (conflictsWithAsrKey(value, asr)) throw Error('DOCUMENT_VISION_DEDICATED_KEY_REQUIRED')
  return value
}

export function deriveDocumentVisionEnvironment(
  asr: CloudAsrConfig | null | undefined,
  config: DocumentVisionConfig = {}
): NodeJS.ProcessEnv {
  const selection = config.selection
  const disabled = { HSC_DOCUMENT_VISION_ENABLED: '0' }
  if (config.enabled === false) return disabled
  let route: NodeJS.ProcessEnv
  if (selection) {
    if (selection.provider !== 'openai_compatible' || selection.pageInkEnabled !== true) return disabled
    try {
      route = {
        HSC_DOCUMENT_VISION_PROVIDER: 'openai_compatible',
        HSC_DOCUMENT_VISION_CREDENTIAL_SOURCE: 'dedicated_vision',
        HSC_DOCUMENT_VISION_BASE_URL: normalizeDocumentVisionBaseUrl(selection.baseUrl),
        HSC_DOCUMENT_VISION_MODEL: validateDocumentVisionModel(selection.model),
        HSC_DOCUMENT_VISION_API_KEY: validateDedicatedVisionKey(selection.apiKey, asr),
      }
    } catch { return disabled }
  } else {
    const baseUrl = dashscopeDocumentVisionBaseUrl(asr)
    if (!baseUrl) return disabled
    route = {
      HSC_DOCUMENT_VISION_CREDENTIAL_SOURCE: 'asr_same_origin',
      HSC_DOCUMENT_VISION_BASE_URL: baseUrl,
      HSC_DOCUMENT_VISION_MODEL: config.model ?? 'qwen3-vl-plus',
      ...(asr?.documentVisionApiKey ? { HSC_DOCUMENT_VISION_API_KEY: asr.documentVisionApiKey } : {}),
    }
  }
  return {
    ...route,
    HSC_DOCUMENT_VISION_ENABLED: '1',
    HSC_DOCUMENT_VISION_TIMEOUT_SECONDS: String(config.timeoutSeconds ?? 60),
    HSC_DOCUMENT_VISION_MAX_OUTPUT_TOKENS: String(config.maxOutputTokens ?? 4096),
    HSC_DOCUMENT_VISION_DAILY_REQUEST_LIMIT: String(config.dailyRequestLimit ?? 0),
    HSC_DOCUMENT_VISION_DAILY_TOKEN_BUDGET: String(config.dailyTokenBudget ?? 0),
    HSC_DOCUMENT_VISION_MIN_INTERVAL_SECONDS: String(config.minIntervalSeconds ?? 2),
  }
}
