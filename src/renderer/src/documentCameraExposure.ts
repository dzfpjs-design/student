import type { DocumentFrameFeatures, DocumentPaperMeter } from './documentFrameMonitor'

type Axis = 'exposureCompensation' | 'brightness'
type Setting = {
  axis: Axis; original: number; current: number; requested?: number; increment: number
  minimum: number; maximum: number; constraints: MediaTrackConstraints
}
export type ExposureEvent = 'unsupported' | 'adjusted' | 'ignored' | 'failed' | 'restored' | 'restore_failed' | 'manual_override' | 'metered'
export type PaperLight = 'dim' | 'balanced' | 'clipped' | 'uneven'
export type PaperReading = {
  paper_light: PaperLight; paper_luma: number; paper_low: number; paper_high: number; paper_clipping: number; paper_sharpness: number
}
type Details = Partial<PaperReading> & { exposure_axis?: Axis; exposure_reason?: 'timeout' | 'apply' | 'readback' | 'softened' | 'overshoot' }

function controls(track: MediaStreamTrack, direction: number, fine: boolean): Setting | undefined {
  if (!track.applyConstraints || !track.getCapabilities || !track.getSettings || !track.getConstraints) return
  const capabilities = track.getCapabilities() as Record<string, { min?: number; max?: number; step?: number }>
  const settings = track.getSettings() as Record<string, unknown>
  if (settings.exposureMode === 'manual') return
  const constraints = track.getConstraints()
  for (const axis of ['exposureCompensation', 'brightness'] as const) {
    const { min, max, step } = capabilities[axis] ?? {}
    const original = settings[axis]
    if (typeof original !== 'number' || min === undefined || max === undefined || ![min, max, original].every(Number.isFinite)
        || original < min || original > max || max <= min || axis in constraints || constraints.advanced?.some(set => axis in set)) continue
    const unit = (axis === 'exposureCompensation' ? 1 : (max - min) / 8) * (fine ? .5 : 1)
    const increment = step && step > 0 ? Math.max(1, Math.floor(unit / step)) * step : unit
    if (!(increment > 0 && increment <= unit * (fine ? 1.25 : 2) && original + direction * increment <= max && original + direction * increment >= min)) continue
    return { axis, original, current: original, increment, minimum: min, maximum: max, constraints }
  }
}

function reading(meter: DocumentPaperMeter, scene: number): PaperReading {
  const { paperLuma, clipping, sharpness } = meter
  // A dark strip of print in an otherwise very bright field may be a cast
  // shadow. Raising global gain there would wash out the rest of the sheet.
  const low = meter.lowLuma ?? paperLuma, high = meter.highLuma ?? paperLuma
  // Clipping is a local highlight measurement. Only lower the camera if
  // the darker part of the printed area can afford to lose some light.
  let light: PaperLight = 'balanced'
  if (paperLuma >= 195 && low >= 155 && (clipping >= .20 || paperLuma >= 235 && clipping >= .15)) light = 'clipped'
  else if (clipping >= .15 || low < 155 && high > 190 && high - low >= 56) light = 'uneven'
  else if (paperLuma < 150) light = scene > 175 || clipping >= .08 || high >= 195 ? 'uneven' : 'dim'
  return { paper_light: light, paper_luma: Math.round(paperLuma), paper_low: Math.round(low), paper_high: Math.round(high),
    paper_clipping: Math.round(clipping * 100), paper_sharpness: Math.round(sharpness * 100) }
}

// Bright paper in one part of the frame must not turn off display correction
// for the dimmer printed area. Keep the correction steady across small swings
// in the fraction of clipped pixels. No change to the physical camera here.
export function paperShadowLift(value?: PaperReading): number {
  if (!value || value.paper_light !== 'uneven' || value.paper_low >= 155) return 0
  return Math.min(1, Math.max(.72, (170 - value.paper_low) / 40))
}

export function paperExposureHint(value: PaperReading): string {
  const light = { dim: '纸面偏暗，已自动提亮预览', clipped: '部分纸面偏亮，请避免灯光直射',
    uneven: paperShadowLift(value) ? '纸面明暗不均，已提亮预览暗部' : '部分纸面偏亮，请避免灯光直射', balanced: '纸面亮度合适' }[value.paper_light]
  return value.paper_sharpness < 40 ? light + '，笔画可能模糊，请检查镜头和纸面距离' : light
}

/** Display only. Never feed display gain back to metering, page matching or evidence. */
export function paperPreviewFilter(value?: PaperReading, shadowFilterId?: string): string | undefined {
  if (shadowFilterId && paperShadowLift(value)) return 'url(#' + shadowFilterId + ')'
  if (value?.paper_light !== 'dim') return
  return 'brightness(' + Math.min(1.65, 175 / Math.max(1, value.paper_luma)).toFixed(2) + ')'
}

/** A fresh instance per leased camera. Measure again on reconnect, never reuse
 * a previous device's setting. No changes to the lamp, OS, fps or shutter. */
