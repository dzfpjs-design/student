import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { validateMistakePrintRequest } from '../../main/mistake-book-print'
import { buildCourseWorksheet, CourseWorksheetPrint } from './CourseWorksheetPrint'
import { SubjectText } from './SubjectNotation'

const items = [
  { position: 2, item_id: 'b', worksheet_ref: 'XZ-BBBBBBBB', level: '变式题', question: String.raw`配平 \(\ce{H2 + O2 -> H2O}\) 并标注 \(\ce{SO4^2-}\)。` },
  { position: 1, item_id: 'a', worksheet_ref: 'XZ-AAAAAAAA', level: '基础题', question: String.raw`写出 \(v=\frac{s}{t}\) 的单位。` },
  { position: 3, item_id: 'c', worksheet_ref: 'XZ-CCCCCCCC', level: '提高题', question: String.raw`解释 $\vec{F}$ 与质量的关系。` },
]
const props = {title:'复习课 <img>', subject:'综合',dayNumber:2,items}

afterEach(cleanup)

describe('course paper and blackboard notation',()=>{
  it('produces a standalone native-printable worksheet with MathML, stable item order and working space',()=>{
    const html=buildCourseWorksheet(props)
    expect(()=>validateMistakePrintRequest({html,title:'复习课',action:'pdf'})).not.toThrow()
    const page=new DOMParser().parseFromString(html,'text/html')
    expect([...page.querySelectorAll('small')].map(n=>n.textContent)).toEqual(['XZ-AAAAAAAA','XZ-BBBBBBBB','XZ-CCCCCCCC'])
    expect(page.querySelector('mfrac')).not.toBeNull()
    expect(page.querySelectorAll('math')).toHaveLength(4)
    expect([...page.querySelectorAll('table')].map(table=>table.querySelectorAll('.writing-line').length)).toEqual([2,4,7])
    expect(html).not.toContain('gradient(')
    expect(page.querySelector('img,script,.formula-unparsed')).toBeNull()
  })
  it('respects working-space estimates and keeps the prompt with the first writing lines',()=>{
    const html = buildCourseWorksheet({...props,items:[
      {...items[0],position:1,answer_lines:32,estimated_minutes:12},
      {...items[1],position:2,question:'写出计算过程。'},
      {...items[2],position:3,estimated_minutes:10},
      {...items[1],position:4,answer_lines:2,question:'用竖式计算 624 ÷ 26。'},
    ]})
    const page = new DOMParser().parseFromString(html,'text/html')
    const tables = [...page.querySelectorAll('table')]
    expect(tables.map(t=>t.querySelectorAll('.writing-line').length)).toEqual([32,4,10,5])
    expect(tables[0].querySelector('thead')?.textContent).toContain('约 12 分钟')
    expect(tables[0].querySelector('tbody tr')?.querySelectorAll('.writing-line')).toHaveLength(2)
    expect(tables[0].querySelector('tbody tr .question')).not.toBeNull()
    expect(tables[0].querySelector('thead small')?.textContent).toBe(items[0].worksheet_ref)
    expect(html).not.toMatch(/gradient\(|<svg/i)
  })
  it('renders mixed text, chemistry and inequalities without rendering author-supplied HTML',()=>{
    const {container}=render(<SubjectText text={String.raw`反应 \(\ce{2H2 + O2 -> 2H2O}\)，比较 $a<b$。<script>内容</script>`}/>)
    expect(container.querySelectorAll('math')).toHaveLength(2)
    expect(container.querySelector('script,.katex-error,.formula-unparsed')).toBeNull()
    expect(container.textContent).toContain('<script>')
  })
  it('offers direct native printing without opening preview and prints the same A4 document when preview is open',async()=>{
    const print=vi.fn().mockResolvedValue({status:'submitted'})
    vi.stubGlobal('desktop',{printMistakeBook:print})
    try {
      const {rerender} = render(<CourseWorksheetPrint {...props}/>)
      expect(screen.queryByTitle('A4 分层练习单预览')).toBeNull()
      fireEvent.click(screen.getByRole('button', {name:'打印输出'}))
      await waitFor(()=>expect(screen.getByRole('status').textContent).toContain('提交'))
      expect(print).toHaveBeenCalledTimes(1)
      expect(print.mock.calls[0][0]).toMatchObject({action:'print', html:buildCourseWorksheet(props)})
      fireEvent.click(screen.getByRole('button', {name:'打印预览'}))
      expect(print.mock.calls[0][0].html).toBe(screen.getByTitle('A4 分层练习单预览').getAttribute('srcdoc'))
      expect(print).toHaveBeenCalledTimes(1)
      fireEvent.click(screen.getByRole('button', {name:'打印输出'}))
      await waitFor(()=>expect(screen.getByRole('status').textContent).toContain('队列'))
      expect(print.mock.calls[1][0]).toEqual(print.mock.calls[0][0])
      rerender(<CourseWorksheetPrint {...props} title="新课程" items={[items[0]]}/>)
      expect(screen.queryByTitle('A4 分层练习单预览')).toBeNull()
      fireEvent.click(screen.getByRole('button', {name:'打印输出'}))
      await waitFor(()=>expect(screen.getByRole('status').textContent).toContain('队列'))
      expect(print.mock.calls[2][0].title).toContain('新课程')
      expect(print.mock.calls[2][0].html).not.toContain('XZ-AAAAAAAA')
    } finally {vi.unstubAllGlobals()}
  })
  it('guards against repeat dispatch and leaves an uncertain job for the user to check',async()=>{
    let finish!: (result:{status:'unconfirmed'}) => void
    const print=vi.fn(() => new Promise<{status:'unconfirmed'}>(resolve=>{finish=resolve}))
    vi.stubGlobal('desktop',{printMistakeBook:print})
    try {
      render(<CourseWorksheetPrint {...props}/>)
      const button=screen.getByRole('button',{name:'打印输出'})
      fireEvent.click(button,{detail:1})
      expect(button).toBeDisabled()
      fireEvent.click(button,{detail:2})
      finish({status:'unconfirmed'})
      await screen.findByText('系统尚未确认收到打印任务，请先查看打印队列，再决定是否重打。')
      expect(button).toBeEnabled()
      fireEvent.click(button,{detail:2})
      expect(print).toHaveBeenCalledTimes(1)
    } finally {vi.unstubAllGlobals()}
  })
  it('keeps preview available in a browser and reports the missing desktop print bridge',()=>{
    vi.stubGlobal('desktop',undefined)
    try {
      render(<CourseWorksheetPrint {...props}/>)
      fireEvent.click(screen.getByRole('button',{name:'打印输出'}))
      expect(screen.getByRole('status')).toHaveTextContent('请在桌面客户端中打印')
      fireEvent.click(screen.getByRole('button',{name:'打印预览'}))
      expect(screen.getByTitle('A4 分层练习单预览')).toBeInTheDocument()
    } finally {vi.unstubAllGlobals()}
  })
})
