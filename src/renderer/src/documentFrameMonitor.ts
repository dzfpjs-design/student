import { measureDocumentPaper, type DocumentPaperMeter } from './documentPaperMeter'

export type { DocumentPaperMeter }

export type DocumentFrameState = 'no_page' | 'stabilizing' | 'scene_motion' | 'occluded' | 'page_changed' | 'stable'

export type DocumentContentFingerprint = { width: number; height: number; pixels: Uint8Array }
// Ink densities within each of the 8 × 6 camera cells. In-memory only.
export type DocumentInkRegions = ReadonlyMap<number, Uint8Array>

export type DocumentFrameFeatures = {
  brightness: number
  contrast: number
  paperRatio: number
  dimPaperWithInk?: boolean
  inkRegions?: DocumentInkRegions
  paperMeter?: DocumentPaperMeter
  skinRatio: number
  fingerprint: Uint8Array
  contentFingerprint?: DocumentContentFingerprint
}

export type DocumentFrameDecision = {
  state: DocumentFrameState
  confidence: number
  captureRecommended: boolean
  historyCaptureRecommended?: boolean
  historyOnly?: boolean
  changed: boolean
  motionScore: number
  contentMotion: 'changed' | 'unchanged' | 'unavailable'
}

export const PAGE_MOVEMENT_THRESHOLD = 11

type Options = {
  stableSamples: number
  stableMotionThreshold: number
  minimumCaptureIntervalMs: number
  refreshCaptureIntervalMs: number
}

const DEFAULT_OPTIONS: Options = {
  stableSamples: 4,
  // USB document cameras commonly fluctuate by 2-4 luminance points between
  // identical frames because of auto exposure and MJPEG compression.
  stableMotionThreshold: 4.5,
  minimumCaptureIntervalMs: 15_000,
  refreshCaptureIntervalMs: 5 * 60_000
}

// A short-lived two-phase reference, never a page identity. Both phases are
// kept fixed so a slow drift cannot be mistaken for returning to the start.
type FlickerRun = {
  phase: DocumentContentFingerprint
  opposite?: DocumentContentFingerprint
  since: number
  count: number
}

export class DocumentFrameMonitor {
  private readonly options: Options
  private previous: DocumentFrameFeatures | null = null
  private previousObservedAt: number | null = null
  private previousFrameToken: number | null = null
  private lastCapturedFingerprint: Uint8Array | null = null
  private lastCapturedContent: DocumentContentFingerprint | null = null
  private unconfirmedContent: DocumentContentFingerprint | undefined
  private lastCaptureAt: number | null = null
  private lastAttemptAt: number | null = null
  private lastEarlyRetryAt: number | null = null
  private earlyRetryNotBefore: number | null = null
  private stableCount = 0
  private state: DocumentFrameState = 'stabilizing'
  private flicker?: FlickerRun
  private historyOnly = false
  private savedFlicker?: DocumentContentFingerprint
  private lastFlickerAttempt?: number
  private edgeHistory?: DocumentContentFingerprint
  private quietSamples = 0

  constructor(options: Partial<Options> = {}) {
    this.options = { ...DEFAULT_OPTIONS, ...options }
  }

  /** A repeated decoded frame must not count as another stable observation. */
  observeFreshFrame(features: DocumentFrameFeatures, observedAt: number, frameToken: number | null,
    allowHomeworkHistory = false): DocumentFrameDecision | null {
    if (frameToken === null || !Number.isSafeInteger(frameToken) || frameToken < 0) return null
    if (frameToken === this.previousFrameToken) return null
    if (this.previousFrameToken !== null && frameToken < this.previousFrameToken) {
      // A reset counter is a new observation sequence, not evidence that the
      // previously sampled picture stayed stable.
      this.invalidateStability()
    }
    this.previousFrameToken = frameToken
    return this.sample(features, observedAt, allowHomeworkHistory)
  }

  observe(features: DocumentFrameFeatures, observedAt: number): DocumentFrameDecision {
    return this.sample(features, observedAt, false)
  }

