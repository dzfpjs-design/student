/** Measurements on the actual paper behind visible strokes, before gain normalisation. */
export type DocumentPaperMeter = {
  paperLuma: number // 0–255, median background brightness of text-bearing cells
  lowLuma?: number // 0–255, lower end of the central 60% of cell backgrounds
  highLuma?: number // 0–255, upper end of the same trimmed range
  clipping: number // 0–1, fraction of sampled backgrounds near white saturation
  sharpness: number // 0–1, edge steepness relative to local paper and ink contrast
}

function sortedMedian(values: number[]): number {
  const mid = Math.floor(values.length / 2)
  return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2
}

function paperTone(rgba: Uint8ClampedArray, i: number, value: number) {
  const r = rgba[4 * i], g = rgba[4 * i + 1], b = rgba[4 * i + 2]
  const spread = Math.max(r, g, b) - Math.min(r, g, b)
  return spread <= Math.max(12, value * .3)
    && !(r > 70 && g > 35 && b > 20 && r > g * 1.08 && r > b * 1.18 && spread > 18)
}

// Use the steepest one-pixel step along each side of a stroke. A sharp
// stroke has most of its contrast in one step, even if several pixels wide.
function edge(pixels: Uint8Array, i: number, step: number) {
  const a = pixels[i], b = pixels[i + step], c = pixels[i + 2 * step], d = pixels[i + 3 * step]
  return Math.max(0, b - a, c - b, d - c) / Math.max(d - a, d * .45)
}

export function measureDocumentPaper(
  pixels: Uint8Array, image: Pick<ImageData, 'data' | 'width' | 'height'>,
  regions?: ReadonlyMap<number, Uint8Array>
): DocumentPaperMeter | undefined {
  if (!regions || regions.size < 3) return
  const { data, width, height } = image
  const light: number[] = [], clarity: number[] = []
  let clipping = 0
  for (const [cell, bins] of regions) {
    const col = cell % 8, row = Math.floor(cell / 8)
    const y0 = Math.max(3, Math.ceil(row * height / 6)), y1 = Math.min(height - 3, Math.ceil((row + 1) * height / 6))
    const x0 = Math.max(3, Math.ceil(col * width / 8)), x1 = Math.min(width - 3, Math.ceil((col + 1) * width / 8))
    // Estimate the noise floor along flatter image directions so genuine
    // line edges do not set the threshold for their own stroke contrast.
    let noise = 0, n = 0
    for (let y = y0; y < y1; y += 2) for (let x = x0; x < x1; x += 2) {
      const i = y * width + x
      noise += Math.min(Math.abs(pixels[i] - pixels[i + 1]), Math.abs(pixels[i] - pixels[i + width]))
      n++
    }
    if (!n) continue
    const floor = Math.max(6, 5 * noise / n)
    let sum = 0, clipped = 0, scores = 0, count = 0
    // Both sides of two neighbouring ink pixels must be lighter. This
    // rejects a desk boundary, a cast shadow edge and isolated dark noise.
    const sample = (i: number, step: number, along: number) => {
      const j = i + along, offset = 3 * step
      const a = pixels[i - offset], b = pixels[i + offset]
      const level = Math.min(a, b)
      const contrast = Math.max(floor, level * .16)
      if (level < 14 || level - pixels[i] < contrast
          || Math.min(pixels[j - offset], pixels[j + offset]) - pixels[j] < contrast
          || Math.abs(a - b) > Math.max(12, level * .25)
          || !paperTone(data, i - offset, a) || !paperTone(data, i + offset, b)) return
      sum += a + b
      clipped += Number(a >= 250) + Number(b >= 250)
      scores += Math.min(1, edge(pixels, i, step), edge(pixels, i, -step))
      count++
    }
    for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) {
      if (!bins[Math.floor(y * 48 / height) % 8 * 8 + Math.floor(x * 64 / width) % 8]) continue
      const i = y * width + x
      sample(i, 1, width)
      sample(i, width, 1)
    }
    if (count < 4) continue
    // Equal cell weights prevent one dense block of text from dominating.
    light.push(sum / (2 * count))
    clarity.push(scores / count)
    clipping += clipped / (2 * count)
  }
  if (light.length < 3) return
  light.sort((a, b) => a - b)
  clarity.sort((a, b) => a - b)
  // Approximate P20/P80 without inventing intermediate levels at a shadow
  // boundary. With only 3–4 usable cells keep both extremes for protection.
  const trim = Math.floor(light.length / 5)
  return {
    paperLuma: Math.round(sortedMedian(light)),
    lowLuma: Math.round(light[trim]),
    highLuma: Math.round(light[light.length - 1 - trim]),
    clipping: clipping / light.length,
    sharpness: sortedMedian(clarity),
  }
}
