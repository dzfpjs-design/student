import { useRef, useState } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { Printer } from 'lucide-react'
import { SubjectText } from './SubjectNotation'

type WorksheetItem = {
  item_id: string
  question: string
  level: string
  position: number
  worksheet_ref: string
  estimated_minutes?: number
  answer_lines?: number
}
type WorksheetProps = {
  title: string; subject: string; dayNumber: number; items: WorksheetItem[]
  timeBudget?: { lesson_minutes: number; teaching_minutes: number; planned_minutes: number } | null
}

const css = `
@page {
  size: A4 portrait; margin: 16mm 17mm 17mm;
  @bottom-center { content: "第 " counter(page) " / " counter(pages) " 页"; color: #444;
    font: 9pt "Microsoft YaHei","PingFang SC",sans-serif }
}
* { box-sizing: border-box }
html, body { margin: 0; background: white; color: black }
body { font: 12pt/1.65 "Microsoft YaHei","PingFang SC",sans-serif }
header { border-bottom: 1pt solid black; padding-bottom: 3mm; margin-bottom: 4mm }
h1 { font-size: 19pt; line-height: 1.35; margin: 0 0 2mm; overflow-wrap: anywhere }
.meta { display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 2mm 5mm; font-size: 10pt }
.fields { display: inline-flex; gap: 5mm; white-space: nowrap }
.blank { display: inline-block; width: 20mm; border-bottom: .6pt solid #555 }
table { width: 100%; border-collapse: collapse; table-layout: fixed; margin: 0 0 5mm }
thead { display: table-header-group; break-inside: avoid; break-after: avoid }
th, td { padding: 0; text-align: left; vertical-align: top }
th { padding: 1.5mm 0 .5mm }
.heading { display: flex; align-items: baseline; flex-wrap: wrap; gap: .5mm 3mm }
.number { font-size: 12pt }
.level, .duration { font-size: 10pt; font-weight: normal }
small { margin-left: auto; white-space: nowrap; font: 9pt/1.4 Consolas,"Courier New",monospace }
.question { font-weight: normal; font-size: 12pt; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere; margin: 0 0 .5mm }
tr, .short-item { break-inside: avoid }
.writing-line { height: 9mm; border-bottom: .45pt solid #aaa }
math { font-family: "Cambria Math",math }
.question math, .question math * { color: black !important; background: transparent !important }
@media screen { body { padding: 12mm 10mm; max-width: 196mm; margin: auto } }
`

function positiveInteger(value: number | undefined): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : 0
}

function writingLines(item: WorksheetItem): number {
  const provided = positiveInteger(item.answer_lines)
  const verticalMinimum = /列竖式|用竖式|作图|画出.{0,8}(图|图像|示意图|电路)/.test(item.question) ? 5 : 0
  if (provided) return Math.min(60, Math.max(provided, verticalMinimum))
  const levelMinimum = item.level === '提高题' ? 7 : item.level === '变式题' ? 4 : 2
  const processMinimum = /列竖式|用竖式|写出.{0,4}(过程|理由)|说明.{0,4}(理由|原因)|为什么|证明|解释|画出|作图/.test(item.question) ? 4 : 0
  return Math.min(24, Math.max(levelMinimum, processMinimum, verticalMinimum, positiveInteger(item.estimated_minutes)))
}

function WorksheetQuestion({ item }: { item: WorksheetItem }): React.JSX.Element {
  const lines = writingLines(item)
  const minutes = positiveInteger(item.estimated_minutes)
  // A repeated table header identifies continuation sheets for both the child and the document camera.
  // Bind the prompt and its first two lines, then allow long working areas to cross page boundaries.
  const firstLines = Math.min(lines, 2)
  const remainingLines = lines - firstLines
  const rows = Array.from({ length: Math.ceil(remainingLines / 2) }, (_, index) =>
    index === 0 && remainingLines % 2 ? 1 : 2)
  const guides = (count: number) => Array.from({ length: count }, (_, index) =>
    <div key={index} className="writing-line" aria-hidden="true"/>)
  return <table className={lines <= 4 ? 'short-item' : undefined} aria-label={'第 '+item.position+' 题'}>
    <thead><tr><th scope="col"><div className="heading">
      <strong className="number">第 {item.position} 题</strong><span className="level">{item.level}</span>
      {minutes > 0 && <span className="duration">约 {minutes} 分钟</span>}<small>{item.worksheet_ref}</small>
    </div></th></tr></thead>
    <tbody><tr><td><p className="question"><SubjectText text={item.question} print/></p>{guides(firstLines)}</td></tr>
      {rows.map((count, index) => <tr key={index}><td>{guides(count)}</td></tr>)}
    </tbody>
  </table>
}

