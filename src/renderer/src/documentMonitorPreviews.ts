import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { ApiError, localApi, type DocumentPaperContext } from './api'
import type { DocumentInspectionOutput } from './cameraDeviceRuntime'
import { contentChanged, extractDocumentFrameFeatures, type DocumentFrameFeatures, type DocumentInkRegions } from './documentFrameMonitor'
import type { DocumentOcrPreview, DocumentOcrPreviewPhase } from './types'
import { broadSpatialChange, DocumentPreviewPageEpoch, type DocumentPreviewPageBoundary, type DocumentPreviewSceneChange } from './documentPreviewPageEpoch'

const sampleCount = 4
const minimumSpan = 1_500
const maximumGap = 1_250
const maximumMotion = 1
const minimumAttemptInterval = 20_000
const refreshAttemptInterval = 5 * 60_000
const receiptPollInterval = 4_000
// Preview and full-page OCR use the same local reader. Allow two receipt
// checks, but never let a missing response indefinitely block a clear sheet.
const previewReaderWaitMs = 10_000
const previewPixelChange = 12
type PreviewDiagnostic = 'started' | 'saved' | 'unconfirmed' | 'resolve_saved' | 'resolve_retired' | 'resolve_source_blocked' | 'refresh_due' | 'region_ready'
const previewErrorCodes = new Set(['DOCUMENT_PREVIEW_SOURCE_CHANGED', 'DOCUMENT_PREVIEW_ACTION_CONFLICT',
  'DOCUMENT_PREVIEW_RETIRED', 'DOCUMENT_PREVIEW_OCR_FAILED', 'DOCUMENT_PREVIEW_RESOLUTION_MISMATCH', 'DOCUMENT_OCR_BUSY'])

function previewDiagnostic(event: PreviewDiagnostic, startedAt: number, count?: number, error?: unknown): void {
  const details: { latency_ms: number; count?: number; error_code?: string } = {
    latency_ms: Math.max(0, Math.min(300_000, Date.now() - startedAt))
  }
  if (count !== undefined && Number.isFinite(count)) details.count = Math.max(0, Math.min(10_000, Math.floor(count)))
  if (error !== undefined) {
    const code = error instanceof ApiError ? error.code : error instanceof Error ? error.message : undefined
    details.error_code = code && previewErrorCodes.has(code) ? code : 'DOCUMENT_PREVIEW_RESULT_UNCONFIRMED'
  }
  try { void window.desktop?.recordRendererDiagnostic?.({ event: `document.preview.${event}`,
    level: event === 'unconfirmed' || event === 'resolve_source_blocked' ? 'warn' : 'info', details })?.catch(() => undefined) }
  catch { /* Diagnostics cannot interrupt recognition or recovery. */ }
}

function previewBoundaryDiagnostic(decision: DocumentPreviewPageBoundary): void {
  const details = { preview_boundary_reason: decision.preview_boundary_reason, strong_cells: decision.strong_cells,
    quadrants: decision.quadrants, mean_residual: decision.mean_residual, exposure_offset_abs: decision.exposure_offset_abs,
    missing_elapsed_ms: decision.missing_elapsed_ms }
  try { void window.desktop?.recordRendererDiagnostic?.({ event: 'document.preview.page_boundary', level: 'info', details })?.catch(() => undefined) }
  catch { /* Optional diagnostics cannot affect token ownership or sampling. */ }
}

function previewSceneDiagnostic(decision: DocumentPreviewSceneChange): void {
  const details = { preview_scene_reason: decision.preview_scene_reason, scene_elapsed_ms: decision.scene_elapsed_ms,
    strong_cells: decision.strong_cells, quadrants: decision.quadrants, mean_residual: decision.mean_residual,
    exposure_offset_abs: decision.exposure_offset_abs, missing_elapsed_ms: decision.missing_elapsed_ms }
  try { void window.desktop?.recordRendererDiagnostic?.({ event: 'document.preview.scene_change', level: 'info', details })?.catch(() => undefined) }
  catch { /* Optional diagnostics cannot affect the capture domain. */ }
}

function acknowledgeRegisteredPreview(epoch: DocumentPreviewPageEpoch, attempt: PreviewAttempt, preview: DocumentOcrPreview): void {
  const draft = preview.page_draft
  if (attempt.pageToken && attempt.frameToken !== undefined && preview.client_action_id === attempt.actionId
      && preview.generation === attempt.generation && preview.phase === attempt.phase
      && draft?.page_token === attempt.pageToken && draft.merged
      && draft.alignment_method === 'local_orb_v1' && draft.registration?.method === 'local_orb_v1'
      && draft.registration.status === 'verified') epoch.acknowledgeRegistered(attempt.pageToken, attempt.frameToken, Date.now())
}