  private sample(features: DocumentFrameFeatures, observedAt: number, allowHomeworkHistory: boolean): DocumentFrameDecision {
    const motionScore = this.previous ? fingerprintDistance(features.fingerprint, this.previous.fingerprint) : 0
    const capturedDifference = this.lastCapturedFingerprint
      ? fingerprintDistance(features.fingerprint, this.lastCapturedFingerprint)
      : Number.POSITIVE_INFINITY
    const contentComparable = Boolean(features.contentFingerprint && this.previous?.contentFingerprint)
    const contentMoving = contentChanged(features.contentFingerprint, this.previous?.contentFingerprint)
    let next: DocumentFrameState
    if (features.paperRatio < 0.1 || features.brightness < 28
      || !hasVisibleDocumentInkOrContrast(features)) {
      next = 'no_page'
      this.stableCount = 0
    } else if (features.skinRatio >= 0.22) {
      next = 'occluded'
      this.stableCount = 0
    } else if (motionScore >= 7 && features.skinRatio >= 0.025) {
      next = 'scene_motion'
      this.stableCount = 0
    } else if (motionScore >= PAGE_MOVEMENT_THRESHOLD) {
      next = this.lastCapturedFingerprint ? 'page_changed' : 'stabilizing'
      this.stableCount = 1
    } else if (contentMoving && !(motionScore < 2
      && onlyEdgeNoise(features.contentFingerprint, this.previous?.contentFingerprint))) {
      next = 'scene_motion'
      this.stableCount = 0
    } else if (motionScore <= this.options.stableMotionThreshold && features.skinRatio < 0.1) {
      this.stableCount += 1
      next = this.stableCount >= this.options.stableSamples ? 'stable' : 'stabilizing'
    } else {
      this.stableCount = 0
      next = 'stabilizing'
    }
    const content = copyContent(features.contentFingerprint)
    const gap = observedAt - (this.previousObservedAt ?? observedAt)
    this.flicker = allowHomeworkHistory && content && Number.isFinite(observedAt)
      && next !== 'no_page' && features.skinRatio < .1 && features.inkRegions && features.inkRegions.size >= 3
      ? advanceFlicker(content, observedAt, next === 'scene_motion' && motionScore < 2
          && gap > 0 && gap <= 1250 ? this.flicker : undefined)
      : undefined
    // Only an automatic homework snapshot may take this path. Do not give
    // it a single ordinary stable sample, live-page match or voice receipt.
    this.historyOnly = Boolean(this.flicker?.opposite && this.flicker.count >= Math.max(12, this.options.stableSamples)
      && observedAt - this.flicker.since >= 5000)
    if (this.edgeHistory) {
      this.quietSamples = this.stableCount > 0 && !contentMoving ? this.quietSamples + 1 : 0
      if (this.quietSamples >= this.options.stableSamples) this.edgeHistory = undefined
    }
    const changed = next !== this.state
    this.state = next
    this.previous = { ...features, fingerprint: new Uint8Array(features.fingerprint),
      contentFingerprint: content }
    this.previousObservedAt = observedAt
    const elapsed = this.lastCaptureAt === null ? Number.POSITIVE_INFINITY : observedAt - this.lastCaptureAt
    const newContent = (saved: DocumentContentFingerprint, motion = 0) => needsNewCapture(content, saved, motion)
      && (!this.historyOnly || needsNewCapture(this.flicker?.opposite, saved, motion))
    const captureDue = (next === 'stable' || this.historyOnly) && this.canCaptureAt(observedAt)
      && (!this.unconfirmedContent || newContent(this.unconfirmedContent))
      && (!this.edgeHistory || newContent(this.edgeHistory))
      && (this.lastCapturedFingerprint === null || elapsed >= this.options.refreshCaptureIntervalMs
        || (features.contentFingerprint && this.lastCapturedContent
          ? newContent(this.lastCapturedContent, capturedDifference)
          : capturedDifference >= 3.5))
    return {
      state: next,
      confidence: confidenceFor(next, features, motionScore),
      captureRecommended: next === 'stable' && captureDue,
      ...(this.historyOnly ? { historyOnly: true, historyCaptureRecommended: captureDue
        && (this.lastFlickerAttempt === undefined || observedAt - this.lastFlickerAttempt >= this.options.minimumCaptureIntervalMs)
        && (!this.savedFlicker || newContent(this.savedFlicker)) } : {}),
      changed,
      motionScore: Math.round(motionScore * 100) / 100,
      contentMotion: contentComparable ? (contentMoving ? 'changed' : 'unchanged') : 'unavailable'
    }
  }

