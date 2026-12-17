import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { DocumentPageDraft } from './DocumentPageDraft'
import type { DocumentPreviewPageDraft } from './types'

const draft: DocumentPreviewPageDraft = {
  page_token: 'page', anchor_preview_id: 'first', frame_count: 2, merged: true, reason: 'matched',
  lines: ['先前看清的第一题', '这次看清的第二题'].map((text, i) => ({ text, status: i ? 'current' : 'historical',
    conflict: i === 1, frame_sha256: 'a'.repeat(64), preview_id: `p${i}`, confidence: .97,
    original_polygon: [[0, 0], [1, 0], [1, .1], [0, .1]], canonical_polygon: [[0, 0], [1, 0], [1, .1], [0, .1]] }))
}
afterEach(cleanup)
describe('accumulated paper text', () => {
  it('summarizes possible work without treating it as a grade or current answer', () => {
    const suggestion = { review_required: true as const, source_preview_ids: ['p0', 'p1'], groups: [
      { number: 4, line_count: 2, conflict_count: 1 }, { number: 5, line_count: 3, conflict_count: 0 }
    ] }
    const view = render(<DocumentPageDraft draft={{ ...draft, suggested_work: suggestion }}/>)
    expect(screen.getByText(/作答可能对应第 4 题 2 行、第 5 题 3 行/)).toHaveTextContent(/1 行的符号或读数待核对，未判分/)
    expect(screen.queryByRole('button')).toBeNull()
    view.rerender(<DocumentPageDraft draft={{ ...draft, suggested_work: { ...suggestion, source_preview_ids:['p1','p0'] } }}/>)
    expect(screen.queryByText(/作答可能对应/)).toBeNull()
  })
  it('shows both actual reads and distinguishes history and conflicts', () => {
    render(<DocumentPageDraft draft={draft} />)
    expect(screen.getByText('先前看清的第一题')).toBeTruthy()
    expect(screen.getByText('这次看清的第二题')).toBeTruthy()
    expect(screen.getByText('先前画面 ·')).toBeTruthy()
    expect(screen.getByText('不同读值 ·')).toBeTruthy()
    expect(screen.getByText(/2 次采样 · 2 行文字/)).toBeTruthy()
    expect(screen.getByText(/未读到的区域仍未知/)).toBeTruthy()
  })
  it('never describes unmatched frames as a merged full page', () => {
    render(<DocumentPageDraft draft={{ ...draft, merged: false, frame_count: 1 }} />)
    expect(screen.getByText(/尚未确认与先前画面是同一页/)).toBeTruthy()
    expect(screen.queryByText('累计纸面文字，待核对')).toBeNull()
  })
  it('keeps unaligned reads visible separately from the aligned draft', () => {
    const { canonical_polygon: _unused, ...observation } = draft.lines[1]
    render(<DocumentPageDraft draft={{ ...draft, unmapped_lines: [{ ...observation,
      text: '画面边缘的一行读值', status: 'current', reason: 'outside_reference_frame' }] } as DocumentPreviewPageDraft} />)
    expect(within(screen.getByLabelText('本次单独保留的文字')).getByText('画面边缘的一行读值')).toBeTruthy()
    expect(within(screen.getByRole('list', { name: '已对齐的草稿文字' })).queryByText('画面边缘的一行读值')).toBeNull()
    expect(screen.getByText(/1 行文字尚未对齐，已单独保存/)).toBeTruthy()
  })
  it('labels a full draft as saved history instead of claiming this frame was added', () => {
    render(<DocumentPageDraft draft={{ ...draft, merged: false, reason: 'line_limit',
      lines: draft.lines.map(line => ({ ...line, status: 'historical' })) }} />)
    expect(screen.getByText('已保存的纸面草稿')).toBeTruthy()
    expect(screen.getByText(/本次新读值未加入这份草稿，仍单独保存/)).toBeTruthy()
    expect(screen.queryByText(/尚未确认与先前画面是同一页/)).toBeNull()
    expect(screen.queryByText('本次纸面文字，待核对')).toBeNull()
  })
  it('explains that the draft shows only selected alternatives when original reads are retained', () => {
    render(<DocumentPageDraft draft={{ ...draft, has_archived_alternatives: true }} />)
    expect(screen.getByText(/更早的原始识别仍单独保存/)).toBeTruthy()
  })
  it('shows a source-backed ink reading as a draft alongside the original OCR text', () => {
    render(<DocumentPageDraft draft={{ ...draft, lines: [{ ...draft.lines[1],
      text: '24682=1234', ink_reading: '2468÷2=1234' }] }} />)
    expect(screen.getByText('2468÷2=1234')).toBeTruthy()
    expect(screen.getByText('墨迹复读，待核对 · 原识别：24682=1234')).toBeTruthy()
  })
})

it('shows a complementary observed line for a text-coordinate candidate without claiming pixel registration', () => {
  const combined = [{...draft.lines[0], text:'上一帧可见的试题行',status:'historical' as const,conflict:false},
    {...draft.lines[1], text:'本次看到的下一行',conflict:false}]
  render(<DocumentPageDraft draft={{...draft,merged:false,text_continuity:{method:'ocr_text_geometry_v1',
    status:'candidate',frame_count:2,lines:combined,
    printed_pair:{previous_preview_id:'old',question_count:4,recovered_numbers:[2]}}}}/>)
  expect(screen.getByText(/相邻两次采样合看有 4 道完整题干。第 2 题来自前一张/)).toBeTruthy()
  expect(screen.getByText('按题文位置合看的草稿')).toBeTruthy()
  expect(screen.getByText('上一帧可见的试题行')).toBeTruthy()
  expect(screen.getByText('本次看到的下一行')).toBeTruthy()
  expect(screen.queryByText('累计纸面文字，待核对')).toBeNull()
})