export type HomeworkObservation = {
  frameToken: number
  context: DocumentPaperContext
  current: () => boolean
}

type PreviewSample = {
  video: HTMLVideoElement
  features: DocumentFrameFeatures
  motion: number
  token: number
  generation: number
  leaseId: string
  cameraKey: string
  current: () => boolean
  available: boolean
  allowClear?: boolean
  recoverReading?: boolean
  allowRegions?: boolean
  pageChanged?: boolean
  onHomeworkObservation?: (sample: HomeworkObservation) => void
  inspection?: {
    turnId: string
    report: (result: Extract<DocumentInspectionOutput, { page_status: 'partial_local_preview' }>) => void
    unavailable: () => void
  }
}
type Warmth = 'clear' | 'warm' | 'high' | 'regional'
type PreviewAttempt = {
  scope: string
  actionId?: string
  generation?: number
  leaseId?: string
  phase?: DocumentOcrPreviewPhase
  pageToken?: string
  frameToken?: number
  inspectionTurnId?: string
  inspectionInvalidated?: boolean
  inspectionSettled?: boolean
  inspectionUnavailable?: () => void
  at: number
  frame: DocumentFrameFeatures
  state: 'pending' | 'saved' | 'interrupted' | 'unconfirmed'
}
function settleRecoveredInspection(attempt: PreviewAttempt): void {
  if (attempt.inspectionInvalidated) attempt.inspectionUnavailable?.()
}
type SampleWindow = {
  cameraKey: string
  inspectionTurnId?: string
  warmth: Warmth
  changedSinceAttempt: boolean
  reference: PreviewAttempt | null
  token: number
  firstAt: number
  lastAt: number
  count: number
  anchor: Uint8Array
}
type PendingPreview = {
  controller: AbortController
  startedAtMs: number
  cameraKey: string
  inspectionTurnId?: string
  warmth: Warmth
  frame: DocumentFrameFeatures
  attempt?: PreviewAttempt
  signature?: string
  receiptReadAt?: number
  receiptRead?: AbortController
}
function matchesLocalReceipt(item: DocumentOcrPreview, capture: PendingPreview): boolean {
  const attempt = capture.attempt
  return Boolean(attempt?.actionId && capture.signature && item.preview_id &&
    item.client_action_id === attempt.actionId && item.generation === attempt.generation &&
    item.phase === attempt.phase && item.frame_signature === capture.signature &&
    (!item.page_draft || item.page_draft.page_token === attempt.pageToken) && !item.inspection_turn_id)
}
type PreviewHistory = { scope: string | null; items: DocumentOcrPreview[]; loaded: boolean; unavailable: boolean }
const emptyHistory: PreviewHistory = { scope: null, items: [], loaded: false, unavailable: false }
type CaptureStatus = 'idle' | 'reading' | 'interrupted' | 'unconfirmed'

function previewWarmth(features: DocumentFrameFeatures, motion: number, allowClear = false): Warmth | null {
  if (features.paperRatio < .10 || features.brightness < 28
    || (features.contrast < 7 && !features.dimPaperWithInk) || motion > maximumMotion) return null
  if (features.skinRatio < .10) return allowClear ? 'clear' : null
  if (features.skinRatio < .22) return 'warm'
  // Color alone cannot tell a stationary hand from a warm backdrop. Require
  // a stronger paper/contrast signal and more settled frames for a partial read.
  const visibleInk = features.contrast >= 16 || features.dimPaperWithInk === true
  return features.skinRatio < .65 && features.paperRatio >= .20 && visibleInk ? 'high' : null
}

export function isWarmLocalPreviewCandidate(features: DocumentFrameFeatures, motion: number): boolean {
  return previewWarmth(features, motion) !== null
}

function coarseDistance(left: Uint8Array, right: Uint8Array): number {
  if (!left.length || left.length !== right.length) return Infinity
  return left.reduce((sum, value, index) => sum + Math.abs(value - right[index]), 0) / left.length
}

function previewContentChanged(previous: DocumentFrameFeatures, current: DocumentFrameFeatures): boolean {
  return coarseDistance(previous.fingerprint, current.fingerprint) > maximumMotion
    || contentChanged(previous.contentFingerprint, current.contentFingerprint, previewPixelChange)
}

type InkSample = { token: number; at: number; regions: DocumentInkRegions; fingerprint: Uint8Array }

