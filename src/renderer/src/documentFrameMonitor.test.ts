import { describe, expect, it } from 'vitest'
import { DocumentFrameMonitor, documentFrameDiagnosticBands, extractDocumentFrameFeatures, type DocumentFrameFeatures } from './documentFrameMonitor'

it.each(['print', 'blank', 'shadow-edge', 'black', 'noisy'] as const)('handles a dim %s frame before scheduling OCR', kind => {
  const width = 320, height = 240, data = new Uint8ClampedArray(width * height * 4)
  let noise = 1
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const shade = kind === 'black' ? 4 : kind === 'shadow-edge' || kind === 'print' ? (x < 155 ? 52 : 101) : 72
    const ink = kind === 'print' && x % 13 < 3 && y % 34 < 9 && x > 20 && x < 300
    const index = 4 * (y * width + x)
    noise = (Math.imul(noise, 1664525) + 1013904223) >>> 0
    const level = ink ? 17 : shade + (kind === 'noisy' ? (noise >>> 16) % 25 - 12 : 0)
    data[index] = data[index + 1] = data[index + 2] = level
    data[index + 3] = 255
  }
  const monitor = new DocumentFrameMonitor({ stableSamples: 2 })
  const page = extractDocumentFrameFeatures({ width, height, data })
  monitor.observeFreshFrame(page, 0, 8)
  const result = monitor.observeFreshFrame(page, 500, 9)
  expect(page.dimPaperWithInk).toBe(kind === 'print')
  expect(Boolean(page.inkRegions)).toBe(kind === 'print')
  expect(result?.captureRecommended).toBe(kind === 'print')
  expect(result?.state).toBe(kind === 'print' ? 'stable' : 'no_page')
})

it.each(['ruled', 'grid', 'fixed noise'])('does not mistake a dim %s desktop for new local writing', kind => {
  const width = 320, height = 240, data = new Uint8ClampedArray(width * height * 4)
  let noise = 1
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    noise = (Math.imul(noise, 1664525) + 1013904223) >>> 0
    const level = kind === 'fixed noise' ? 10 + (noise >>> 16) % 21 : y % 13 === 3 || (kind === 'grid' && x % 13 === 3) ? 10 : 38
    data.set([level, level, level, 255], 4 * (y * width + x))
  }
  expect(extractDocumentFrameFeatures({ width, height, data }).inkRegions).toBeUndefined()
})

function frame(overrides: Partial<DocumentFrameFeatures> = {}): DocumentFrameFeatures {
  return {
    brightness: 180,
    contrast: 42,
    paperRatio: 0.72,
    skinRatio: 0.01,
    fingerprint: new Uint8Array(48).fill(140),
    ...overrides
  }
}

function syntheticPage(shift: number, phase: number, extraInk = false, edgeInk?: 'left' | 'right' | 'top' | 'bottom') {
  const width = 320, height = 240, data = new Uint8ClampedArray(width * height * 4)
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const pageX = x - shift
    const printed = pageX >= 32 && pageX < 288 && y >= 24 && y < 200 && y % 20 < 2 && Math.floor(pageX / 6) % 3 !== 0
    const correction = extraInk && pageX >= 90 && pageX < 100 && y >= 210 && y < 214
    const edgeCorrection = (edgeInk === 'left' && x === 0 && y >= 80 && y < 120)
      || (edgeInk === 'right' && x === width - 1 && y >= 80 && y < 120)
      || (edgeInk === 'top' && y === 0 && x >= 80 && x < 120)
      || (edgeInk === 'bottom' && y === height - 1 && x >= 80 && x < 120)
    const noise = (((x * 19 + y * 31 + phase * 13) % 31) - 15) * .45
    const value = Math.max(0, Math.min(255, (printed || correction || edgeCorrection ? 45 : 190) + noise))
    const offset = (y * width + x) * 4
    data[offset] = data[offset + 1] = data[offset + 2] = value
    data[offset + 3] = 255
  }
  return extractDocumentFrameFeatures({ width, height, data })
}