  markCaptured(fingerprint: Uint8Array, capturedAt: number, contentFingerprint?: DocumentContentFingerprint): void {
    this.edgeHistory = undefined
    this.savedFlicker = undefined
    this.unconfirmedContent = undefined
    this.lastCapturedFingerprint = new Uint8Array(fingerprint)
    this.lastCapturedContent = copyContent(contentFingerprint) ?? null
    this.lastCaptureAt = capturedAt
    this.lastAttemptAt = capturedAt
  }

  /** Do not resubmit these pixels on a timed refresh. New writing can start a separate capture. */
  markUnconfirmedCapture(content: DocumentContentFingerprint): void {
    this.unconfirmedContent = copyContent(content)
  }

  markFlickerAttempt(at: number): void {
    this.lastFlickerAttempt = at
  }

  /** A saved, interrupted read is not a lost receipt. Retry even identical
   * pixels once consecutive clear observations no longer need edge tolerance. */
  markEdgeHistory(content: DocumentContentFingerprint): void {
    this.edgeHistory = copyContent(content)
    this.quietSamples = 0
  }

  /** Suppress only the proven oscillation. Never suppress a normal stable page. */
  markFlickerRead(content: DocumentContentFingerprint): void {
    this.savedFlicker = copyContent(content)
  }

  matchesCapturedPage(features: DocumentFrameFeatures): boolean {
    // Compare a fresh sample without consuming the next sampling event/change.
    if (this.state !== 'stable' || this.historyOnly || !this.lastCapturedFingerprint
      || features.paperRatio < .1 || features.brightness < 28 || features.skinRatio >= .1
      || !hasVisibleDocumentInkOrContrast(features)) return false
    if (Boolean(features.contentFingerprint) !== Boolean(this.lastCapturedContent)) return false
    return features.contentFingerprint && this.lastCapturedContent
      ? !contentChanged(features.contentFingerprint, this.lastCapturedContent)
      : fingerprintDistance(features.fingerprint, this.lastCapturedFingerprint) < 3.5
  }

  // Compare the exact frame about to be submitted with the latest stable
  // sampling frame, not the last OCR capture (which may predate the draft).
  matchesStableFrame(features: DocumentFrameFeatures, observedAt: number, frameToken: number | null,
    allowCurrentFrame: boolean | 'submission' = false): boolean {
    const previous = this.previous
    if ((this.state !== 'stable' && !(this.historyOnly && allowCurrentFrame === 'submission'))
      || !previous || this.previousObservedAt === null
      || !Number.isFinite(observedAt) || observedAt < this.previousObservedAt
      || observedAt - this.previousObservedAt > 1500
      || frameToken === null || !Number.isSafeInteger(frameToken)
      || this.previousFrameToken === null || frameToken < this.previousFrameToken
      || (!allowCurrentFrame && frameToken === this.previousFrameToken)
      || features.paperRatio < .1 || features.brightness < 28 || features.skinRatio >= .1
      || !hasVisibleDocumentInkOrContrast(features)
      || !features.contentFingerprint || !previous.contentFingerprint) return false
    const motion = fingerprintDistance(features.fingerprint, previous.fingerprint)
    if (this.historyOnly && !matchesPhase(features.contentFingerprint, previous.contentFingerprint)) return false
    // The renderer may resample the same camera frame through a second canvas
    // before OCR. Never grant this tolerance to a result or page identity check.
    return motion <= this.options.stableMotionThreshold
      && (!contentChanged(features.contentFingerprint, previous.contentFingerprint)
        || (allowCurrentFrame === 'submission' && motion < 2
          && onlyEdgeNoise(features.contentFingerprint, previous.contentFingerprint)))
  }

  /** Discard stability evidence after a pause or an extended loss of frames. */
  invalidateStability(): void {
    this.edgeHistory = undefined
    this.flicker = undefined
    this.savedFlicker = undefined
    this.historyOnly = false
    this.previous = null
    this.previousObservedAt = null
    this.previousFrameToken = null
    this.stableCount = 0
    this.state = 'stabilizing'
  }

  canCaptureAt(observedAt: number): boolean {
    if (this.lastAttemptAt === null || observedAt - this.lastAttemptAt >= this.options.minimumCaptureIntervalMs) return true
    return this.earlyRetryNotBefore !== null && observedAt >= this.earlyRetryNotBefore
      && (this.lastEarlyRetryAt === null || observedAt - this.lastEarlyRetryAt >= 60_000)
  }

  markCaptureAttempt(attemptedAt: number): void {
    if (this.lastAttemptAt !== null && attemptedAt - this.lastAttemptAt < this.options.minimumCaptureIntervalMs) {
      this.lastEarlyRetryAt = attemptedAt
    }
    this.lastAttemptAt = attemptedAt
    this.earlyRetryNotBefore = null
  }