function sameInk(a: Uint8Array, b?: Uint8Array): boolean {
  if (!b) return false
  let left = 0, right = 0, overlap = 0
  for (let i = 0; i < a.length; i++) {
    left += a[i]
    right += b[i]
    overlap += Math.min(a[i], b[i])
  }
  return overlap >= .75 * Math.max(left, right)
}

// Stability permits a little motion. Deduplication must be stricter: adding
// one stroke to a minus sign still leaves almost all the old ink in place.
type RegionalCapture = {
  stable: DocumentInkRegions
  changed: Set<number>
  prior?: DocumentFrameFeatures
  retryInBetterLight: boolean
  warmWindow?: readonly InkSample[]
}
function changedInk(capture: RegionalCapture, cell: number, bins: Uint8Array, light: number): boolean {
  const prior = capture.prior?.inkRegions?.get(cell)
  if (!prior || !sameInk(bins, prior)) return true
  if (capture.retryInBetterLight && capture.prior && light >= capture.prior.fingerprint[cell] + 10) return true
  let delta = 0
  for (let i = 0; i < bins.length; i++) delta += Math.abs(bins[i] - prior[i])
  return delta >= 5
}

// The whole sheet looked unchanged. A moving shadow can still change a
// different bin of the same text cell on each tick. Require new ink in the
// same bins throughout the window and on the exact frozen image sent to OCR.
function persistentInk(capture: RegionalCapture, cell: number, bins: Uint8Array): boolean {
  if (!capture.warmWindow) return true
  const prior = capture.prior?.inkRegions?.get(cell)
  let gain = 0
  for (let i = 0; i < bins.length; i++) {
    const before = prior?.[i] ?? 0
    if (bins[i] <= before) continue
    let minimum = bins[i]
    for (const sample of capture.warmWindow) minimum = Math.min(minimum, sample.regions.get(cell)?.[i] ?? 0)
    gain += Math.max(0, minimum - before)
    if (gain >= 5) return true
  }
  return false
}

// A moving hand can prevent global stability for an entire exercise. Keep
// only the ink that persisted at the same locations through fresh frames.
// Never stitch pixels here: page registration stays with the OCR service.
function settledInk(window: InkSample[], sample: InkSample): DocumentInkRegions | undefined {
  const previous = window.at(-1)
  if (previous && (sample.token <= previous.token || sample.at <= previous.at || sample.at - previous.at > maximumGap
      || broadSpatialChange(sample.fingerprint, previous.fingerprint)?.changed)) window.length = 0
  window.push(sample)
  while (window.length > 7 && sample.at - window[1].at >= 3_000) window.shift()
  if (window.length < 7 || sample.at - window[0].at < 3_000) return
  const regions = new Map<number, Uint8Array>()
  for (const [cell, bins] of sample.regions) {
    if (window.every(frame => sameInk(bins, frame.regions.get(cell)))) regions.set(cell, bins)
  }
  if (regions.size >= 3) return regions
}

async function frameSignature(image: string): Promise<string | undefined> {
  if (!crypto.subtle) return
  // Only exact encoded bytes can suppress a new read after restart. A coarse
  // layout hash can miss a new digit on a freshly reopened paper.
  try {
    const bytes = Uint8Array.from(atob(image), value => value.charCodeAt(0))
    const digest = await crypto.subtle.digest('SHA-256', bytes)
    return Array.from(new Uint8Array(digest), value => value.toString(16).padStart(2, '0')).join('')
  } catch {
    return undefined
  }
}

function frozenPreviewImage(video: HTMLVideoElement, observed: DocumentFrameFeatures, warmth: Warmth, regional?: RegionalCapture) {
  // Inspect the exact frozen frame sent to the local reader, not another live
  // preview sample. Keep full framing and bound the OCR pixel count.
  const snapshot = document.createElement('canvas')
  const scale = Math.min(1, Math.sqrt((4160 * 3120) / (video.videoWidth * video.videoHeight)))
  snapshot.width = Math.floor(video.videoWidth * scale)
  snapshot.height = Math.floor(video.videoHeight * scale)
  if (snapshot.width < 320 || snapshot.height < 1) return
  const context = snapshot.getContext('2d')
  if (!context) return
  context.drawImage(video, 0, 0, snapshot.width, snapshot.height)
  const sampled = document.createElement('canvas')
  sampled.width = 320
  sampled.height = Math.max(180, Math.round(video.videoHeight / video.videoWidth * sampled.width))
  const sampler = sampled.getContext('2d', { willReadFrequently: true })
  if (!sampler) return
  sampler.drawImage(snapshot, 0, 0, sampled.width, sampled.height)
  const features = extractDocumentFrameFeatures(sampler.getImageData(0, 0, sampled.width, sampled.height))
  if (warmth === 'regional') {
    if (!regional || !features.inkRegions || broadSpatialChange(features.fingerprint, observed.fingerprint)?.changed) return
    const visible = new Map<number, Uint8Array>()
    for (const [cell, bins] of features.inkRegions) {
      if (sameInk(bins, regional.stable.get(cell))) visible.set(cell, bins)
    }
    if (visible.size < 3 || ![...visible].some(([cell, bins]) => regional.changed.has(cell)
        && changedInk(regional, cell, bins, features.fingerprint[cell]) && persistentInk(regional, cell, bins))) return
    // A cell seen only during the shutter tick still needs a stable read.
    features.inkRegions = visible
  } else if (previewWarmth(features, coarseDistance(features.fingerprint, observed.fingerprint), warmth === 'clear') !== warmth) return
  const image = snapshot.toDataURL('image/jpeg', .82).split(',', 2)[1]
  return image ? { image, features } : undefined
}

