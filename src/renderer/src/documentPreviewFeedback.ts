import type { DocumentOcrPreview } from './types'
import type { PaperReading } from './documentCameraExposure'

/** One quiet hint for the current sheet. Sparse OCR alone cannot identify the cause. */
export function repeatedSparsePreview(items: readonly DocumentOcrPreview[], pageToken?: string,
  generation?: number, reading?: PaperReading, now = Date.now()): string | null {
  if (!pageToken || generation === undefined || items.length < 3) return null
  const latest = items.slice(0, 3)
  const times = latest.map(item => Date.parse(item.created_at))
  if (!times.every(Number.isFinite) || now < times[0] || now - times[0] > 90_000
      || times[0] <= times[1] || times[1] <= times[2] || times[0] - times[2] > 120_000
      || new Set(latest.map(item => item.preview_id)).size !== 3) return null
  if (latest.some(item => item.inspection_turn_id || item.history_reason || item.textbook || item.generation !== generation
    || item.page_draft?.page_token !== pageToken || item.question_count !== 0
    || item.page_draft.reason !== 'insufficient_anchors' || item.text.replace(/\s/g, '').length > 16)) return null
  const tip = reading?.paper_light === 'dim' ? '可以从侧面补光。'
    : reading?.paper_light === 'clipped' ? '可以移开纸面上的反光。'
      : reading && reading.paper_sharpness < 40 ? '可以调整镜头和纸面的距离，让字更清楚。'
        : '如果正在写作业，请让题目和题号都在画面里。'
  return '连续几次都没读清纸面文字。' + tip + '我会继续自动识别。'
}
