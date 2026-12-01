import { normalizeDocumentVisionBaseUrl } from './documentVisionSettings'
import { validateTutorModel } from './tutorExplanation'

export type HouseholdDeepSeekProfile = {
  version: 1
  baseUrl: string
  model: string
  apiKey: string
}

export function validateHouseholdDeepSeekProfile(value: unknown): HouseholdDeepSeekProfile {
  const invalid = () => new Error('HOUSEHOLD_DEEPSEEK_PROFILE_INVALID')
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalid()
  const profile = value as Record<string, unknown>
  if (Object.keys(profile).sort().join(',') !== 'apiKey,baseUrl,model,version'
      || profile.version !== 1 || typeof profile.baseUrl !== 'string' || profile.baseUrl.includes('@')
      || typeof profile.apiKey !== 'string' || !/^[!-~]{16,512}$/.test(profile.apiKey)) throw invalid()
  try {
    return {
      version: 1,
      baseUrl: normalizeDocumentVisionBaseUrl(profile.baseUrl),
      model: validateTutorModel(profile.model),
      apiKey: profile.apiKey,
    }
  } catch { throw invalid() }
}