export class DocumentCameraExposure {
  private setting?: Setting
  private attempts = 0
  private direction = 0
  private samples = 0
  private previous?: PaperReading
  private baseline?: PaperReading
  private lastReport = -Infinity
  private lastReading?: PaperReading
  private missing = 0
  private lastFrame = -Infinity
  private nextAt = 0
  private pending?: Promise<void>
  private restoring?: Promise<void>
  private closed = false
  private expired = false
  private disabled = false
  private blockedDirection = 0
  private adjustmentStarted = -Infinity

  constructor(private readonly track: MediaStreamTrack,
    private readonly report: (event: ExposureEvent, details: Details) => void,
    private readonly onReading?: (value?: PaperReading) => void) {}

  /** The fourth steady sample can also be the one that changes the sensor.
   * Never submit those old pixels. A stuck camera control cannot hold OCR. */
  settling(now: number): boolean {
    const elapsed = now - this.adjustmentStarted
    return elapsed >= 0 && elapsed < (this.pending ? 1500 : 650)
  }

  observe(frame: DocumentFrameFeatures, motion: number, now: number): void {
    if (this.closed || this.restoring || this.track.readyState !== 'live' || now < this.nextAt) return
    const meter = frame.paperMeter
    const current = meter && reading(meter, frame.brightness)
    if (current) this.missing = 0
    else if (++this.missing === 6 && this.lastReading) {
      this.lastReading = undefined
      this.onReading?.()
    }
    const steady = motion <= 4.5 && frame.skinRatio < .18 && frame.brightness > 8
    // Only retain the old very-dark structured-page rescue when the meter
    // cannot find enough stroke backgrounds. Never infer a bright page from
    // the desk or a lamp in the border.
    const fallback = !meter && frame.brightness < 45 && (frame.inkRegions?.size ?? 0) >= 3
    const direction = current?.paper_light === 'dim' || fallback ? 1 : current?.paper_light === 'clipped' ? -1 : 0
    if (!steady || (!current && !fallback) || now <= this.lastFrame || now - this.lastFrame > 1250 ||
        direction !== this.direction || current?.paper_light !== this.previous?.paper_light ||
        (current && this.previous && Math.abs(current.paper_luma - this.previous.paper_luma) > 16)) this.samples = 0
    this.previous = current
    this.lastFrame = now
    this.direction = direction
    if (!steady || (!current && !fallback) || ++this.samples < 4) return

    if (current && (this.samples % 4 === 0 || now - this.lastReport >= 60_000)) {
      const changed = !this.lastReading || current.paper_light !== this.lastReading.paper_light
        || (current.paper_sharpness < 40) !== (this.lastReading.paper_sharpness < 40)
        || Math.abs(current.paper_luma - this.lastReading.paper_luma) >= 12
        || Math.abs(current.paper_low - this.lastReading.paper_low) >= 15
        || Math.abs(current.paper_clipping - this.lastReading.paper_clipping) >= 10
      if (changed || now - this.lastReport >= 60_000) {
        this.lastReading = current
        this.onReading?.(current)
      }
      if (now - this.lastReport >= 60_000 || this.samples === 4 && (changed || this.attempts)
          || changed && now - this.lastReport >= 10_000) {
        this.lastReport = now
        this.report('metered', current)
      }
    }
    if (this.pending || this.disabled) return
    const setting = this.setting
    if (setting) {
      const softened = current && this.baseline && this.baseline.paper_sharpness >= 50
        && current.paper_sharpness < 40 && this.baseline.paper_sharpness - current.paper_sharpness >= 18
      const tooDark = setting.current < setting.original && current && current.paper_low < 115
      const tooBright = setting.current > setting.original && current && current.paper_clipping >= 20
      if (softened || tooDark || tooBright || direction * (setting.current - setting.original) < 0) {
        this.blockedDirection = Math.sign(setting.current - setting.original)
        this.nextAt = now + 30_000
        this.startRestore(softened ? 'softened' : 'overshoot')
        return
      }
    }
    if (!direction) {
      if (current?.paper_light === 'balanced' && this.samples >= 12) this.blockedDirection = 0
      return
    }
    if (this.blockedDirection === direction || this.attempts >= 2) return
    // A modest highlight correction is a single half-step. Avoid chasing
    // reflected light in adjacent cells as the writer moves a hand.
    if (direction < 0 && current && current.paper_luma < 235 && this.attempts > 0) return
    this.samples = 0
    this.nextAt = now + 3500
    this.attempts++
    this.baseline = current
    this.pending = this.adjust(direction).finally(() => {
      this.pending = undefined
      // A driver can change the sensor and still reject applyConstraints.
      // Reconcile that write now, even if the stream stays open all evening.
      if (this.disabled && !this.expired && this.setting?.requested !== undefined) void this.startRestore()
    })
  }

  private read(axis: Axis): number {
    const actual = (this.track.getSettings() as Record<string, unknown>)[axis]
    if (typeof actual !== 'number' || !Number.isFinite(actual)) throw new Error('missing_readback')
    return actual
  }

  private apply(setting: Setting, value: number) {
    return this.track.applyConstraints({ ...setting.constraints, advanced: [
      ...(setting.constraints.advanced ?? []), { [setting.axis]: value }
    ] } as MediaTrackConstraints)
  }