  /** Allow a new stable frame after interrupted OCR; never accept the old result. */
  markStaleCaptureAttempt(observedAt: number): void {
    if (this.lastAttemptAt === null || !Number.isFinite(observedAt) || observedAt < this.lastAttemptAt
      || observedAt - this.lastAttemptAt >= this.options.minimumCaptureIntervalMs) return
    this.earlyRetryNotBefore = this.lastAttemptAt + Math.min(5_000, this.options.minimumCaptureIntervalMs)
  }

  reset(): void {
    this.invalidateStability()
    this.lastCapturedFingerprint = null
    this.lastCapturedContent = null
    this.unconfirmedContent = undefined
    this.lastCaptureAt = null
    // Preserve the last attempt across device resets within this component.
    this.earlyRetryNotBefore = null
  }
}

/** Coarse, closed diagnostics: never persist pixels, fingerprints or OCR text. */
export function documentFrameDiagnosticBands(decision: DocumentFrameDecision, features: DocumentFrameFeatures) {
  const motion = decision.motionScore
  const skin = features.skinRatio
  return {
    frame_motion_band: motion < 2 ? 'lt_2' : motion <= 4.5 ? '2_to_4_5' : motion < 7 ? '4_5_to_7' : motion < 11 ? '7_to_11' : 'ge_11',
    frame_skin_band: skin < .025 ? 'lt_025' : skin < .1 ? '025_to_10' : skin < .22 ? '10_to_22' : 'ge_22',
    frame_content_motion: decision.contentMotion,
    frame_paper_band: features.paperRatio < .1 ? 'lt_10' : 'ge_10',
    frame_light_band: features.dimPaperWithInk ? 'dim_with_ink' : features.brightness < 28 ? 'dark' : 'usable',
  }
}

export function extractDocumentFrameFeatures(image: Pick<ImageData, 'data' | 'width' | 'height'>): DocumentFrameFeatures {
  const rows = 6
  const columns = 8
  const fingerprint = new Uint8Array(rows * columns)
  const cellLuminance = new Float64Array(rows * columns)
  const cellSamples = new Uint32Array(rows * columns)
  const cellPaper = new Uint32Array(rows * columns)
  const contentPixels = new Uint8Array(image.width * image.height)
  let luminanceSum = 0
  let luminanceSquared = 0
  let paper = 0
  let dimNeutral = 0
  let skin = 0
  let samples = 0
  // Cell centers can all land between lines of handwriting. Measure each
  // cell's area so a visible page and small exposure changes remain stable.
  for (let y = 0; y < image.height; y += 1) for (let x = 0; x < image.width; x += 1) {
    const cell = Math.floor(y * rows / image.height) * columns + Math.floor(x * columns / image.width)
    const offset = (y * image.width + x) * 4
    const red = image.data[offset]
    const green = image.data[offset + 1]
    const blue = image.data[offset + 2]
    const luminance = red * 0.2126 + green * 0.7152 + blue * 0.0722
    cellLuminance[cell] += luminance
    cellSamples[cell] += 1
    contentPixels[y * image.width + x] = Math.round(luminance)
    luminanceSum += luminance
    luminanceSquared += luminance * luminance
    const colorSpread = Math.max(red, green, blue) - Math.min(red, green, blue)
    if (luminance >= 135 && colorSpread <= 70) {
      paper += 1
      cellPaper[cell] += 1
    } else if (luminance >= 12 && luminance < 135 && colorSpread <= Math.max(24, luminance * .38)) {
      // At low gain a small colour cast dominates the luminance. Only the
      // preview may use this wider band, never the whole-page paper gate.
      if (luminance >= 45 && colorSpread <= luminance * .38) dimNeutral += 1
      // At low gain only locally smooth background counts towards paper.
      // Otherwise fixed sensor noise can look like the same ink every tick.
      const pixel = y * image.width + x
      if (luminance >= 45 || (x > 0 && y > 0 && Math.abs(contentPixels[pixel - 1] - luminance) < 3
          && Math.abs(contentPixels[pixel - image.width] - luminance) < 3)) cellPaper[cell] += 1
    }
    if (red > 70 && green > 35 && blue > 20 && red > green * 1.08 && red > blue * 1.18 && Math.max(red, green, blue) - Math.min(red, green, blue) > 18) skin += 1
    samples += 1
  }
  for (let cell = 0; cell < fingerprint.length; cell += 1) {
    fingerprint[cell] = cellSamples[cell] ? Math.round(cellLuminance[cell] / cellSamples[cell]) : 0
  }
  const brightness = luminanceSum / samples
  // A grey sheet under a desk lamp may contain no bright white pixels. Only
  // count its neutral midtones if narrow, two-sided ink edges survive in
  // several regions. A single shadow edge or uniform dark background is
  // insufficient evidence to send a frame for recognition.
  const ink = documentInk(contentPixels, image.width, image.height, cellSamples, cellPaper)
  const paperMeter = measureDocumentPaper(contentPixels, image, ink.regions)
  const dimPaperWithInk = paper < .1 * samples && dimNeutral >= .2 * samples && brightness >= 28
    && ink.distributed
  // Keep pixel positions: a minus sign or a 2-to-5 correction can have the
  // same regional mean. This normalized map stays in RAM, never in events.
  for (let pixel = 0; pixel < contentPixels.length; pixel += 1) {
    contentPixels[pixel] = Math.min(255, Math.round(contentPixels[pixel] / Math.max(1, brightness) * 128))
  }
  // Suppress isolated sensor/compression pixels while retaining a 2x2 decimal
  // point. A small box filter also limits sensitivity to subpixel resampling.
  const smoothedContent = contentPixels.slice()
  for (let y = 1; y < image.height - 1; y += 1) for (let x = 1; x < image.width - 1; x += 1) {
    let total = 0
    for (let dy = -1; dy <= 1; dy += 1) for (let dx = -1; dx <= 1; dx += 1) {
      total += contentPixels[(y + dy) * image.width + x + dx]
    }
    smoothedContent[y * image.width + x] = Math.round(total / 9)
  }
  return {
    brightness: Math.round(brightness * 10) / 10,
    contrast: Math.round(Math.sqrt(Math.max(0, luminanceSquared / samples - brightness * brightness)) * 10) / 10,
    paperRatio: (paper + (dimPaperWithInk ? dimNeutral : 0)) / samples,
    dimPaperWithInk,
    inkRegions: ink.regions,
    paperMeter,
    skinRatio: skin / samples,
    fingerprint,
    contentFingerprint: { width: image.width, height: image.height, pixels: smoothedContent }
  }
}

