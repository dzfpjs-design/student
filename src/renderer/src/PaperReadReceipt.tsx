import type { DocumentPageRevision } from './types'
import { checkedWorkSuggestion, suggestedWorkText } from './DocumentPageDraft'
import { readableTopic, TextbookReading } from './TextbookReading'

function validCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

// A stored snapshot can be useful after a restart but must never be used as
// the active sheet for voice, grading, or a new camera inspection.
export function paperReceipt(page: DocumentPageRevision | null, session: string, child?: string) {
  if (!page || !child || page.child_id !== child || page.session_id !== session
      || page.observation_counts_verified === undefined) return null
  // Only older receipts lack an inventory. Null means the page's geometry
  // could not be verified, not that OCR blocks can stand in for questions.
  const inventory = page.paper_inventory
  const count = inventory === undefined ? page.observed_question_count : inventory?.located_questions
  const ink = inventory === undefined ? page.observed_handwritten_question_count : inventory?.located_handwriting
  const fragments = inventory === undefined ? 0 : inventory?.partial_fragments
  const pendingWork = inventory === undefined ? 0 : inventory?.pending_work
  const time = page.created_at && Number.isFinite(Date.parse(page.created_at))
    ? new Date(page.created_at).toLocaleString('zh-CN', {
      month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false
    }) : null
  const verified = page.observation_counts_verified === true && validCount(count) && validCount(ink)
    && ink <= count && validCount(fragments) && validCount(pendingWork)
  const textbook = page.observation_counts_verified === true ? readableTopic(page.textbook) : null
  const hint = verified && checkedWorkSuggestion(page.suggested_work, { artifact_id: page.artifact_id })
  const rows = verified && count && Array.isArray(page.paper_work_readings) ? page.paper_work_readings.filter(
    r => r?.review_required === true && Number.isSafeInteger(r.number) && r.number > 0 && r.number <= 999
      && typeof r.text === 'string' && r.text.trim() && r.text.length <= 160
      && (r.ink_reading === undefined || (typeof r.ink_reading === 'string' && r.ink_reading.length <= 161))) : []
  return { session, child, time, verified, count: verified ? count : 0, ink: verified ? ink : 0,
    ...(textbook ? { textbook } : {}),
    ...(hint ? { suggestion: suggestedWorkText(hint) } : {}),
    fragments: verified ? fragments : 0, pendingWork: verified ? pendingWork : 0,
    rowCount: rows.length, uncertain: rows.filter(row => row.ink_reading
      || /^\d{2,12}=\d{1,12}$/.test(row.text.normalize('NFKC').replace(/\s/g, ''))).length,
    hasText: verified && typeof page.extracted_text === 'string' && Boolean(page.extracted_text.trim()) }
}

export function PaperReadReceipt({ value }: { value: NonNullable<ReturnType<typeof paperReceipt>> }) {
  const { time, verified, count, ink, hasText, rowCount, uncertain, fragments, pendingWork, suggestion, textbook } = value
  const incomplete = fragments > 0 || pendingWork > 0
  return <section className="paper-read-receipt" aria-label="上次保存的纸面">
    <header><strong>上次保存</strong>{time && <span>{time}</span>}</header>
    {textbook && <><TextbookReading book={textbook}/><span>课本内容待核对</span></>}
    {textbook && !count && !incomplete && !suggestion ? null
      : !verified ? <span>这次记录和原页暂时对不上，等重新识别后再核对。</span>
      : !count && !incomplete && !suggestion ? <span>{hasText ? '读到了纸面文字，内容待核对。' : '还没读清文字，请让纸面完整入镜。'}</span>
      : <>
        <div>{count > 0 && <span>分出 <b>{count}</b> 道题</span>}
          {rowCount > 0 && <span>题下读到 <b>{rowCount}</b> 行笔迹</span>}
          {(ink > 0 || (!rowCount && !incomplete && !suggestion)) && <span>手写作答对应到 <b>{ink}</b> 道题</span>}
          {fragments > 0 && <span>题干片段 <b>{fragments}</b> 处待核对</span>}
          {pendingWork > 0 && <span>疑似作答 <b>{pendingWork}</b> 处待核对</span>}
        </div>
        {suggestion && <span>与相邻画面合看，{suggestion}</span>}
        {(!suggestion || uncertain > 0) && <span>{textbook && !uncertain && !ink && !rowCount ? '练习内容待核对。'
          : !count ? '还没分清完整题目，请让题号和题干一起露出来。'
          : uncertain ? `有 ${uncertain} 行的运算符需要核对，尚未判对错。`
          : incomplete ? '请让题号和作答同时入镜，我会继续核对。' : ink || rowCount
          ? '作答还要核对，尚未判对错。' : '还没对上手写作答，露出题号和算式后会继续识别。'}</span>}
      </>}
  </section>
}
