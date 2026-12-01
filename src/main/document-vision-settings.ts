import type { HouseholdRoutes } from './household-deepseek-routing'
import { safeStorage } from 'electron'
import { randomUUID } from 'node:crypto'
import { open, rename, unlink } from 'node:fs/promises'
import { join } from 'node:path'
import { isDeepStrictEqual } from 'node:util'
import {
  normalizeDocumentVisionBaseUrl, validateDocumentVisionModel, type DocumentVisionCommand, type DocumentVisionSummary,
} from '../shared/documentVisionSettings'
import type { CloudAsrConfig } from './asr-settings'
import { conflictsWithAsrKey, dashscopeDocumentVisionBaseUrl, validateDedicatedVisionKey, type DedicatedDocumentVision, type DocumentVisionSelection } from './document-vision-route'

const settingsName = 'document-vision-settings.bin'
const missing = (error: unknown): boolean => (error as NodeJS.ErrnoException)?.code === 'ENOENT'

function protectedStorageAvailable(): boolean {
  return safeStorage.isEncryptionAvailable() && !(process.platform === 'linux' && safeStorage.getSelectedStorageBackend?.() === 'basic_text')
}

function readDedicated(value: DedicatedDocumentVision, asr?: CloudAsrConfig | null): DedicatedDocumentVision {
  if (value?.provider !== 'openai_compatible' || typeof value.pageInkEnabled !== 'boolean') throw Error('DOCUMENT_VISION_SELECTION_INVALID')
  return {
    provider: 'openai_compatible',
    baseUrl: normalizeDocumentVisionBaseUrl(value.baseUrl),
    model: validateDocumentVisionModel(value.model),
    apiKey: validateDedicatedVisionKey(value.apiKey, asr),
    pageInkEnabled: value.pageInkEnabled,
  }
}

export async function loadDocumentVisionSelection(directory: string): Promise<DocumentVisionSelection> {
  let file
  try { file = await open(join(directory, settingsName), 'r') }
  catch (error) { return missing(error) ? null : { provider: 'unavailable' } }
  try {
    if (!protectedStorageAvailable()) throw Error()
    const stat = await file.stat()
    if (!stat.isFile() || !stat.size || stat.size > 16_384) throw Error()
    const bytes = Buffer.alloc(stat.size + 1)
    const { bytesRead } = await file.read(bytes)
    if (bytesRead !== stat.size) throw Error()
    const saved = JSON.parse(safeStorage.decryptString(bytes.subarray(0, bytesRead)))
    if (saved.version !== 1) throw Error()
    return readDedicated(saved)
  } catch { return { provider: 'unavailable' } }
  finally { await file.close() }
}

function summary(selection: DocumentVisionSelection, asr: CloudAsrConfig | null): DocumentVisionSummary {
  const dashscope = dashscopeDocumentVisionBaseUrl(asr)
  const custom = selection?.provider === 'openai_compatible' ? selection : null
  const dedicatedKeyConflict = !!custom && conflictsWithAsrKey(custom.apiKey, asr)
  return {
    provider: selection ? 'openai_compatible' : 'dashscope',
    dashscopeHost: dashscope ? new URL(dashscope).host : '',
    baseUrl: custom?.baseUrl ?? '', model: custom?.model ?? '', keyConfigured: !!custom && !dedicatedKeyConflict,
    pageInkEnabled: !!custom?.pageInkEnabled && !dedicatedKeyConflict,
    ...(dedicatedKeyConflict ? { dedicatedKeyConflict: true } : {}),
    ...(selection?.provider === 'unavailable' ? { configurationUnreadable: true } : {}),
  }
}

type Dependencies = {
  directory: string
  householdRoutes?: () => Promise<HouseholdRoutes | null>
  setHouseholdVisionEnabled?: (enabled: boolean) => Promise<HouseholdRoutes>
  authorize: () => Promise<void>
  loadAsr: () => Promise<CloudAsrConfig | null>
  apply: (selection: DocumentVisionSelection) => Promise<number | undefined>
}

// Main serializes saves with all cloud provider mutations. The final authority
// check is inside the staged write so a relock cannot publish the new recipient.
export async function handleDocumentVisionSettings(deps: Dependencies, command: DocumentVisionCommand): Promise<DocumentVisionSummary> {
  await deps.authorize()
  if (!command || (command.action !== 'get' && (command.action !== 'save' || command.confirmed !== true))) throw Error('DOCUMENT_VISION_CONFIRMATION_REQUIRED')
  const managed = await deps.householdRoutes?.()
  if (managed) {
    const asr = await deps.loadAsr()
    await deps.authorize()
    if (command.action === 'get') return { ...summary(managed.vision, asr), householdManaged: true, modelEnabled: managed.modelEnabled }
    if (!managed.modelEnabled || command.provider !== 'openai_compatible' || command.baseUrl !== managed.vision.baseUrl || command.model !== managed.vision.model ||
      command.apiKey !== '' || typeof command.pageInkEnabled !== 'boolean' || !deps.setHouseholdVisionEnabled) throw Error('HOUSEHOLD_MODEL_MANAGED')
    const route = await deps.setHouseholdVisionEnabled(command.pageInkEnabled)
    return { ...summary(route.vision, asr), householdManaged: true, modelEnabled: route.modelEnabled, runtimeApplied: true }
  }
  const [previous, asr] = await Promise.all([loadDocumentVisionSelection(deps.directory), deps.loadAsr()])
  if (command.action === 'get') {
    await deps.authorize()
    return summary(previous, asr)
  }
  const path = join(deps.directory, settingsName)
  let selected: DocumentVisionSelection = null
  if (command.provider === 'dashscope') {
    await deps.authorize()
    await unlink(path).catch(error => { if (!missing(error)) throw Error('DOCUMENT_VISION_SAVE_FAILED') })
  } else {
    if (command.provider !== 'openai_compatible' || typeof command.apiKey !== 'string') throw Error('DOCUMENT_VISION_SELECTION_INVALID')
    const baseUrl = normalizeDocumentVisionBaseUrl(command.baseUrl)
    const preserved = previous?.provider === 'openai_compatible' && previous.baseUrl === baseUrl ? previous.apiKey : ''
    selected = readDedicated({ ...command, baseUrl, apiKey: command.apiKey || preserved }, asr)
    if (!protectedStorageAvailable()) throw Error('DOCUMENT_VISION_STORAGE_UNAVAILABLE')
    const staged = join(deps.directory, settingsName + '.' + randomUUID() + '.tmp')
    try {
      const bytes = safeStorage.encryptString(JSON.stringify({ version: 1, ...selected }))
      const file = await open(staged, 'wx', 0o600)
      try {
        await file.writeFile(bytes)
        await file.sync()
      } finally { await file.close() }
      await deps.authorize()
      await rename(staged, path)
    } finally { await unlink(staged).catch(() => undefined) }
  }
  const readback = await loadDocumentVisionSelection(deps.directory)
  const saved = isDeepStrictEqual(readback, selected) ? readback : { provider: 'unavailable' as const }
  const receipt = summary(saved, asr)
  try {
    const epoch = await deps.apply(saved)
    return { ...receipt, runtimeApplied: true, appliedRuntimeEpoch: epoch }
  } catch { return { ...receipt, runtimeApplied: false, previousRuntimeMayStillRun: true } }
}