function documentInk(pixels: Uint8Array, width: number, height: number, samples: Uint32Array, paper: Uint32Array) {
  const strokes = new Uint16Array(48)
  const regions = new Map<number, Uint8Array>()
  let supported = 0
  for (let y = 3; y < height - 3; y++) for (let x = 3; x < width - 3; x++) {
    const i = y * width + x
    const cell = Math.floor(y * 6 / height) * 8 + Math.floor(x * 8 / width)
    // Keep the original whole-frame test on the same lattice.
    if (x % 2 && y % 2 && x < width - 4 && y < height - 4
        && (darkStrokeAt(pixels, i, width, 3) || darkStrokeAt(pixels, i, 1, 3 * width))
        && ++strokes[cell] === 4) supported += 1
    // The full-frame mean can be near black while a few text lines remain
    // bright. Test the background and strokes in the same part of the paper.
    if (paper[cell] < .55 * samples[cell]
        || (!fineStrokeAt(pixels, i, width, 3) && !fineStrokeAt(pixels, i, 1, 3 * width))) continue
    let bins = regions.get(cell)
    if (!bins) {
      bins = new Uint8Array(64)
      regions.set(cell, bins)
    }
    const row = Math.floor(y * 48 / height) % 8
    const column = Math.floor(x * 64 / width) % 8
    bins[row * 8 + column] += 1
  }
  for (const [cell, bins] of regions) {
    // Reject single edges, ruled lines and isolated spots. Require ink in
    // two dimensions within a cell, with support across several cells.
    const rows = new Uint8Array(8), columns = new Uint8Array(8)
    let left = 8, right = -1, top = 8, bottom = -1, occupied = 0, clusters = 0
    for (let i = 0; i < bins.length; i++) if (bins[i]) {
      left = Math.min(left, i % 8)
      right = Math.max(right, i % 8)
      top = Math.min(top, Math.floor(i / 8))
      bottom = Math.max(bottom, Math.floor(i / 8))
      occupied++
      rows[Math.floor(i / 8)]++
      columns[i % 8]++
      if (bins[i] >= 3) clusters++
    }
    // Noise is usually scattered. A ruled page or tiled desktop may have
    // plenty of edges, but almost all of them span a full row or column.
    const offGrid = bins.some((count, i) => count >= 2 && rows[Math.floor(i / 8)] < 7 && columns[i % 8] < 7)
    if (!offGrid || clusters < 3 || occupied < 4 || right - left < 2 || bottom - top < 2) regions.delete(cell)
  }
  return { distributed: supported >= 3, regions: regions.size >= 3 ? regions : undefined }
}

