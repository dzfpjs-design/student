import { expect, it } from 'vitest'
import { repeatedSparsePreview } from './documentPreviewFeedback'
import type { DocumentOcrPreview } from './types'
import type { PaperReading } from './documentCameraExposure'

const now = Date.parse('2026-01-03T08:00:00Z')
const readings = Array.from({length:3}, (_,i) => ({
  created_at:new Date(now-i*20000).toISOString(), preview_id:String(i), generation:4,
  text:'文 A', question_count:0, page_draft:{page_token:'page',reason:'insufficient_anchors'}
})) as DocumentOcrPreview[]
const hint = (items:DocumentOcrPreview[], light:PaperReading['paper_light']='balanced') =>
  repeatedSparsePreview(items,'page',4,{paper_light:light,paper_sharpness:55} as PaperReading,now)

it('does not claim poor light, missing paper or a saved question from sparse readings',()=>{
  expect(hint(readings)).toContain('题号')
  expect(hint(readings)).not.toMatch(/补光|反光|没有纸|保存/)
  expect(hint(readings,'dim')).toContain('补光')
  expect(hint(readings,'clipped')).toContain('反光')
})
it('clears on another page, generation, read type, stale or duplicated receipt, or recovered content',()=>{
  expect(repeatedSparsePreview(readings,'next',4,undefined,now)).toBeNull()
  expect(repeatedSparsePreview(readings,'page',4,undefined,now+91000)).toBeNull()
  expect(hint(readings.slice(0,2))).toBeNull()
  for(const changed of [{generation:2},{question_count:1},{page_draft:null},{preview_id:'1'},
    {textbook:{subject:'语文',title:'古诗二首',topics:[],anchors:[]}},
    {text:'这是一段已经能读出完整内容的较长文字。'},{inspection_turn_id:'turn'},{history_reason:'interrupted' as const}]){
    expect(hint([{...readings[0],...changed},...readings.slice(1)])).toBeNull()
  }
})
