import { describe, expect, it, vi } from 'vitest'
import { DocumentCameraExposure, paperPreviewFilter } from './documentCameraExposure'
import type { DocumentFrameFeatures } from './documentFrameMonitor'

function paper(paperLuma: number, sharpness = .8, clipping = 0): DocumentFrameFeatures {
  return { fingerprint: new Uint8Array(48).fill(120), paperMeter: { paperLuma, clipping, sharpness },
    skinRatio: .01, paperRatio: .35, brightness: 105, contrast: 75 }
}

function fixture() {
  let brightness = 48
  const report = vi.fn(), read = vi.fn()
  const original = {width: {ideal: 4160}, advanced: [{focusMode: 'continuous'}]}
  const apply = vi.fn(async (c: {advanced?: {brightness?: number}[]}) => {
    brightness = c.advanced?.at(-1)?.brightness ?? brightness
  })
  const track = {
    readyState:'live', getSettings: () => ({brightness}),
    getCapabilities: () => ({brightness: {min: 0, max: 96, step: 1}}),
    getConstraints: () => original, applyConstraints:apply,
  } as unknown as MediaStreamTrack
  const setup = () => new DocumentCameraExposure(track, report, read)
  const auto = setup()
  async function feed(frame: DocumentFrameFeatures, start = 0, n = 4, motion = .1, camera = auto) {
    for (let i=0;i<n;i++) camera.observe(frame, motion, start + 500 * i)
    await Promise.resolve()
    await Promise.resolve()
    await Promise.resolve()
  }
  return { auto, setup, feed, report, read, apply, value: () => brightness, original, track }
}

describe('scope automatic light to each fresh worksheet stream', () => {
  it('restores a value written by a driver that then rejected the adjustment', async () => {
    const f = fixture()
    const write = f.apply.getMockImplementation()!
    f.apply.mockImplementationOnce(async constraints => {
      await write(constraints)
      throw Error('driver rejected after write')
    })
    await f.feed(paper(90))
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(f.value()).toBe(48)
    expect(f.report).toHaveBeenCalledWith('restored', expect.anything())
  })

  it('retries a rejected restore once while still owning the same adjustment', async () => {
    const f = fixture()
    await f.feed(paper(90))
    expect(f.value()).toBe(60)
    f.apply.mockRejectedValueOnce(Error('momentary camera busy'))
    await f.auto.close()
    expect(f.value()).toBe(48)
    expect(f.report).toHaveBeenLastCalledWith('restored',expect.anything())
  })

  it('leaves a manual value alone if another controller changed it during restore', async () => {
    const f = fixture()
    const write = f.apply.getMockImplementation()!
    await f.feed(paper(90))
    f.apply.mockImplementationOnce(async () => {
      await write({advanced:[{brightness:61}]})
      throw Error('intervening setting')
    })
    await f.auto.close()
    expect(f.value()).toBe(61)
    expect(f.report).toHaveBeenLastCalledWith('manual_override',{})
  })
  it('adjusts on every open even when the full-frame mean is not very dark and verifies new paper pixels', async () => {
    const f = fixture()
    for (const camera of [f.auto, f.setup()]) {
      await f.feed(paper(106), 0, 3, .1, camera)
      expect(f.value()).toBe(48)
      await f.feed(paper(108), 1500, 1, .1, camera)
      expect(f.value()).toBe(60)
      expect(f.apply).toHaveBeenLastCalledWith({...f.original, advanced:[...f.original.advanced, {brightness:60}]})
      await f.feed(paper(173), 5300, 14, .1, camera)
      expect(f.value()).toBe(60)
      expect(f.report).toHaveBeenLastCalledWith('metered', expect.objectContaining({paper_luma:173,paper_light:'balanced'}))
      await camera.close()
      expect(f.value()).toBe(48)
    }
  })
  it('does not brighten a dark desk, moving writing, shadow, mixed light or already-lit page', async () => {
    const f = fixture()
    await f.feed({...paper(183),brightness:37})
    await f.feed({...paper(94),skinRatio:.25}, 2000)
    await f.feed({...paper(99),brightness:200}, 4000)
    await f.feed(paper(130,.6,.1), 6000)
    await f.feed(paper(98), 8000, 5, 15)
    expect(f.apply).not.toHaveBeenCalled()
  })

  it('updates the display after gradual shadow movement without waiting a minute or chasing it with hardware', async () => {
    const f = fixture()
    const frame = paper(176,.75,.12)
    Object.assign(frame.paperMeter!, {lowLuma: 144, highLuma: 238})
    await f.feed(frame)
    Object.assign(frame.paperMeter!, {lowLuma: 119})
    await f.feed(frame,2000)
    expect(f.read).toHaveBeenLastCalledWith(expect.objectContaining({paper_low:119}))
    expect(f.apply).not.toHaveBeenCalled()
    expect(f.report).toHaveBeenCalledTimes(1)
  })
  it('protects darker cells while reducing saturated whites on otherwise bright print by a half step', async () => {
    const f = fixture()
    const mixed = paper(196, .81, .25)
    Object.assign(mixed.paperMeter!, {lowLuma: 88, highLuma: 254})
    await f.feed(mixed)
    expect(f.value()).toBe(48)
    const read = f.read.mock.calls.at(-1)![0]
    expect(read).toMatchObject({paper_light:'uneven',paper_low:88,paper_high:254})
    expect(paperPreviewFilter(read, 'tone')).toBe('url(#tone)')
    const bright = paper(228, .84, .31)
    Object.assign(bright.paperMeter!, {lowLuma: 169, highLuma: 254})
    await f.feed(bright, 2100)
    expect(f.value()).toBe(42)
    await f.feed(bright, 8000, 8)
    expect(f.value()).toBe(42)
    await f.feed(mixed, 13000)
    expect(f.value()).toBe(48)
    await f.feed(bright, 49000, 10)
    expect(f.value()).toBe(48)
  })
  it.each([paper(245,.8,.24),paper(140,.26)])('backs off gain on clipped or softer ink and allows a pause', async next => {
    const f = fixture()
    await f.feed(paper(100))
    expect(f.value()).toBe(60)
    await f.feed(next, 5200)
    await f.auto.suspend()
    expect(f.value()).toBe(48)
    expect(f.report).toHaveBeenCalledWith('restored',expect.objectContaining({ exposure_reason: next.paperMeter!.sharpness < .4 ? 'softened' : 'overshoot' }))
  })
  it('lowers hardware brightness only for persistently clipped paper, then holds', async () => {
    const f = fixture()
    await f.feed(paper(244,.75,.48))
    expect(f.value()).toBe(36)
    await f.feed(paper(195), 5200, 20)
    expect(f.value()).toBe(36)
    await f.auto.close()
    expect(f.value()).toBe(48)
  })
  it('keeps a measured preview-only correction when the camera ignores adjustments', async () => {
    const f = fixture()
    f.apply.mockResolvedValue(undefined)
    await f.feed(paper(99))
    await f.feed(paper(99), 5200)
    expect(f.apply).toHaveBeenCalledTimes(1)
    expect(f.report).toHaveBeenCalledWith('ignored', {exposure_axis:'brightness'})
    expect(paperPreviewFilter(f.read.mock.calls.at(-1)![0])).toBe('brightness(1.65)')
    await f.feed(paper(184), 8000)
    expect(paperPreviewFilter(f.read.mock.calls.at(-1)![0])).toBeUndefined()
  })
})