// Printed strokes can be just one pixel wide in a 320px-wide video sample.
// Require connected ink and light on both sides, including under a shadow.
function fineStrokeAt(pixels: Uint8Array, i: number, along: number, across: number) {
  const side = Math.min(pixels[i - across], pixels[i + across])
  const j = i + along
  const contrast = Math.max(4, Math.min(10, side * .21))
  return side >= 11 && side - pixels[i] >= contrast && Math.min(pixels[j - across], pixels[j + across]) - pixels[j] >= contrast
}

function darkStrokeAt(pixels: Uint8Array, center: number, along: number, across: number): boolean {
  for (let position = -1; position <= 1; position++) {
    const i = center + position * along
    if (Math.min(pixels[i - across], pixels[i + across]) - pixels[i] < 15) return false
  }
  return true
}

export function fingerprintSignature(fingerprint: Uint8Array): string {
  return Array.from(fingerprint, (value) => value.toString(16).padStart(2, '0')).join('')
}

function fingerprintDistance(left: Uint8Array, right: Uint8Array): number {
  const length = Math.min(left.length, right.length)
  if (!length) return 0
  let total = 0
  for (let index = 0; index < length; index += 1) total += Math.abs(left[index] - right[index])
  return total / length
}

function copyContent(value?: DocumentContentFingerprint): DocumentContentFingerprint | undefined {
  return value ? { ...value, pixels: value.pixels.slice() } : undefined
}

function hasVisibleDocumentInkOrContrast(features: DocumentFrameFeatures): boolean {
  return features.contrast >= 7 || Boolean(features.dimPaperWithInk) || hasLocalInk(features.contentFingerprint)
}

function hasLocalInk(value?: DocumentContentFingerprint): boolean {
  if (!value) return false
  let ink = 0
  for (const pixel of value.pixels) if (pixel < 100 && ++ink >= 4) return true
  return false
}

function hasDistributedAlignmentAnchors(value: DocumentContentFingerprint): boolean {
  const { width, height, pixels } = value
  // A lone mark on an otherwise blank page cannot establish that the whole
  // page moved. Require visible edges in several separated regions before
  // accepting a translated frame as the same page.
  const regions = new Set<number>()
  for (let y = 2; y < height - 2; y += 2) for (let x = 2; x < width - 2; x += 2) {
    const pixel = pixels[y * width + x]
    if (Math.abs(pixel - pixels[y * width + x + 2]) >= 20 || Math.abs(pixel - pixels[(y + 2) * width + x]) >= 20) {
      regions.add(Math.floor(y * 6 / height) * 8 + Math.floor(x * 8 / width))
      if (regions.size >= 3) return true
    }
  }
  return false
}

// Only for an automatic, already submitted homework read. A moving hand,
// changed ink or a gap ends the proof permanently, even if the page returns.
// This never changes the live monitor's stability, visibility or voice gates.
export class PendingPaperMatch {
  private readonly reference: DocumentContentFingerprint
  private readonly fingerprint: Uint8Array
  private matches = 0
  private failed = false
  private token: number
  private at: number

  static start(frame: DocumentFrameFeatures, token: number | null, at: number) {
    const ref = frame.contentFingerprint
    if (!ref || token === null || ref.width < 320 || ref.height < 180 || ref.width * ref.height !== ref.pixels.length
      || frame.fingerprint.length !== 48 || !hasDistributedAlignmentAnchors(ref)) return
    return new PendingPaperMatch(ref, frame.fingerprint, frame.skinRatio, token, at)
  }

  private constructor(ref: DocumentContentFingerprint, fingerprint: Uint8Array, private skin: number, token: number, at: number) {
    this.reference = { ...ref, pixels: ref.pixels.slice() }
    this.fingerprint = fingerprint.slice()
    this.token = token
    this.at = at
  }

  get possible() { return !this.failed }
  get confirmed() { return !this.failed && this.matches >= 4 }