export function useDocumentMonitorPreviews(sessionId: string, childId: string | undefined, phase: DocumentOcrPreviewPhase | undefined, enabled: boolean) {
  const scope = enabled && childId && phase ? JSON.stringify([sessionId, childId, phase]) : null
  const ownerRef = useRef<{ scope: string } | null>(null)
  const windowRef = useRef<SampleWindow | null>(null)
  const inkWindow = useRef<InkSample[]>([])
  const activeRead = useRef<AbortController | null>(null)
  const pending = useRef<PendingPreview | null>(null)
  const reviewing = useRef<{ capture: PendingPreview; previewId: string } | null>(null)
  const attempts = useRef<PreviewAttempt | null>(null)
  const unresolved = useRef<PreviewAttempt | null>(null)
  const resolution = useRef<{ attempt: PreviewAttempt; controller: AbortController } | null>(null)
  const resolutionRetryAt = useRef(0)
  const historyWriteVersion = useRef(0)
  const pageEpoch = useRef(new DocumentPreviewPageEpoch(undefined, previewBoundaryDiagnostic, previewSceneDiagnostic))
  const pageTokenRef = useRef<string | undefined>(undefined)
  const busyRetryAt = useRef(0)
  const retiredRetryAt = useRef(0)
  const [history, setHistory] = useState(emptyHistory)
  const [captureStatus, setCaptureStatus] = useState<CaptureStatus>('idle')

  const cancelFramePreview = useCallback(() => {
    windowRef.current = null
    inkWindow.current.length = 0
    const current = pending.current
    if (current && !current.controller.signal.aborted) {
      current.receiptRead?.abort()
      current.controller.abort()
      if (current.attempt?.inspectionTurnId) {
        current.attempt.inspectionInvalidated = true
        if (current.attempt.state === 'saved') settleRecoveredInspection(current.attempt)
      }
      if (current.attempt?.state === 'pending') {
        current.attempt.state = 'interrupted'
        unresolved.current = current.attempt
        previewDiagnostic('unconfirmed', current.attempt.at, undefined, new Error('DOCUMENT_PREVIEW_RESULT_UNCONFIRMED'))
        if (ownerRef.current) setCaptureStatus('interrupted')
      }
    }
  }, [])

  const invalidatePage = useCallback(() => {
    cancelFramePreview()
    reviewing.current?.capture.controller.abort()
    reviewing.current = null
    pageEpoch.current.reset()
    pageTokenRef.current = undefined
    attempts.current = null
    busyRetryAt.current = 0
    retiredRetryAt.current = 0
  }, [cancelFramePreview])

  const resolveAttempt = useCallback(() => {
    const owner = ownerRef.current, attempt = unresolved.current
    if (!owner || owner.scope !== scope || !attempt || attempt.scope !== owner.scope || !attempt.actionId
        || attempt.generation === undefined || !attempt.leaseId || !attempt.phase || !attempt.pageToken
        || resolution.current || Date.now() < resolutionRetryAt.current) return
    const controller = new AbortController()
    const active = { attempt, controller }
    const startedAt = Date.now()
    resolution.current = active
    void localApi.resolveDocumentMonitorPreview(sessionId, attempt.actionId, attempt.generation, attempt.leaseId,
      attempt.phase, attempt.pageToken, controller.signal, attempt.inspectionTurnId).then(result => {
      if (ownerRef.current !== owner || controller.signal.aborted || unresolved.current !== attempt) return
      if (result.client_action_id !== attempt.actionId || result.generation !== attempt.generation || result.phase !== attempt.phase
          || (result.status !== 'saved' && result.status !== 'retired')) throw new Error('DOCUMENT_PREVIEW_RESOLUTION_MISMATCH')
      if (result.status === 'saved') {
        const preview = result.preview
        if (!preview?.preview_id || preview.client_action_id !== attempt.actionId || preview.generation !== attempt.generation
            || preview.phase !== attempt.phase || preview.page_draft && preview.page_draft.page_token !== attempt.pageToken
            || attempt.inspectionTurnId && preview.inspection_turn_id !== undefined && preview.inspection_turn_id !== attempt.inspectionTurnId) {
          throw new Error('DOCUMENT_PREVIEW_RESOLUTION_MISMATCH')
        }
        settleRecoveredInspection(attempt)
        attempt.state = 'saved'
        acknowledgeRegisteredPreview(pageEpoch.current, attempt, preview)
        previewDiagnostic('resolve_saved', startedAt, preview.question_count)
        historyWriteVersion.current += 1
        setHistory(previous => previous.scope === owner.scope ? ({ ...previous,
          items: [preview, ...previous.items.filter(item => item.preview_id !== preview.preview_id)].slice(0, 10)
        }) : previous)
      } else {
        // Retirement is an atomic server receipt: even a late original POST
        // can no longer commit. An empty recent-history list cannot prove this.
        if (attempts.current === attempt) attempts.current = null
        retiredRetryAt.current = attempt.at + minimumAttemptInterval
        previewDiagnostic('resolve_retired', startedAt)
      }
      unresolved.current = null
      resolutionRetryAt.current = 0
      windowRef.current = null
      setCaptureStatus('idle')
    }).catch(error => {
      if (ownerRef.current !== owner || controller.signal.aborted || unresolved.current !== attempt) return
      attempt.state = 'unconfirmed'
      setCaptureStatus('unconfirmed')
      // A changed privacy/source scope needs a fresh owner; never silently
      // replay an image after the server rejects that captured scope.
      resolutionRetryAt.current = error instanceof ApiError && [401, 403, 409].includes(error.status ?? 0)
        ? Infinity : Date.now() + minimumAttemptInterval
      if (resolutionRetryAt.current === Infinity) previewDiagnostic('resolve_source_blocked', startedAt, undefined, error)
    }).finally(() => {
      if (resolution.current === active) resolution.current = null
    })
  }, [scope, sessionId])

  const refresh = useCallback(() => {
    const owner = ownerRef.current
    if (!owner || owner.scope !== scope) return
    activeRead.current?.abort()
    const controller = new AbortController()
    const readVersion = historyWriteVersion.current
    activeRead.current = controller
    setHistory(previous => ({ scope: owner.scope, items: previous.scope === scope ? previous.items : [], loaded: false, unavailable: false }))
    void localApi.documentMonitorPreviews(sessionId, controller.signal).then(result => {
      if (ownerRef.current === owner && !controller.signal.aborted) {
        setHistory(previous => ({ scope: owner.scope,
          items: readVersion === historyWriteVersion.current || previous.scope !== owner.scope ? result.items
            : [...previous.items, ...result.items.filter(item => !previous.items.some(saved => saved.preview_id === item.preview_id))].slice(0, 10),
          loaded: true, unavailable: false }))
        const last = unresolved.current ?? attempts.current
        const saved = last?.scope === owner.scope && last.actionId ? result.items.find(item => item.client_action_id === last.actionId
            && item.generation === last.generation && item.phase === last.phase
            && (!item.page_draft || item.page_draft.page_token === last.pageToken)
            && (!last.inspectionTurnId || item.inspection_turn_id === undefined || item.inspection_turn_id === last.inspectionTurnId)) : undefined
        if (last && saved) {
          settleRecoveredInspection(last)
          last.state = 'saved'
          acknowledgeRegisteredPreview(pageEpoch.current, last, saved)
          if (unresolved.current === last) unresolved.current = null
          setCaptureStatus(status => status === 'unconfirmed' || status === 'interrupted' ? 'idle' : status)
        }
      }
    }).catch(() => {
      if (ownerRef.current === owner && !controller.signal.aborted) {
        setHistory(previous => ({ ...previous, unavailable: true }))
      }
    })
    resolveAttempt()
  }, [resolveAttempt, scope, sessionId])

  useLayoutEffect(() => {
    if (!scope) {
      setHistory(emptyHistory)
      setCaptureStatus('idle')
      return
    }
    const owner = { scope }
    ownerRef.current = owner
    setCaptureStatus('idle')
    refresh()
    const discard = () => {
      if (ownerRef.current !== owner) return
      ownerRef.current = null
      pageEpoch.current.reset()
      pageTokenRef.current = undefined
      activeRead.current?.abort()
      cancelFramePreview()
      reviewing.current?.capture.controller.abort()
      reviewing.current = null
      attempts.current = null
      unresolved.current = null
      resolution.current?.controller.abort()
      resolution.current = null
      resolutionRetryAt.current = 0
    }
    const privacyPause = () => {
      discard()
      setHistory(emptyHistory)
      setCaptureStatus('idle')
    }
    window.addEventListener('hsc-privacy-pause', privacyPause)
    return () => {
      discard()
      window.removeEventListener('hsc-privacy-pause', privacyPause)
    }
  }, [cancelFramePreview, refresh, scope])

  const checkLocalReceipt = useCallback((capture: PendingPreview) => {
    const owner = ownerRef.current, attempt = capture.attempt, now = Date.now()
    if (!owner || !attempt || attempt.scope !== owner.scope || !capture.signature || capture.inspectionTurnId
        || reviewing.current || capture.receiptRead || capture.controller.signal.aborted
        || now - (capture.receiptReadAt ?? attempt.at) < receiptPollInterval) return
    const read = new AbortController()
    capture.receiptRead = read
    capture.receiptReadAt = now
    void localApi.documentMonitorPreviews(sessionId, read.signal).then(({items}) => {
      if (read.signal.aborted || ownerRef.current !== owner || pending.current !== capture || reviewing.current
          || capture.controller.signal.aborted || pageTokenRef.current !== attempt.pageToken) return
      const saved = items.find(item => matchesLocalReceipt(item, capture))
      if (!saved) return
      // Only a committed local row frees the camera. Keep one original POST
      // alive for its cloud reading, while a later page can be photographed.
      reviewing.current = { capture, previewId: saved.preview_id }
      pending.current = null
      attempt.state = 'saved'
      // A later cloud response augments this same row, it is not a second save.
      previewDiagnostic('saved', attempt.at, saved.question_count)
      acknowledgeRegisteredPreview(pageEpoch.current, attempt, saved)
      historyWriteVersion.current += 1
      setHistory(previous => previous.scope === owner.scope ? { ...previous,
        items: [saved, ...previous.items.filter(item => item.preview_id !== saved.preview_id)].slice(0, 10)
      } : previous)
      setCaptureStatus('idle')
    }).catch(() => { /* The original POST still owns recovery until its local receipt is found. */ })
    .finally(() => { if (capture.receiptRead === read) capture.receiptRead = undefined })
  }, [sessionId])

  const sample = useCallback(({ video, features, motion, token, generation, leaseId, cameraKey, current, available, inspection, allowClear, recoverReading, allowRegions, pageChanged, onHomeworkObservation }: PreviewSample) => {
    const owner = ownerRef.current
    if (!owner || owner.scope !== scope || !current()) {
      cancelFramePreview()
      return
    }
    const pageToken = pageEpoch.current.observe(cameraKey, token, Date.now(), features, pageChanged)
    if (pageTokenRef.current !== pageToken) {
      cancelFramePreview()
      attempts.current = null
      pageTokenRef.current = pageToken
    }
    // This observation is synchronous even when a separate preview is
    // unnecessary. A render-time token can belong to a previous camera.
    if (phase === 'homework_capture' && leaseId && Number.isSafeInteger(generation) && generation >= 0) {
      onHomeworkObservation?.({
        frameToken: token,
        context: { page_token: pageToken, expected_generation: generation, expected_lease_id: leaseId },
        current: () => ownerRef.current === owner && pageTokenRef.current === pageToken && current()
      })
    }
    const inspectionTurnId = inspection?.turnId
    const inProgress = pending.current
    if (inProgress?.attempt && !inProgress.controller.signal.aborted && !inProgress.inspectionTurnId && !inspectionTurnId
        && inProgress.cameraKey === cameraKey) {
      // Automatic history describes the frozen JPEG. Later writing or shadow
      // only resets sampling for the next image. Source and privacy boundaries
      // still invalidate the request, and a named inspection needs live pixels.
      windowRef.current = null
      inkWindow.current.length = 0
      checkLocalReceipt(inProgress)
      return
    }
    const now = Date.now()
    const regions = allowRegions && !inspection && !pageChanged ? features.inkRegions : undefined
    if (!regions) inkWindow.current.length = 0
    const stableRegions = regions ? settledInk(inkWindow.current, { token, at: now, regions, fingerprint: features.fingerprint }) : undefined
    const warmth = previewWarmth(features, motion, Boolean(inspection) || allowClear) ?? (regions ? 'regional' : null)
    if (!warmth) {
      cancelFramePreview()
      return
    }
    if (inProgress && (inProgress.cameraKey !== cameraKey || inProgress.inspectionTurnId !== inspectionTurnId
        || inProgress.warmth !== warmth || coarseDistance(features.fingerprint, inProgress.frame.fingerprint) > maximumMotion
        || (inspection && previewContentChanged(inProgress.frame, features)))) cancelFramePreview()
    if (unresolved.current) {
      resolveAttempt()
      return
    }
    if (now < busyRetryAt.current || !inspection && now < retiredRetryAt.current) return
    const last = attempts.current?.scope === scope ? attempts.current : null
    const refreshDue = last?.state === 'saved' && now - last.at >= (recoverReading ? minimumAttemptInterval : refreshAttemptInterval)
    const changedSinceAttempt = !!inspection || !last || refreshDue || previewContentChanged(last.frame, features)
    const previous = windowRef.current
    if (previous?.cameraKey === cameraKey && token === previous.token) return
    if (previous?.cameraKey === cameraKey && token < previous.token) cancelFramePreview()
    const canExtend = previous?.cameraKey === cameraKey && token > previous.token && now - previous.lastAt <= maximumGap
      && previous.warmth === warmth && previous.reference === last && previous.changedSinceAttempt === changedSinceAttempt
      && previous.inspectionTurnId === inspectionTurnId
      && coarseDistance(features.fingerprint, previous.anchor) <= maximumMotion
    const observed = { cameraKey, inspectionTurnId, warmth, changedSinceAttempt, reference: last, token,
      firstAt: canExtend ? previous.firstAt : now, lastAt: now,
      count: canExtend ? previous.count + 1 : 1, anchor: canExtend ? previous.anchor : features.fingerprint.slice() }
    windowRef.current = observed
    const highWarmth = warmth === 'high'
    const wholeReady = warmth !== 'regional' && observed.count >= (highWarmth ? 7 : sampleCount)
      && now - observed.firstAt >= (highWarmth ? 3_000 : minimumSpan)
    // A stationary hand can make the warm full-frame window ready before
    // seven regional samples settle. Faint new ink may be invisible to the
    // global comparison. Require the normal per-cell and frozen-frame checks.
    const captureMode = wholeReady && changedSinceAttempt ? warmth : 'regional'
    if (!available || pending.current || (captureMode === 'regional' && !stableRegions)
        || (inspection ? last?.inspectionTurnId === inspectionTurnId
          : !history.loaded || history.scope !== scope || !!(last && now - last.at < minimumAttemptInterval))) return
    let regional: RegionalCapture | undefined
    if (captureMode === 'regional' && stableRegions) {
      // Global exposure normalisation can hide a corrected symbol or a lamp
      // switched on over just one question. Compare the stable cells instead.
      const saved = last?.actionId && history.items.find(item => item.client_action_id === last.actionId)
      const capture: RegionalCapture = { stable: stableRegions, changed: new Set(),
        warmWindow: wholeReady ? inkWindow.current : undefined,
        prior: !refreshDue ? last?.frame : undefined, retryInBetterLight: !!saved && !saved.text.trim() }
      for (const [cell, stableBins] of stableRegions) {
        if (persistentInk(capture, cell, stableBins) && inkWindow.current.every(item => {
          const bins = item.regions.get(cell)
          return bins && changedInk(capture, cell, bins, item.fingerprint[cell])
        })) capture.changed.add(cell)
      }
      if (!capture.changed.size) return
      regional = capture
    }
    let frozen: ReturnType<typeof frozenPreviewImage>
    try { frozen = frozenPreviewImage(video, features, captureMode, regional) } catch { /* Camera frame is no longer usable. */ }
    if (!frozen || !current()) {
      cancelFramePreview()
      return
    }
    if (!inspection && !regional && last && !refreshDue && !previewContentChanged(last.frame, frozen.features)) return
    const controller = new AbortController()
    const capture: PendingPreview = { controller, startedAtMs: performance.now(), cameraKey, inspectionTurnId, warmth: captureMode, frame: frozen.features }
    const inScope = () => ownerRef.current === owner && pending.current === capture && pageTokenRef.current === pageToken && current()
    pending.current = capture
    void (async () => {
      try {
        const signature = await frameSignature(frozen.image)
        if (!inScope() || controller.signal.aborted) return
        if (!inspection && !last && signature && history.items.some(item => item.frame_signature === signature
            && (!item.page_draft || item.page_draft.page_token === pageToken))) {
          attempts.current = { scope: owner.scope, frame: frozen.features, at: now, state: 'saved' }
          return
        }
        const actionId = crypto.randomUUID()
        const attempt: PreviewAttempt = { scope: owner.scope, actionId, inspectionTurnId, generation, leaseId, phase, pageToken, frameToken: token,
          frame: frozen.features, at: now, state: 'pending',
          inspectionUnavailable: inspection ? () => {
            if (attempt.inspectionSettled || ownerRef.current !== owner || !current()) return
            attempt.inspectionSettled = true
            try { inspection.unavailable() } catch { /* The saved receipt remains a fact if its consumer throws. */ }
          } : undefined }
        capture.attempt = attempts.current = attempt
        capture.signature = signature
        setCaptureStatus('reading')
        if (refreshDue && !inspection) previewDiagnostic('refresh_due', now)
        if (captureMode === 'regional') previewDiagnostic('region_ready', now, stableRegions?.size)
        previewDiagnostic('started', now)
        const result = await localApi.createDocumentMonitorPreview(sessionId, frozen.image, generation, actionId, controller.signal, leaseId, signature, inspectionTurnId, phase, pageToken)
        if (reviewing.current?.capture === capture) {
          if (ownerRef.current === owner && !controller.signal.aborted && result.preview_id === reviewing.current.previewId
              && matchesLocalReceipt(result, capture) && result.cloud_vision_fallback) {
            historyWriteVersion.current += 1
            setHistory(previous => previous.scope === owner.scope ? { ...previous, items: previous.items.map(item =>
              item.preview_id === result.preview_id ? { ...item, cloud_vision_fallback: result.cloud_vision_fallback } : item) } : previous)
          }
          return
        }
        if (!inScope() || controller.signal.aborted) return
        if (result.page_draft && result.page_draft.page_token !== pageToken) throw new Error('DOCUMENT_PREVIEW_PAGE_RESPONSE_MISMATCH')
        const inspectionText = inspection && result.inspection_response_text?.trim()
        if (inspection && (result.inspection_turn_id !== inspectionTurnId || result.client_action_id !== actionId
            || result.generation !== generation || result.phase !== phase || !result.preview_id || !inspectionText)) {
          throw new Error('DOCUMENT_PREVIEW_INSPECTION_RESPONSE_MISMATCH')
        }
        attempt.state = 'saved'
        acknowledgeRegisteredPreview(pageEpoch.current, attempt, result)
        previewDiagnostic('saved', now, result.question_count)
        historyWriteVersion.current += 1
        setHistory(previous => previous.scope === owner.scope ? ({
          ...previous, items: [result, ...previous.items.filter(item => item.preview_id !== result.preview_id)].slice(0, 10)
        }) : previous)
        setCaptureStatus('idle')
        if (inspection && inspectionText) {
          attempt.inspectionSettled = true
          inspection.report({ preview_id: result.preview_id, page_status: 'partial_local_preview', response_text: inspectionText })
        }
      } catch (error) {
        if (capture.attempt && inScope() && !controller.signal.aborted) {
          if (error instanceof ApiError && error.status === 409
              && (error.code === 'DOCUMENT_OCR_BUSY' || error.message === 'DOCUMENT_OCR_BUSY')) {
            // This response confirms no preview was committed. Keep the named
            // inspection alive and retry from new pixels after the old OCR
            // releases its server lock; unknown outcomes must not use this path.
            attempts.current = null
            windowRef.current = null
            busyRetryAt.current = Date.now() + (inspection ? 5_000 : minimumAttemptInterval)
            setCaptureStatus(inspection ? 'reading' : 'idle')
            return
          }
          capture.attempt.state = 'unconfirmed'
          unresolved.current = capture.attempt
          previewDiagnostic('unconfirmed', capture.attempt.at, undefined, error)
          setCaptureStatus('unconfirmed')
          // The POST may have saved before the response was lost. Recover by
          // reading history instead of submitting another image.
          refresh()
          capture.attempt.inspectionUnavailable?.()
        }
      } finally {
        capture.receiptRead?.abort()
        if (reviewing.current?.capture === capture) reviewing.current = null
        if (pending.current === capture) {
          pending.current = null
          if (capture.attempt && controller.signal.aborted && ownerRef.current === owner) refresh()
        }
      }
    })()
  }, [cancelFramePreview, checkLocalReceipt, history, phase, refresh, resolveAttempt, scope, sessionId])

  const previewOwnsReader = useCallback(() => {
    const active = pending.current
    // The cloud review and lost-receipt recovery do not hold the OCR lock.
    return !!active && !active.controller.signal.aborted
      && performance.now() - active.startedAtMs < previewReaderWaitMs
  }, [])

  return {
    visible: scope !== null && history.scope === scope,
    pageToken: pageTokenRef.current,
    history: history.scope === scope ? history : emptyHistory,
    captureStatus,
    sample,
    previewOwnsReader,
    cancelFramePreview,
    invalidatePage,
    refresh
  }
}
