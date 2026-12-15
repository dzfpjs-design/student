import type { DocumentPreviewPageDraft } from './types'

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
  const historical = lines.filter(line => line.status === 'historical').length
  const conflicts = lines.filter(line => line.conflict).length
  const atCapacity = ['source_limit', 'line_limit'].includes(draft.reason)
  const unmapped = atCapacity ? [] : (textMatch ?? draft).unmapped_lines ?? []
  return <section aria-label="累计纸面文字草稿">
    <strong>{atCapacity ? '已保存的纸面草稿' : textMatch ? '按题文位置合看的草稿' : draft.merged ? '累计纸面文字，待核对' : '本次纸面文字，待核对'}</strong>
    <small>{textMatch?.frame_count ?? draft.frame_count} 次采样 · {lines.length} 行文字{historical > 0 ? ` · ${historical} 行来自先前画面` : ''}{conflicts > 0 ? ` · ${conflicts} 行有不同读值` : ''}</small>
    {pair && <small>相邻两次采样合看有 {pair.question_count} 道完整题干。第 {pair.recovered_numbers.join('、')} 题来自前一张，请核对是否同页。</small>}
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