  private compare(frame: DocumentFrameFeatures): 'different' | 'speckles' | 'same' {
    const current = frame.contentFingerprint
    const { width, height, pixels } = this.reference
    if (!current || current.width !== width || current.height !== height || current.pixels.length !== pixels.length
      || frame.fingerprint.length !== this.fingerprint.length || frame.paperRatio < .1 || frame.brightness < 28
      || frame.skinRatio >= .1 || Math.abs(this.skin - frame.skinRatio) > .012
      || fingerprintDistance(this.fingerprint, frame.fingerprint) > .65) return 'different'
    // No image registration here. Account for every shutter pixel, including
    // border pixels, and reject clustered changes even below the noise budget.
    const other = current.pixels
    let changed = 0
    for (let i = 0; i < pixels.length; i++) {
      const delta = pixels[i] - other[i]
      if (Math.abs(delta) < 24) continue
      if (Math.abs(delta) >= 48 || ++changed > 32) return 'different'
      const x = i % width, y = Math.floor(i / width)
      let support = 0
      for (let row = Math.max(0, y - 1); row <= Math.min(height - 1, y + 1); row++) {
        for (let col = Math.max(0, x - 1); col <= Math.min(width - 1, x + 1); col++) {
          const n = row * width + col
          if (i !== n && Math.sign(delta) * (pixels[n] - other[n]) >= 12 && ++support >= 2) return 'different'
        }
      }
    }
    return changed ? 'speckles' : 'same'
  }

  observe(frame: DocumentFrameFeatures, decision: DocumentFrameDecision, token: number | null, at: number) {
    if (this.failed) return
    if (token === null || token <= this.token || at <= this.at || at - this.at > 1100
      || decision.historyOnly || !['stable', 'stabilizing', 'scene_motion'].includes(decision.state)) {
      this.failed = true
      return
    }
    this.token = token
    this.at = at
    const verdict = this.compare(frame)
    if (verdict === 'different') this.failed = true
    this.matches = verdict === 'same' && decision.state !== 'scene_motion' ? this.matches + 1 : 0
  }

  verifies(frame: DocumentFrameFeatures, token: number, now: number) {
    return this.confirmed && token >= this.token && now >= this.at && now - this.at < 750 && this.compare(frame) === 'same'
  }
}

function matchesPhase(a: DocumentContentFingerprint, b: DocumentContentFingerprint): boolean {
  return a.width === b.width && a.height === b.height && a.pixels.length === b.pixels.length
    && !a.pixels.some((pixel, index) => Math.abs(pixel - b.pixels[index]) > 8)
}

function advanceFlicker(current: DocumentContentFingerprint, at: number, run?: FlickerRun): FlickerRun {
  const start = { phase: current, since: at, count: 1 }
  const { width, height, pixels } = current
  if (!run || width < 320 || height < 180 || run.phase.width !== width || run.phase.height !== height
    || width * height !== pixels.length || run.phase.pixels.length !== pixels.length
    || !hasDistributedAlignmentAnchors(current)) return start
  if (run.opposite) {
    // A return must match its ORIGINAL phase everywhere, including the
    // flickering patch. Never mask that patch or align away a pen stroke.
    if (!matchesPhase(current, run.opposite)) return start
  } else {
    if (!hasDistributedAlignmentAnchors(run.phase)) return start
    let xMin = width, xMax = 0, yMin = height, yMax = 0, direction = 0, significant = 0
    for (let i = 0; i < pixels.length; i++) {
      const delta = pixels[i] - run.phase.pixels[i]
      if (Math.abs(delta) <= 8) continue
      const x = i % width, y = Math.floor(i / width)
      xMin = Math.min(xMin, x); xMax = Math.max(xMax, x)
      yMin = Math.min(yMin, y); yMax = Math.max(yMax, y)
      // One 3x3 sensor patch can span 5x5 pixels after the box filter.
      if (xMax - xMin >= 5 || yMax - yMin >= 5 || direction * delta < 0) return start
      direction = Math.sign(delta)
      if (Math.abs(delta) >= 24) significant++
    }
    if (significant < 4) return start
  }
  return { phase: run.opposite ?? current, opposite: run.phase, since: run.since, count: run.count + 1 }
}

function needsNewCapture(current: DocumentContentFingerprint | undefined, saved: DocumentContentFingerprint, motion = 0): boolean {
  return contentChanged(current, saved) && !(motion < 2 && onlyEdgeNoise(current, saved))
}