  private same(left: number, right: number) {
    return Math.abs(left - right) <= 1e-6 * Math.max(1, Math.abs(right))
  }

  private manual() {
    this.disabled = true
    this.setting = undefined
    this.report('manual_override', {})
  }

  private async adjust(direction: number): Promise<void> {
    try {
      const setting = this.setting ?? controls(this.track, direction, direction < 0 && (this.baseline?.paper_luma ?? 255) < 235)
      if (!setting) {
        this.report('unsupported', {})
        this.disabled = true
        return
      }
      const previous = setting.current
      const requested = previous + setting.increment * direction
      if (requested > setting.maximum || requested < setting.minimum) { this.attempts = 2; return }
      if (!this.same(this.read(setting.axis), previous) || (this.track.getSettings() as Record<string, unknown>).exposureMode === 'manual') {
        this.manual()
        return
      }
      this.setting = setting
      setting.requested = requested
      this.adjustmentStarted = this.lastFrame
      await this.apply(setting, requested)
      if (this.expired) return
      const actual = this.read(setting.axis)
      setting.requested = undefined
      if (this.same(actual, previous)) {
        this.disabled = true
        this.report('ignored', { exposure_axis: setting.axis })
      } else if (!this.same(actual, requested)) this.manual()
      else {
        setting.current = actual
        this.report('adjusted', { exposure_axis: setting.axis })
      }
    } catch {
      this.disabled = true
      if (!this.expired) this.report('failed', { exposure_axis: this.setting?.axis })
    }
  }

  suspend(): Promise<void> | undefined {
    this.adjustmentStarted = -Infinity
    this.nextAt = 0
    this.blockedDirection = 0
    this.lastFrame = -Infinity
    this.previous = undefined
    this.lastReading = undefined
    this.missing = 0
    this.onReading?.()
    return this.startRestore()
  }

  private startRestore(reason?: 'overshoot' | 'softened'): Promise<void> | undefined {
    this.samples = this.attempts = 0
    this.baseline = undefined
    if (this.restoring) return this.restoring
    if (!this.setting && !this.pending) return
    this.restoring = this.restore(reason).finally(() => { this.restoring = undefined })
    return this.restoring
  }

  private async restore(reason?: 'overshoot' | 'softened'): Promise<void> {
    let stage: Details['exposure_reason'] = 'readback'
    try {
      if (this.pending) await this.pending
      const setting = this.setting
      if (!setting || this.expired) return
      for (let attempt = 0; attempt < 2; attempt++) {
        if (this.expired || this.track.readyState !== 'live') return
        stage = 'readback'
        const current = this.read(setting.axis)
        if ((this.track.getSettings() as Record<string, unknown>).exposureMode === 'manual' ||
            ![setting.current, setting.original, setting.requested].some(v => v !== undefined && this.same(current, v))) {
          this.manual()
          return
        }
        if (this.same(current, setting.original)) {
          if (attempt === 0 && setting.requested !== undefined && setting.current === setting.original) {
            // The first adjustment was rejected without changing the sensor.
            // Leave the original constraints alone on this driver.
            this.setting = undefined
            return
          }
          break
        }
        stage = 'apply'
        try {
          await this.apply(setting, setting.original)
          break
        } catch (error) {
          if (attempt || this.expired) throw error
          // Re-check ownership on the next turn before trying again. A
          // rejected command may already have changed the physical value.
          await new Promise<void>(resolve => window.setTimeout(resolve, 60))
        }
      }
      if (this.expired) return
      // Clearing an ImageCapture constraint can itself reset the camera.
      // Some drivers refuse to clear it. Verify the physical value either way.
      try { await this.track.applyConstraints(setting.constraints) } catch { /* check actual value below */ }
      if (this.expired) return
      stage = 'readback'
      if (!this.same(this.read(setting.axis), setting.original)) {
        if ((this.track.getSettings() as Record<string, unknown>).exposureMode === 'manual') {
          this.manual()
          return
        }
        stage = 'apply'
        await this.apply(setting, setting.original)
        stage = 'readback'
      }
      if (this.expired) return
      if (!this.same(this.read(setting.axis), setting.original)) throw new Error('restore_unverified')
      this.setting = undefined
      this.report('restored', { exposure_axis: setting.axis, exposure_reason: reason })
    } catch {
      this.disabled = true
      if (!this.expired) this.report('restore_failed', { exposure_reason: stage, exposure_axis: this.setting?.axis })
    }
  }

  close(): Promise<void> | undefined {
    this.closed = true
    if (this.setting || this.pending || this.restoring) this.track.enabled = false
    const restoration = this.suspend()
    if (!restoration) return
    return new Promise(resolve => {
      const timer = window.setTimeout(() => {
        this.expired = true
        this.report('restore_failed', { exposure_reason: 'timeout', exposure_axis: this.setting?.axis })
        resolve()
      }, 900)
      void restoration.then(() => { window.clearTimeout(timer); resolve() })
    })
  }
}
