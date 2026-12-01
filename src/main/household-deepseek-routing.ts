import { randomUUID } from 'node:crypto'
import { readFile, rename, unlink, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { householdDocumentVisionSelection, householdModelConfig, householdTutorExplanationConfig, loadHouseholdDeepSeekProfile } from './household-deepseek-profile'
import { loadDocumentVisionSelection } from './document-vision-settings'
import { isHouseholdModelSuppressed } from './household-provisioning'

type Channel = 'model' | 'vision'
const preferenceFile = (directory: string, channel: Channel) => join(directory, 'household-deepseek-' + channel + '.enabled')

async function readPreference(directory: string, channel: Channel): Promise<boolean | null> {
  try {
    const saved = await readFile(preferenceFile(directory, channel), 'utf8')
    if (saved === 'on' || saved === 'off') return saved === 'on'
    throw Error()
  } catch (error) {
    if ((error as NodeJS.ErrnoException)?.code === 'ENOENT') return null
    throw Error('HOUSEHOLD_MODEL_PREFERENCE_UNREADABLE')
  }
}

export async function saveHouseholdChannel(directory: string, channel: Channel, enabled: boolean, authorize?: () => Promise<void>): Promise<void> {
  const target = preferenceFile(directory, channel)
  const staged = target + '.' + randomUUID()
  try {
    await writeFile(staged, enabled ? 'on' : 'off', { flag: 'wx', mode: 0o600, flush: true })
    await authorize?.()
    await rename(staged, target)
  } finally { await unlink(staged).catch(() => undefined) }
}

export async function loadHouseholdRoutes(directory: string, resources?: string) {
  const profile = await loadHouseholdDeepSeekProfile(directory, resources)
  if (!profile) return null
  const [modelOverride, visionOverride] = await Promise.all([readPreference(directory, 'model'), readPreference(directory, 'vision')])
  const modelEnabled = modelOverride ?? !(await isHouseholdModelSuppressed(directory))
  let visionEnabled = visionOverride
  if (visionEnabled === null) {
    const previous = await loadDocumentVisionSelection(directory)
    visionEnabled = previous === null || (previous.provider === 'openai_compatible' && previous.pageInkEnabled)
  }
  const model = householdModelConfig(profile)
  const tutor = householdTutorExplanationConfig(profile)
  const vision = { ...householdDocumentVisionSelection(profile), pageInkEnabled: modelEnabled && visionEnabled }
  return { model, tutor, vision, modelEnabled, modelConfig: modelEnabled ? model : null,
    tutorExplanationConfig: modelEnabled ? tutor : null, documentVisionSelection: vision }
}

export type HouseholdRoutes = NonNullable<Awaited<ReturnType<typeof loadHouseholdRoutes>>>