// Only the outer ring is unfiltered by the 3x3 camera sampler. Scattered
// speckles there can reset every observation on a motionless sheet. Preserve
// every interior change, strong outlier and coherent stroke at the edge.
function onlyEdgeNoise(a?: DocumentContentFingerprint, b?: DocumentContentFingerprint): boolean {
  if (!a || !b || a.width !== b.width || a.height !== b.height) return false
  const { width, height } = a
  const limit = Math.floor((width + height - 2) / 10) // 5% of perimeter
  if (limit < 4 || a.pixels.length !== width * height || b.pixels.length !== a.pixels.length) return false
  let count = 0
  for (let i = 0; i < a.pixels.length; i++) {
    const delta = a.pixels[i] - b.pixels[i]
    if (Math.abs(delta) < 24) continue
    if (Math.abs(delta) >= 48 || ++count > limit) return false
    const x = i % width, y = Math.floor(i / width)
    if (x > 0 && y > 0 && x < width - 1 && y < height - 1) return false
    // A short line or dot has at least two same-direction neighbours,
    // even if the box-filtered pixels just inside the border are fainter.
    let support = 0
    for (let row = Math.max(0, y - 1); row <= Math.min(height - 1, y + 1); row++) {
      for (let col = Math.max(0, x - 1); col <= Math.min(width - 1, x + 1); col++) {
        const n = row * width + col
        if (n !== i && Math.sign(delta) * (a.pixels[n] - b.pixels[n]) >= 12 && ++support >= 2) return false
      }
    }
  }
  return count >= 4 && hasDistributedAlignmentAnchors(a) && hasDistributedAlignmentAnchors(b)
}

export function contentChanged(left?: DocumentContentFingerprint | null, right?: DocumentContentFingerprint | null, minimumChangedPixels = 4): boolean {
  if (!left || !right) return false
  if (left.width !== right.width || left.height !== right.height) return true
  const { width, height } = left
  // Focus and video scaling can move a stationary page by two sample pixels.
  // Align the entire page before attributing a local difference to new ink;
  // this does not merge frames or hide actual, non-translational edits.
  const shifts = width > 4 && height > 4
    ? [[0, 0], [-1, 0], [1, 0], [0, -1], [0, 1], [-1, -1], [1, 1], [-1, 1], [1, -1],
      [-2, 0], [2, 0], [0, -2], [0, 2], [-2, -1], [-2, 1], [2, -1], [2, 1],
      [-1, -2], [1, -2], [-1, 2], [1, 2], [-2, -2], [-2, 2], [2, -2], [2, 2]] : [[0, 0]]
  let alignmentAnchored: boolean | undefined
  for (const [dx, dy] of shifts) {
    if (dx !== 0 || dy !== 0) {
      if (alignmentAnchored === undefined) alignmentAnchored = hasDistributedAlignmentAnchors(left)
      if (!alignmentAnchored) return true
    }
    let changedPixels = 0
    // Compare every pixel with a corresponding pixel in the translated image.
    // Only the strip exposed by a nonzero translation lacks a counterpart;
    // discarding a fixed border would also hide real ink there at zero shift.
    const xStart = Math.max(0, -dx), xEnd = Math.min(width, width - dx)
    const yStart = Math.max(0, -dy), yEnd = Math.min(height, height - dy)
    for (let y = yStart; y < yEnd && changedPixels < minimumChangedPixels; y += 1) {
      for (let x = xStart; x < xEnd; x += 1) {
        if (Math.abs(left.pixels[y * width + x] - right.pixels[(y + dy) * width + x + dx]) >= 24
          && ++changedPixels >= minimumChangedPixels) break
      }
    }
    if (changedPixels < minimumChangedPixels) return false
  }
  return true
}

function confidenceFor(state: DocumentFrameState, features: DocumentFrameFeatures, motion: number): number {
  if (state === 'stable') return Math.min(0.98, 0.72 + features.paperRatio * 0.22)
  if (state === 'scene_motion') return Math.min(0.95, 0.55 + features.skinRatio + motion / 100)
  if (state === 'occluded') return Math.min(0.98, 0.65 + features.skinRatio)
  if (state === 'no_page') return Math.max(0, Math.min(0.96, 0.65 + (0.1 - features.paperRatio) * 2))
  if (state === 'page_changed') return Math.min(0.94, 0.62 + motion / 80)
  return 0.55
}
