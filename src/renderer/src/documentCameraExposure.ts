import type { DocumentFrameFeatures } from './documentFrameMonitor'

type Axis = 'exposureCompensation' | 'brightness'
type Setting = { axis: Axis; original: number; current: number; requested?: number; increment: number; maximum: number; constraints: MediaTrackConstraints }
export type ExposureEvent = 'unsupported' | 'adjusted' | 'ignored' | 'failed' | 'restored' | 'restore_failed' | 'manual_override'

function controls(track: MediaStreamTrack): Setting | undefined {
  if (!track.applyConstraints || !track.getCapabilities || !track.getSettings || !track.getConstraints) return
  const capabilities = track.getCapabilities() as Record<string, { min?: number; max?: number; step?: number }>
  const settings = track.getSettings() as Record<string, unknown>
  if (settings.exposureMode === 'manual') return
  const constraints = track.getConstraints()
  for (const axis of ['exposureCompensation', 'brightness'] as const) {
    const { min, max, step } = capabilities[axis] ?? {}
    const original = settings[axis]
    if (typeof original !== 'number' || min === undefined || max === undefined || ![min, max, original].every(Number.isFinite)
        || original < min || original >= max || axis in constraints || constraints.advanced?.some(set => axis in set)) continue
    const unit = axis === 'exposureCompensation' ? 1 : (max - min) / 8
    const increment = step && step > 0 ? Math.max(1, Math.floor(unit / step)) * step : unit
    if (!(increment > 0 && increment <= unit * 2 && original + increment <= max)) continue
    return { axis, original, current: original, increment, maximum: max, constraints }
  }
}

/** Only attached to the verified, leased document camera. Changes stay on
 * its video track. Do not control a lamp, global webcam or OS preference. */
export class DocumentCameraExposure {
  private setting?: Setting
  private attempts = 0
  private dim = 0
  private bright = 0
  private lastFrame = -Infinity
  private nextAt = 0
  private pending?: Promise<void>
  private restoring?: Promise<void>
  private closed = false
  private expired = false

  constructor(private readonly track: MediaStreamTrack, private readonly report: (event: ExposureEvent) => void) {}

  observe(frame: DocumentFrameFeatures, motion: number, now: number): void {
    if (this.closed || this.pending || this.restoring || this.track.readyState !== 'live' || now < this.nextAt) return
    if (now <= this.lastFrame || now - this.lastFrame > 1250) this.dim = this.bright = 0
    this.lastFrame = now
    const steady = motion <= 4.5 && frame.skinRatio < .22
    // Require actual structure in the dark area. A covered lens, blank
    // desktop, moving hand or single dark frame must not drive the hardware.
    this.dim = steady && frame.brightness > 8 && frame.brightness < 45
      && frame.inkRegions && frame.inkRegions.size >= 3 ? this.dim + 1 : 0
    const bright = frame.brightness > 165 || frame.fingerprint.filter(value => value >= 245).length >= 6
    this.bright = steady && bright ? this.bright + 1 : 0
    if (this.setting && this.bright >= 4) {
      this.nextAt = now + 30_000
      void this.suspend()
      return
    }
    if (this.dim < 4 || this.attempts >= 2) return
    this.dim = 0
    this.nextAt = now + 3500
    this.attempts++
    this.pending = this.adjust().finally(() => { this.pending = undefined })
  }

  private read(axis: Axis) {
    return (this.track.getSettings() as Record<string, unknown>)[axis]
  }

  private apply(setting: Setting, value: number) {
    return this.track.applyConstraints({ ...setting.constraints, advanced: [
      ...(setting.constraints.advanced ?? []), { [setting.axis]: value }
    ] } as MediaTrackConstraints)
  }

  private async adjust(): Promise<void> {
    try {
      const setting = this.setting ?? controls(this.track)
      if (!setting || setting.current + setting.increment > setting.maximum) {
        if (!setting) this.report('unsupported')
        this.attempts = 2
        return
      }
      if (this.read(setting.axis) !== setting.current || (this.track.getSettings() as Record<string, unknown>).exposureMode === 'manual') {
        this.setting = undefined
        this.attempts = 2
        this.report('manual_override')
        return
      }
      this.setting = setting
      const previous = setting.current
      const requested = previous + setting.increment
      // Remember the requested value in case the device accepted it but
      // returned a transient settings error. Pause can still roll it back.
      setting.requested = requested
      await this.apply(setting, requested)
      if (this.expired) return
      // Advanced constraints can resolve successfully but be ignored.
      const actual = this.read(setting.axis)
      if (typeof actual !== 'number' || !Number.isFinite(actual)) throw new Error('missing_readback')
      setting.current = actual
      setting.requested = undefined
      if (actual <= previous) {
        this.attempts = 2
        this.report('ignored')
      } else this.report('adjusted')
    } catch {
      this.attempts = 2
      this.report('failed')
    }
  }

  /** Serialize restoration behind any in-flight adjustment. No frame is
   * consumed on suspension, even if the driver is still acknowledging it. */
  suspend(): Promise<void> | undefined {
    this.dim = this.bright = this.attempts = 0
    if (this.restoring) return this.restoring
    if (!this.setting && !this.pending) return
    this.restoring = this.restore().finally(() => { this.restoring = undefined })
    return this.restoring
  }

  private async restore(): Promise<void> {
    try {
      if (this.pending) await this.pending
      const setting = this.setting
      if (!setting || this.expired) return
      const current = this.read(setting.axis)
      if (typeof current !== 'number') throw new Error('restore_unverified')
      if (current !== setting.current && current !== setting.original && current !== setting.requested) {
        this.report('manual_override')
        this.setting = undefined
        return
      }
      if (current !== setting.original) await this.apply(setting, setting.original)
      if (this.expired) return
      // Remove our transient constraint as well as resetting its value. Some
      // drivers return to factory defaults instead of the initial value.
      await this.track.applyConstraints(setting.constraints)
      if (this.expired) return
      if (this.read(setting.axis) !== setting.original) await this.apply(setting, setting.original)
      if (this.expired) return
      if (this.read(setting.axis) !== setting.original) throw new Error('restore_unverified')
      this.setting = undefined
      this.report('restored')
    } catch {
      if (!this.expired) this.report('restore_failed')
    }
  }

  close(): Promise<void> | undefined {
    this.closed = true
    if (this.setting || this.pending || this.restoring) this.track.enabled = false
    const restoration = this.suspend()
    if (!restoration) return
    // A faulty camera must never prevent privacy pause or lease release.
    return new Promise(resolve => {
      const timer = window.setTimeout(() => { this.expired = true; this.report('restore_failed'); resolve() }, 900)
      void restoration.then(() => { window.clearTimeout(timer); resolve() })
    })
  }
}