// A stationary geometry worksheet under a camera with a warm edge, small
// block-level brightness changes and scattered sensor speckles at the border.
function geometrySheet(tick: number, edit?: 'diagonal' | 'minus' | 'decimal' | 'shadow' | 'turn' | 'correction') {
  const width = 320, height = 180, data = new Uint8ClampedArray(width * height * 4)
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const i = (y * width + x) * 4
    const square = x % 130 >= 38 && x % 130 <= 118 && y >= 30 && y <= 110
      && (x % 130 === 38 || x % 130 === 118 || y === 30 || y === 110)
    const printed = edit === 'turn' ? x % 20 < 5 && y % 18 < 8 : square || (y === 135 && x >= 80 && x < 87)
    const stroke = (edit === 'diagonal' && x >= 38 && x <= 118 && y === x - 8)
      || (edit === 'decimal' && x >= 120 && x <= 121 && y >= 139 && y <= 140)
      || (edit === 'minus' && x >= 120 && x < 127 && y === 135)
      || (edit === 'correction' && x === 83 && y >= 132 && y <= 138)
    const fluctuation = ((x >> 3) + (y >> 3) + tick) % 5 - 2
    const speckle = y === 0 && x % 40 === tick % 8 * 4 + 3
    const level = (printed || stroke ? 18 : 178) + fluctuation - (speckle ? 41 : 0)
      - (edit === 'shadow' && x > 85 && x < 144 && y > 100 ? 44 : 0)
    data.set(y >= 171 ? [190, 150, 120, 255] : [level, level, level, 255], i)
  }
  return extractDocumentFrameFeatures({ width, height, data })
}

function flashingSheet(dark: boolean, edit?: 'decimal' | 'minus' | 'patch' | 'drift' | 'blank') {
  const width = 320, height = 180, data = new Uint8ClampedArray(width * height * 4)
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const printed = edit !== 'blank' && x >= 32 && x < 290 && x % 13 < 7 && y % 14 < 3
    const mark = (edit === 'decimal' && x >= 120 && x <= 121 && y >= 91 && y <= 92)
      || (edit === 'minus' && x >= 120 && x < 127 && y === 91)
      || (edit === 'patch' && x >= 161 && x <= 162 && y >= 91 && y <= 92)
    const left = edit === 'drift' ? 180 : 161
    const level = mark ? 12 : printed ? 40 : dark && x >= left && x < left + 3 && y >= 91 && y < 94 ? 95 : 202
    data.set(edit !== 'blank' && x < 16 ? [199, 151, 119, 255] : [level, level, level, 255], 4 * (y * width + x))
  }
  return extractDocumentFrameFeatures({ width, height, data })
}

