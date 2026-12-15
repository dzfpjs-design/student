import { describe, expect, it } from 'vitest'
import { extractDocumentFrameFeatures } from './documentFrameMonitor'

// Eight cells of print. The surrounding desk and white book margins can
// occupy most of the image without saying anything about paper exposure.
function sample(paper: number, surround: number, mode: 'sharp' | 'soft' | 'glare' | 'hand' | 'covered' | 'blank' | 'noise' = 'sharp',
  cellLuma?: number[]) {
  const width = 320, height = 180
  const data = new Uint8ClampedArray(width * height * 4)
  let seed = 29
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const sheet = x >= 80 && x < 240 && y >= 60 && y < 120
    const cell = (Math.floor(y / 30) - 2) * 4 + Math.floor(x / 40) - 2
    const background = cellLuma?.[cell] ?? (mode === 'glare' && x < 120 ? 254 : paper)
    const distance = Math.min(5, Math.abs(x % 10 - 2))
    const ink = mode === 'soft' ? [.34, .27, .14, .04, 0, 0][distance] : distance < 2 ? .85 : 0
    const printed = mode !== 'blank' && y % 30 >= 5 && y % 30 < 23
    let level = sheet ? background * (1 - (printed ? ink : 0)) : surround
    if (mode === 'noise') {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0
      level = paper + (seed >>> 16) % 71 - 35
    }
    // A warm occlusion with crease-like dark edges can pass a luminance-only test.
    const hand = sheet && (mode === 'hand' || (mode === 'covered' && x < 160))
    data.set(hand && level > 100 ? [189, 161, 147, 255] : [level, level, level, 255], (y * width + x) * 4)
  }
  return extractDocumentFrameFeatures({ width, height, data })
}

describe('document paper exposure and sharpness', () => {
  it('measures bright paper on a black desk before normalising the fingerprint', () => {
    const f = sample(198, 5)
    expect(f.brightness).toBeLessThan(45)
    expect(f.paperMeter).toEqual({ paperLuma: 198, lowLuma: 198, highLuma: 198, clipping: 0, sharpness: 1 })
  })
  it('ignores saturated blank margins when the printed area is in shadow', () => {
    const f = sample(68, 255)
    expect(f.brightness).toBeGreaterThan(200)
    expect(f.paperMeter).toMatchObject({ paperLuma: 68, lowLuma: 68, highLuma: 68 })
    expect(f.paperMeter?.clipping).toBe(0)
  })
  it('flags local clipping even when most cells are well exposed', () => {
    const f = sample(174, 20, 'glare')
    expect(f.paperMeter).toMatchObject({ paperLuma: 174, lowLuma: 174, highLuma: 254 })
    expect(f.paperMeter?.clipping).toBeCloseTo(.25)
    expect(sample(252, 5).paperMeter?.clipping).toBe(1)
  })
  it('distinguishes a shadow and highlights on one page from even lighting with the same median', () => {
    const mixed = sample(196, 255, 'sharp', [76, 196, 255, 196, 196, 254, 196, 88]).paperMeter
    expect(mixed).toMatchObject({ lowLuma: 88, paperLuma: 196, highLuma: 254, clipping: .25 })
    const even = sample(196, 5, 'sharp', [76, 196, 255, 196, 196, 196, 196, 196]).paperMeter
    expect(even).toMatchObject({ lowLuma: 196, paperLuma: 196, highLuma: 196, clipping: .125 })
  })
  it('keeps both extremes when only four printed cells remain visible', () => {
    const partial = sample(215, 5, 'covered', [215, 215, 80, 170, 215, 215, 254, 220])
    expect(partial.paperMeter).toMatchObject({ lowLuma: 80, highLuma: 254 })
  })
  it('preserves the visible half of a worksheet but rejects a warm occlusion alone', () => {
    const f = sample(215, 26, 'covered')
    expect(f.paperMeter).toMatchObject({ paperLuma: 215, lowLuma: 215, highLuma: 215 })
    const hand = sample(215, 26, 'hand')
    expect(hand.inkRegions).toBeDefined()
    expect(hand.paperMeter).toBeUndefined()
  })
  it.each([186, 75])('distinguishes crisp lines and soft stroke profiles at brightness %i', light => {
    const sharp = sample(light, 27, 'sharp').paperMeter
    const soft = sample(light, 27, 'soft').paperMeter
    expect(sharp?.sharpness).toBeGreaterThan(.5)
    expect(soft?.sharpness).toBeLessThan(.4)
  })
  it('withholds measurements for blank paper, shadow boundaries, noisy surfaces and darkness', () => {
    expect(sample(255, 255, 'blank').paperMeter).toBeUndefined()
    expect(sample(62, 235, 'blank').paperMeter).toBeUndefined()
    expect(sample(83, 4, 'noise').paperMeter).toBeUndefined()
    expect(sample(5, 2).paperMeter).toBeUndefined()
  })
})
