import type { DocumentPreviewPageDraft, SuggestedPaperWork } from './types'

// A suggestion references one short run of previews, never a grade or a
// request to submit the sheet. Discard incomplete or ambiguous references.
export function checkedWorkSuggestion(value: SuggestedPaperWork | undefined, target: { preview_id?: string } | { artifact_id: string }) {
  if (value?.review_required !== true) return null
  const { source_preview_ids: ids, groups } = value
  if (!Array.isArray(ids) || ids.length > 8 || new Set(ids).size !== ids.length
    || !Array.isArray(groups) || !groups.length || groups.length > 300) return null
  if ('artifact_id' in target) {
    if (typeof target.artifact_id !== 'string' || !target.artifact_id.trim() || ids.length < 1 || ids.length > 7
      || ids.includes(target.artifact_id)) return null
  } else if (ids.length < 2 || (target.preview_id !== undefined && ids[ids.length - 1] !== target.preview_id)) return null
  for (const id of ids) if (typeof id !== 'string' || !id || id.length > 256 || /\s/.test(id)) return null
  const numbers = new Set<number>()
  let lines = 0
  for (const group of groups) {
    if (!group || !Number.isSafeInteger(group.number) || group.number < 1 || group.number > 999
      || numbers.has(group.number) || !Number.isSafeInteger(group.line_count) || group.line_count < 1
      || !Number.isSafeInteger(group.conflict_count) || group.conflict_count < 0
      || group.conflict_count > group.line_count) return null
    numbers.add(group.number)
    lines += group.line_count
  }
  return lines <= 300 ? value : null
}

export function suggestedWorkText(value: SuggestedPaperWork) {
  const groups = value.groups.map(g => `第 ${g.number} 题 ${g.line_count} 行`).join('、')
  const conflicts = value.groups.reduce((sum, g) => sum + g.conflict_count, 0)
  return `作答可能对应${groups}。${conflicts > 0 ? `有 ${conflicts} 行的符号或读数待核对` : '待核对'}，未判分。`
}

function DraftReading({text, ink_reading}: {text: string; ink_reading?: string}) {
  return <>
    <span>{ink_reading ?? text}</span>
    {ink_reading && <small>墨迹复读，待核对 · 原识别：{text}</small>}
  </>
}

export function DocumentPageDraft({ draft }: { draft: DocumentPreviewPageDraft }) {
  const textMatch = !draft.merged && draft.text_continuity?.method === 'ocr_text_geometry_v1'
    && draft.text_continuity.status === 'candidate' && draft.text_continuity.lines.length
    ? draft.text_continuity : undefined
  const lines = textMatch?.lines ?? draft.lines
  const pair = textMatch?.printed_pair
  const suggestion = checkedWorkSuggestion(draft.suggested_work, { preview_id: lines.find(line => line.status === 'current')?.preview_id })
  const historical = lines.filter(line => line.status === 'historical').length
  const conflicts = lines.filter(line => line.conflict).length
  const atCapacity = ['source_limit', 'line_limit'].includes(draft.reason)
  const unmapped = atCapacity ? [] : (textMatch ?? draft).unmapped_lines ?? []
  return <section aria-label="累计纸面文字草稿">
    <strong>{atCapacity ? '已保存的纸面草稿' : textMatch ? '按题文位置合看的草稿' : draft.merged ? '累计纸面文字，待核对' : '本次纸面文字，待核对'}</strong>
    <small>{textMatch?.frame_count ?? draft.frame_count} 次采样 · {lines.length} 行文字{historical > 0 ? ` · ${historical} 行来自先前画面` : ''}{conflicts > 0 ? ` · ${conflicts} 行有不同读值` : ''}</small>
    {pair && <small>相邻两次采样合看有 {pair.question_count} 道完整题干。第 {pair.recovered_numbers.join('、')} 题来自前一张，请核对是否同页。</small>}
    {suggestion && <small>{suggestedWorkText(suggestion)}</small>}
    <small>{atCapacity ? '本次新读值未加入这份草稿，仍单独保存。' : textMatch
      ? '几处题干的文字和位置相符。标为「先前画面」的文字可用来核对原来被挡住的行。'
      : draft.merged
      ? '只累计实际读到的文字。先前画面的内容可能已经修改，请对照纸面核对不同读值。'
      : '尚未确认与先前画面是同一页，先单独保留这次读到的内容。'}</small>
    {draft.has_archived_alternatives && <small>同一小块纸面有多种旧读值时，草稿会挑一条供核对。更早的原始识别仍单独保存。</small>}
    <ul aria-label="已对齐的草稿文字" style={{ paddingInlineStart: '1.4em', overflowWrap: 'anywhere' }}>
      {lines.map((line, index) => <li key={`${line.preview_id}:${index}`}>
        {line.conflict && <b>不同读值 · </b>}
        {line.status === 'historical' && <span>先前画面 · </span>}
        <DraftReading {...line} />
      </li>)}
    </ul>
    {unmapped.length > 0 && <section aria-label="本次单独保留的文字">
      <strong>{textMatch ? '位置或读值待核对' : '本次单独保留的文字'}</strong>
      <small>{unmapped.length} {textMatch ? '行文字单独保留，供对照原页核对。' : '行文字尚未对齐，已单独保存，没有并入上面的草稿。'}</small>
      <ul style={{ paddingInlineStart: '1.4em', overflowWrap: 'anywhere' }}>
        {unmapped.map((line, index) => <li key={`${line.preview_id}:unmapped:${index}`}>{line.status === 'historical' && <span>先前画面 · </span>}<DraftReading {...line} /></li>)}
      </ul>
    </section>}
    <small>未读到的区域仍未知。草稿不会自动判错或计入学习报告。</small>
  </section>
}