export function buildCourseWorksheet(props: WorksheetProps): string {
  const allMinutesKnown = props.items.length > 0 && props.items.every(item => positiveInteger(item.estimated_minutes))
  const practiceMinutes = props.timeBudget?.planned_minutes ?? (allMinutesKnown
    ? props.items.reduce((sum, item) => sum + positiveInteger(item.estimated_minutes), 0) : 0)
  const content = renderToStaticMarkup(<html lang="zh-CN"><head><meta charSet="utf-8"/>
    <title>{props.title+' · 第'+props.dayNumber+'课'}</title><style>{css}</style></head><body>
    <header><h1>{props.title}</h1><div className="meta">
      <span>{props.subject} · 第 {props.dayNumber} 课 · 共 {props.items.length} 题</span>
      <span className="fields"><span>姓名 <i className="blank"/></span><span>日期 <i className="blank"/></span></span>
    </div>{props.timeBudget || practiceMinutes > 0 ? <div className="meta">
      <span>{props.timeBudget && <>课时 {props.timeBudget.lesson_minutes} 分钟 · 讲解约 {props.timeBudget.teaching_minutes} 分钟 · </>}
        练习约 {practiceMinutes} 分钟</span>
    </div> : null}</header>
    {[...props.items].sort((a,b)=>a.position-b.position).map(item=><WorksheetQuestion key={item.item_id} item={item}/>)}
    </body></html>)
  return '<!doctype html>'+content
}

export function CourseWorksheetPrint(props: WorksheetProps): React.JSX.Element | null {
  const identity = JSON.stringify([props.title,props.subject,props.dayNumber,props.timeBudget,props.items.map(i=>[i.item_id,i.question,i.level,i.position,i.worksheet_ref,i.answer_lines,i.estimated_minutes])])
  if (!props.items.length) return null
  return <WorksheetControls key={identity} {...props}/>
}

function WorksheetControls(props: WorksheetProps): React.JSX.Element {
  const [preview, setPreview] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState<'print' | 'pdf' | null>(null)
  const sending = useRef(false)

  async function send(action: 'print' | 'pdf') {
    if (sending.current) return
    const submit = window.desktop?.printMistakeBook
    if (!submit) {
      setMessage('请在桌面客户端中打印或保存 PDF。')
      return
    }
    sending.current = true
    setBusy(action)
    setMessage(action === 'print' ? '正在提交到系统默认打印机…' : '请选择 PDF 保存位置…')
    try {
      const html = preview || buildCourseWorksheet(props)
      const result = await submit({ action, html, title: (props.title+' 第'+props.dayNumber+'课').slice(0,100) })
      if (result.status === 'failed') setMessage(result.error)
      else setMessage({
        submitted: '练习单已提交到系统默认打印机的队列。',
        saved: '练习单 PDF 已保存。',
        cancelled: '已取消。',
        unconfirmed: '系统尚未确认收到打印任务，请先查看打印队列，再决定是否重打。'
      }[result.status])
    } catch {
      setMessage(action === 'print' ? '没有取得打印结果，请先检查系统打印队列。' : '没有取得保存结果，请检查所选文件夹。')
    } finally {
      sending.current = false
      setBusy(null)
    }
  }
  return <section className="course-worksheet-output" aria-label="打印本课分层练习">
    <div className="course-controls">
      <button type="button" className="course-primary course-print-output" disabled={!!busy}
        title="将本课练习单发送到系统默认打印机"
        onClick={event => { if (event.detail <= 1) void send('print') }}>
        <Printer size={18} aria-hidden="true"/>{busy === 'print' ? '正在打印…' : '打印输出'}
      </button>
      <button type="button" disabled={!!busy} aria-expanded={!!preview}
        onClick={() => setPreview(preview ? '' : buildCourseWorksheet(props))}>{preview ? '收起预览' : '打印预览'}</button>
      <button type="button" disabled={!!busy} onClick={() => void send('pdf')}>保存 PDF</button>
    </div>
    {preview && <iframe title="A4 分层练习单预览" sandbox="" srcDoc={preview} style={{width:'100%',height:'min(55vh,32rem)',background:'white'}}/>}
    {message&&<p role="status">{message}</p>}
  </section>
}
