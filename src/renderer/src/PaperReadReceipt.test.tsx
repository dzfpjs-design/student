import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { paperReceipt, PaperReadReceipt } from './PaperReadReceipt'
import type { DocumentPageRevision } from './types'

afterEach(cleanup)
const page: DocumentPageRevision = {
  child_id:'child', session_id:'session', revision_id:'revision', artifact_id:'formal-page', revision_index:1,
  previous_revision_id:null, created_at:'2026-11-30T11:00:07Z', extracted_text:'仅原页可见的文字',
  ocr_confidence:0.92, review_required:true, raw_image_transmitted:false, observation_counts_verified:true,
  change_summary:{similarity:1,added_lines:[],removed_lines:[],changed:false},
  paper_inventory:{located_questions:1,located_handwriting:0,partial_fragments:0,pending_work:0},
  suggested_work:{review_required:true,source_preview_ids:['adjacent-frame'],
    groups:[{number:3,line_count:2,conflict_count:1}]}
}
const read = (patch: Partial<DocumentPageRevision> = {}) => paperReceipt({...page,...patch},'session','child')

it('shows a book page independently of question segmentation, without exposing OCR anchors', () => {
  const textbook = { subject:'数学',title:'平行与垂直',topics:['平行与垂直','垂线','垂线'],anchors:['整页原文'] }
  const view=render(<PaperReadReceipt value={read({textbook,paper_inventory:null,suggested_work:undefined})!}/>)
  const saved=screen.getByLabelText('上次保存的纸面')
  expect(saved).toHaveTextContent('数学 · 平行与垂直')
  expect(saved).toHaveTextContent('垂线')
  expect(saved).not.toHaveTextContent(/整页原文|没分清|题号|对不上|垂线、垂线/)
  view.rerender(<PaperReadReceipt value={read({textbook})!}/>)
  expect(saved).toHaveTextContent('数学 · 平行与垂直')
  expect(saved).toHaveTextContent('分出 1 道题')
  expect(saved).toHaveTextContent('第 3 题')
  view.rerender(<PaperReadReceipt value={read({textbook,observation_counts_verified:false})!}/>)
  expect(saved).not.toHaveTextContent('平行与垂直')
})

it('distinguishes suggestions across frames from verified counts and never displays the original text or IDs', () => {
  const value = read()!
  expect(value).toMatchObject({verified:true,count:1,ink:0,rowCount:0})
  render(<PaperReadReceipt value={value}/>)
  const saved = screen.getByRole('region',{name:'上次保存的纸面'})
  expect(saved).toHaveTextContent('与相邻画面合看，作答可能对应第 3 题 2 行。有 1 行的符号或读数待核对，未判分')
  expect(saved).not.toHaveTextContent(/还没对上|手写作答对应到|adjacent-frame|formal-page|仅原页可见/)
})

it('does not show a suggestion outside the active scope or with invalid references or unverified source counts', () => {
  expect(read({session_id:'other'})).toBeNull()
  expect(read({child_id:'other'})).toBeNull()
  expect(read({observation_counts_verified:false})).not.toHaveProperty('suggestion')
  expect(read({paper_inventory:null})).not.toHaveProperty('suggestion')
  for (const source_preview_ids of [[],['formal-page'],['a','a'],['a','b','c','d','e','f','g','h']]) {
    expect(read({suggested_work:{...page.suggested_work!,source_preview_ids}})).not.toHaveProperty('suggestion')
  }
  render(<PaperReadReceipt value={read({suggested_work:undefined})!}/>)
  expect(screen.getByText(/还没对上手写作答/)).toBeVisible()
})