describe('persistent fixed-location flicker in automatic homework capture', () => {
  const pair = [flashingSheet(false), flashingSheet(true)]

  it('permits a strictly rechecked historical sample, never live matches or repeat submissions', () => {
    const monitor = new DocumentFrameMonitor()
    const observe = (i: number) => monitor.observeFreshFrame(pair[i % 2], i * 500, i, true)!
    for (let i = 0; i < 11; i++) expect(observe(i).historyCaptureRecommended).toBeFalsy()
    const decision = observe(11)
    expect(decision).toMatchObject({ state: 'scene_motion', captureRecommended: false, historyCaptureRecommended: true })
    expect(documentFrameDiagnosticBands(decision, pair[1])).toMatchObject({
      frame_motion_band: 'lt_2', frame_skin_band: '025_to_10', frame_content_motion: 'changed',
      frame_paper_band: 'ge_10', frame_light_band: 'usable'
    })
    expect(monitor.matchesStableFrame(pair[1], 5600, 11, 'submission')).toBe(true)
    expect(monitor.matchesStableFrame(pair[0], 5600, 12, 'submission')).toBe(false)
    expect(monitor.matchesStableFrame(pair[1], 7100, 12, 'submission')).toBe(false)
    expect(monitor.matchesStableFrame(pair[1], 5600, 12, true)).toBe(false)
    expect(monitor.matchesStableFrame(pair[1], 5600, 12)).toBe(false)
    monitor.markCaptureAttempt(5600)
    for (let i = 12; i < 18; i++) expect(observe(i).captureRecommended).toBe(false)
    expect(monitor.matchesStableFrame(pair[1], 8600, 17, true)).toBe(false)
    expect(monitor.matchesStableFrame(pair[1], 8600, 17, 'submission')).toBe(true)
    monitor.markFlickerRead(pair[1].contentFingerprint!)
    for (let i = 18; i < 1200; i++) {
      const sample = observe(i)
      if (sample.captureRecommended || sample.historyCaptureRecommended) throw new Error(`Repeated history at frame ${i}`)
    }
    // A fixed, lasting difference in the same spot must be checked normally.
    for (let i = 1200; i < 1204; i++) {
      expect(monitor.observeFreshFrame(pair[0], i * 500, i, true)?.captureRecommended).toBe(false)
    }
    expect(monitor.observeFreshFrame(pair[0], 602_000, 1204, true)?.captureRecommended).toBe(true)
    expect(monitor.matchesStableFrame(pair[0], 602_100, 1205)).toBe(true)
  })

  it('does not accumulate evidence from untrusted, repeated, interrupted or rapid samples', () => {
    const monitor = new DocumentFrameMonitor()
    for (let i = 0; i < 16; i++) expect(monitor.observeFreshFrame(pair[i % 2], i * 500, i)?.historyOnly).toBeFalsy()
    for (let i = 16; i < 40; i++) expect(monitor.observeFreshFrame(pair[i % 2], i * 20 + 8000, i, true)?.historyOnly).toBeFalsy()
    for (let i = 0; i < 16; i++) expect(monitor.observeFreshFrame(pair[i % 2], 9000 + i * 500, 39, true)).toBeNull()
    expect(monitor.observeFreshFrame(pair[0], 17_000, 40, true)?.historyOnly).toBeFalsy()
    for (let i = 41; i < 51; i++) expect(monitor.observeFreshFrame(pair[i % 2], i * 500, i, true)?.historyOnly).toBeFalsy()
    expect(monitor.observeFreshFrame(pair[1], 25_500, 1, true)?.historyOnly).toBeFalsy()
    monitor.invalidateStability()
    expect(monitor.observeFreshFrame(pair[0], 26_000, 2, true)?.historyOnly).toBeFalsy()
  })

  it('never borrows a saved page, and resets for edits, occlusion, darkness, missing anchors and page changes', () => {
    for (const replacement of [flashingSheet(false, 'decimal'), flashingSheet(false, 'minus'), flashingSheet(false, 'patch'),
      flashingSheet(true, 'drift'), { ...pair[0], skinRatio: .13 }, { ...pair[0], brightness: 12 }, geometrySheet(0, 'turn')]) {
      const monitor = new DocumentFrameMonitor()
      monitor.markCaptured(pair[0].fingerprint, 0, pair[0].contentFingerprint)
      for (let i = 0; i < 14; i++) {
        expect(monitor.observeFreshFrame(pair[i % 2], 20_000 + i * 500, i, true)?.historyCaptureRecommended).toBeFalsy()
        expect(monitor.matchesCapturedPage(pair[0])).toBe(false)
      }
      expect(monitor.matchesStableFrame(replacement, 26_600, 14, 'submission')).toBe(false)
      expect(monitor.observeFreshFrame(replacement, 27_000, 14, true)?.historyOnly).toBeFalsy()
      expect(monitor.observeFreshFrame(pair[1], 27_500, 15, true)?.captureRecommended).toBe(false)
    }
    const blank = [flashingSheet(false, 'blank'), flashingSheet(true, 'blank')]
    const monitor = new DocumentFrameMonitor()
    for (let i = 0; i < 20; i++) expect(monitor.observeFreshFrame(blank[i % 2], i * 500, i, true)?.historyOnly).toBeFalsy()
  })
})

describe('continuous document frame monitor', () => {
  it('does not loop after storing a noisy-edge snapshot and still accepts the same page when genuinely clear', () => {
    const monitor = new DocumentFrameMonitor()
    for (let i = 0; i < 4; i++) monitor.observeFreshFrame(geometrySheet(i), i * 500, i)
    monitor.markCaptureAttempt(1500)
    monitor.markEdgeHistory(geometrySheet(3).contentFingerprint!)
    for (let i = 4; i < 36; i++) {
      expect(monitor.observeFreshFrame(geometrySheet(i), i * 500, i)?.captureRecommended).toBe(false)
    }
    const clear = geometrySheet(35)
    for (let i = 36; i < 40; i++) expect(monitor.observeFreshFrame(clear, i * 500, i)?.captureRecommended).toBe(i === 39)
  })

  it('admits a fresh noisy snapshot for OCR while keeping page identity and receipt checks strict', () => {
    const monitor = new DocumentFrameMonitor()
    const decisions = Array.from({ length: 4 }, (_, i) => monitor.observeFreshFrame(geometrySheet(i), i * 500, i))
    expect(decisions.map(d => d?.captureRecommended)).toEqual([false, false, false, true])
    const sample = geometrySheet(4)
    expect(sample.skinRatio).toBeCloseTo(.05)
    expect(decisions[3]?.motionScore).toBeLessThan(2)
    expect(decisions[3]?.contentMotion).toBe('changed') // raw diagnostic remains strict
    expect(monitor.matchesStableFrame(sample, 1600, 3, 'submission')).toBe(true)
    expect(monitor.matchesStableFrame(sample, 1600, 4, 'submission')).toBe(true)
    expect(monitor.matchesStableFrame(sample, 1600, 4, true)).toBe(false)
    expect(monitor.matchesStableFrame(sample, 1600, 4)).toBe(false)
    expect(monitor.matchesStableFrame(sample, 1600, 2, 'submission')).toBe(false)
    expect(monitor.matchesStableFrame(sample, 3150, 5, 'submission')).toBe(false)
    expect(monitor.matchesStableFrame({ ...sample, skinRatio: .12 }, 1600, 4, 'submission')).toBe(false)
    monitor.markCaptured(sample.fingerprint, 1600, sample.contentFingerprint)
    expect(monitor.matchesCapturedPage(geometrySheet(5))).toBe(false)
    expect(monitor.observeFreshFrame(geometrySheet(6), 17_000, 6)?.captureRecommended).toBe(false)
    monitor.markUnconfirmedCapture(sample.contentFingerprint!)
    expect(monitor.observeFreshFrame(geometrySheet(7), 310_000, 7)?.captureRecommended).toBe(false)
    for (let i = 8; i < 12; i++) monitor.observeFreshFrame(geometrySheet(i, 'diagonal'), 310_000 + i * 500, i)
    expect(monitor.observeFreshFrame(geometrySheet(12, 'diagonal'), 316_000, 12)?.captureRecommended).toBe(true)
  })

  it('keeps weak connected ink at the very edge and sparse interior marks out of the noise exception', () => {
    const monitor = new DocumentFrameMonitor()
    for (let i = 0; i < 4; i++) monitor.observeFreshFrame(geometrySheet(i), i * 500, i)
    for (const points of [[80, 81, 82, 83], [4521, 5020, 5115, 7117]]) {
      const update = geometrySheet(4)
      for (const pos of points) update.contentFingerprint!.pixels[pos] -= 30
      expect(monitor.matchesStableFrame(update, 1600, 4, 'submission')).toBe(false)
    }
  })

  it.each(['diagonal', 'minus', 'decimal', 'correction', 'shadow', 'turn'] as const)(
    'keeps a real %s distinct from camera noise through the pre-submit check', edit => {
      const monitor = new DocumentFrameMonitor()
      for (let i = 0; i < 4; i++) monitor.observeFreshFrame(geometrySheet(i), i * 500, i)
      const prior = geometrySheet(3)
      monitor.markCaptured(prior.fingerprint, 1500, prior.contentFingerprint)
      const updated = geometrySheet(4, edit)
      expect(monitor.matchesStableFrame(updated, 1600, 4, 'submission')).toBe(false)
      expect(monitor.matchesCapturedPage(updated)).toBe(false)
      const moving = monitor.observeFreshFrame(updated, 2000, 4)
      expect(moving?.state).not.toBe('stable')
      expect(moving?.captureRecommended).toBe(false)
      if (edit === 'shadow' || edit === 'turn') return
      for (let i = 5; i < 8; i++) monitor.observeFreshFrame(geometrySheet(i, edit), i * 500, i)
      expect(monitor.observeFreshFrame(geometrySheet(8, edit), 17_000, 8)?.captureRecommended).toBe(true)
    }
  )

  it('accepts only a fresh clear draft matching the last stable sample', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 2 })
    const clear = syntheticPage(0, 0)
    monitor.observeFreshFrame(clear, 0, 10)
    monitor.observeFreshFrame(clear, 500, 11)
    expect(monitor.matchesStableFrame(clear, 600, 12)).toBe(true)
    expect(monitor.matchesStableFrame({ ...clear, skinRatio: .3 }, 600, 12)).toBe(false)
    expect(monitor.matchesStableFrame(syntheticPage(0, 0, true), 600, 12)).toBe(false)
    expect(monitor.matchesStableFrame(clear, 2001, 12)).toBe(false)
    monitor.reset()
    expect(monitor.matchesStableFrame(clear, 600, 12)).toBe(false)
  })

  it('does not accumulate stability from a frozen frame and requires a newer draft frame', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 4 })
    const clear = syntheticPage(0, 0)
    expect(monitor.observeFreshFrame(clear, 0, 10)?.state).toBe('stabilizing')
    for (const at of [500, 1000, 1500, 2000]) expect(monitor.observeFreshFrame(clear, at, 10)).toBeNull()
    expect(monitor.matchesStableFrame(clear, 2100, 10)).toBe(false)
    for (const [token, at] of [[11, 2500], [12, 3000]] as const) {
      expect(monitor.observeFreshFrame(clear, at, token)?.state).toBe('stabilizing')
    }
    expect(monitor.observeFreshFrame(clear, 3500, 13)?.state).toBe('stable')
    expect(monitor.matchesStableFrame(clear, 3600, 13)).toBe(false)
    expect(monitor.matchesStableFrame(clear, 3600, 14)).toBe(true)
    // A reset device counter must rebuild stability, then can recover.
    expect(monitor.observeFreshFrame(clear, 4000, 1)?.state).toBe('stabilizing')
    expect(monitor.matchesStableFrame(clear, 4100, 2)).toBe(false)
    for (const [token, at] of [[2, 4500], [3, 5000]] as const) {
      expect(monitor.observeFreshFrame(clear, at, token)?.state).toBe('stabilizing')
    }
    expect(monitor.observeFreshFrame(clear, 5500, 4)?.state).toBe('stable')
    expect(monitor.matchesStableFrame(clear, 5600, 5)).toBe(true)
  })
  it('exports only coarse, bounded diagnostic bands without frame content', () => {
    const monitor = new DocumentFrameMonitor()
    const sample = syntheticPage(0, 0)
    const first = monitor.observe(sample, 0)
    const shifted = syntheticPage(2, 1, true)
    const next = monitor.observe(shifted, 500)
    expect(documentFrameDiagnosticBands(first, sample)).toEqual({
      frame_motion_band: 'lt_2', frame_skin_band: 'lt_025', frame_content_motion: 'unavailable',
      frame_paper_band: 'ge_10', frame_light_band: 'usable',
    })
    expect(documentFrameDiagnosticBands(next, shifted).frame_content_motion).toBe('changed')
    expect(JSON.stringify(documentFrameDiagnosticBands(next, shifted))).not.toContain('fingerprint')
  })
  it('requires a stable, unoccluded page before recommending OCR', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 3, minimumCaptureIntervalMs: 10_000 })
    expect(monitor.observe(frame(), 0).state).toBe('stabilizing')
    expect(monitor.observe(frame(), 500).captureRecommended).toBe(false)
    const stable = monitor.observe(frame(), 1_000)
    expect(stable.state).toBe('stable')
    expect(stable.captureRecommended).toBe(true)
  })

  it('treats small USB auto-exposure fluctuations as a stable page', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 3 })
    const fingerprints = [140, 143, 139].map((value) => new Uint8Array(48).fill(value))

    expect(monitor.observe(frame({ fingerprint: fingerprints[0] }), 0).state).toBe('stabilizing')
    expect(monitor.observe(frame({ fingerprint: fingerprints[1] }), 450).state).toBe('stabilizing')
    const settled = monitor.observe(frame({ fingerprint: fingerprints[2] }), 900)

    expect(settled.state).toBe('stable')
    expect(settled.captureRecommended).toBe(true)
  })

  it('settles a stationary page despite small image jitter and compression noise', () => {
    const monitor = new DocumentFrameMonitor()
    let decision = monitor.observe(syntheticPage(0, 0), 0)
    for (let i = 1; i < 8; i++) decision = monitor.observe(syntheticPage(i % 2 ? 2 : 0, i % 2), i * 500)
    expect(decision.state).toBe('stable')
    expect(decision.captureRecommended).toBe(true)
  })

  it('still detects a small new written mark after accounting for image jitter', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 2, minimumCaptureIntervalMs: 1000 })
    const first = syntheticPage(0, 0)
    monitor.observe(first, 0)
    expect(monitor.observe(syntheticPage(2, 1), 500).captureRecommended).toBe(true)
    const captured = syntheticPage(2, 1)
    monitor.markCaptured(captured.fingerprint, 500, captured.contentFingerprint)
    expect(monitor.observe(syntheticPage(0, 0, true), 1500).state).toBe('scene_motion')
    const updated = monitor.observe(syntheticPage(2, 1, true), 2000)
    expect(updated.state).toBe('stabilizing')
    expect(monitor.observe(syntheticPage(0, 0, true), 2500).captureRecommended).toBe(true)
  })

  it.each(['left', 'right', 'top', 'bottom'] as const)(
    'detects new ink at the %s edge and schedules another capture', (edge) => {
      const monitor = new DocumentFrameMonitor({ stableSamples: 1, minimumCaptureIntervalMs: 1000 })
      const before = syntheticPage(0, 0)
      monitor.observe(before, 0)
      monitor.markCaptured(before.fingerprint, 0, before.contentFingerprint)
      const after = syntheticPage(0, 0, false, edge)
      expect(monitor.observe(after, 1500).state).toBe('scene_motion')
      expect(monitor.matchesCapturedPage(after)).toBe(false)
      const settled = monitor.observe(after, 2000)
      expect(settled.state).toBe('stable')
      expect(settled.captureRecommended).toBe(true)
    }
  )

  it('does not treat a lone moved mark on an otherwise blank page as page jitter', () => {
    function sparse(markOffset: number) {
      const width = 320, height = 240, data = new Uint8ClampedArray(width * height * 4)
      for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
        const ink = x >= 120 + markOffset && x < 128 + markOffset && y >= 120 && y < 126
        const offset = (y * width + x) * 4
        data[offset] = data[offset + 1] = data[offset + 2] = ink ? 40 : 190
        data[offset + 3] = 255
      }
      return extractDocumentFrameFeatures({ width, height, data })
    }
    const monitor = new DocumentFrameMonitor({ stableSamples: 1, minimumCaptureIntervalMs: 1000 })
    const before = sparse(0)
    monitor.observe(before, 0)
    monitor.markCaptured(before.fingerprint, 0, before.contentFingerprint)
    const changed = sparse(2)
    expect(monitor.observe(changed, 2000).state).toBe('scene_motion')
    expect(monitor.matchesCapturedPage(changed)).toBe(false)
  })

  it('waits for motion to settle and defers capture through occlusion', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 2 })
    monitor.observe(frame(), 0)
    const moving = frame({
      skinRatio: 0.08,
      fingerprint: new Uint8Array(48).map((_, index) => index % 2 ? 210 : 70)
    })
    expect(monitor.observe(moving, 500).state).toBe('scene_motion')
    const covered = frame({ skinRatio: 0.28 })
    const result = monitor.observe(covered, 1_000)
    expect(result.state).toBe('occluded')
    expect(result.captureRecommended).toBe(false)
  })

  it('emits a page change and captures only after the new page settles', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 2, minimumCaptureIntervalMs: 10_000 })
    monitor.observe(frame(), 0)
    const first = monitor.observe(frame(), 500)
    expect(first.captureRecommended).toBe(true)
    monitor.markCaptured(frame().fingerprint, 500)

    const changed = frame({ fingerprint: new Uint8Array(48).fill(70) })
    expect(monitor.observe(changed, 1_000).state).toBe('page_changed')
    const settled = monitor.observe(changed, 1_500)
    expect(settled.state).toBe('stable')
    expect(settled.captureRecommended).toBe(false)
    expect(monitor.observe(changed, 10_499).captureRecommended).toBe(false)
    expect(monitor.observe(changed, 10_500).captureRecommended).toBe(true)
  })

  it('does not repeatedly OCR an unchanged page before the refresh interval', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 2, minimumCaptureIntervalMs: 10_000, refreshCaptureIntervalMs: 60_000 })
    monitor.observe(frame(), 0)
    monitor.observe(frame(), 500)
    monitor.markCaptured(frame().fingerprint, 500)
    expect(monitor.observe(frame(), 11_000).captureRecommended).toBe(false)
    expect(monitor.observe(frame(), 61_000).captureRecommended).toBe(true)
  })

  it('keeps scenes without a usable page out of the OCR path', () => {
    const monitor = new DocumentFrameMonitor()
    const result = monitor.observe(frame({ paperRatio: 0.04, brightness: 60 }), 0)
    expect(result.state).toBe('no_page')
    expect(result.captureRecommended).toBe(false)
  })

  it('retries a failed OCR attempt after cooldown without treating it as saved content', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 1, minimumCaptureIntervalMs: 10_000 })
    expect(monitor.observe(frame(), 0).captureRecommended).toBe(true)
    monitor.markCaptureAttempt(0)
    expect(monitor.observe(frame(), 9_999).captureRecommended).toBe(false)
    expect(monitor.observe(frame(), 10_000).captureRecommended).toBe(true)
    monitor.markCaptured(frame().fingerprint, 10_000)
    expect(monitor.observe(frame(), 20_000).captureRecommended).toBe(false)
  })

  it('retries an invalidated OCR promptly once per minute, but still requires fresh stable frames', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 2 })
    const clear = frame()
    monitor.observeFreshFrame(clear, 0, 1)
    expect(monitor.observeFreshFrame(clear, 500, 2)?.captureRecommended).toBe(true)
    monitor.markCaptureAttempt(500)
    monitor.observeFreshFrame({ ...clear, skinRatio: .3 }, 1000, 3)
    monitor.markStaleCaptureAttempt(1000)
    expect(monitor.observeFreshFrame(clear, 5000, 4)?.captureRecommended).toBe(false)
    expect(monitor.observeFreshFrame(clear, 5499, 5)?.captureRecommended).toBe(false)
    expect(monitor.observeFreshFrame(clear, 5500, 6)?.captureRecommended).toBe(true)
    monitor.markCaptureAttempt(5500)
    monitor.observeFreshFrame({ ...clear, skinRatio: .3 }, 6000, 7)
    monitor.markStaleCaptureAttempt(6000)
    monitor.observeFreshFrame(clear, 10_500, 8)
    expect(monitor.observeFreshFrame(clear, 10_501, 9)?.captureRecommended).toBe(false)
    expect(monitor.observeFreshFrame(clear, 20_500, 10)?.captureRecommended).toBe(true)
  })

  it('counts the limit when an early request starts and retains it through camera reset', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 1 })
    monitor.markCaptureAttempt(0)
    monitor.markStaleCaptureAttempt(1000)
    expect(monitor.canCaptureAt(5000)).toBe(true)
    monitor.markCaptureAttempt(5000) // actual early request starts here
    monitor.reset() // device release must not reset either request budget
    expect(monitor.canCaptureAt(10_000)).toBe(false)
    monitor.markCaptureAttempt(20_000)
    monitor.markStaleCaptureAttempt(21_000)
    expect(monitor.canCaptureAt(25_000)).toBe(false)
    expect(monitor.canCaptureAt(35_000)).toBe(true)
    monitor.markCaptureAttempt(61_000)
    monitor.markStaleCaptureAttempt(62_000)
    expect(monitor.canCaptureAt(66_000)).toBe(true)
  })

  it('clears saved page identity but keeps the request interval across camera lifecycle', () => {
    const monitor = new DocumentFrameMonitor({ stableSamples: 1 })
    monitor.markCaptured(frame().fingerprint, 50_000)
    monitor.reset()
    expect(monitor.observe(frame(), 50_001).captureRecommended).toBe(false)
    expect(monitor.observe(frame(), 65_000).captureRecommended).toBe(true)
  })
})
