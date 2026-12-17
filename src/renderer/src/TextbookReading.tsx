import type { DocumentOcrPreview, ReportTextbook, TextbookContent, TextbookObservation } from './types'

type Topic = Pick<TextbookContent, 'subject' | 'title' | 'topics'>
export type DailyTextbook = TextbookObservation & { source: 'formal' | 'preview' }

// Leave raw OCR anchors in the underlying record, not in each collapsed row.
export function readableTopic(value?: Topic | null): Topic | null {
  if (!value || typeof value.title !== 'string' || !value.title.trim() ||
      typeof value.subject !== 'string' || !Array.isArray(value.topics)) return null
  const title = value.title.trim()
  const topics = value.topics.filter(t => typeof t === 'string').map(t => t.trim()).filter(t => t && t !== title)
  return { title, subject: value.subject.trim(), topics: Array.from(new Set(topics)) }
}

export function TextbookReading({ book }: { book: Topic }) {
  return <span className="textbook-reading">
    <strong>{book.subject ? book.subject + ' · ' : ''}{book.title}</strong>
    {book.topics.length > 0 && <span>{book.topics.join('、')}</span>}
  </span>
}

export function previewDescription(item: DocumentOcrPreview) {
  if (item.history_reason) return {
    label: item.history_reason === 'fixed_flicker' ? '局部闪动 · 高清复读' : '画面变化 · 历史读值',
    topics: ''
  }
  const book = readableTopic(item.textbook)
  const exercises = item.question_count ? `${item.question_count} 个题目候选` : ''
  return {
    label: book ? ['课本预览', book.subject, book.title, exercises].filter(Boolean).join(' · ')
      : exercises || (item.text.trim() ? '纸面文字待核对' : '文字未读清'),
    topics: book?.topics.join('、') || ''
  }
}

const time = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hour12: false })

function visibleTime(ms: number) {
  if (!Number.isFinite(ms) || ms <= 0) return '暂缺可见时长'
  if (ms < 1000) return '可见不足 1 秒'
  const seconds = Math.round(ms / 1000)
  const minutes = Math.floor(seconds / 60)
  return '估计可见 ' + (minutes ? minutes + ' 分钟' : '') + (seconds % 60 ? (minutes ? ' ' : '') + seconds % 60 + ' 秒' : '')
}

export function DailyTextbooks({ entries }: { entries: (DailyTextbook | ReportTextbook)[] }) {
  return <section aria-label="课本内容" className="daily-textbooks">
    <h4>课本内容</h4>
    <ul>{entries.map((entry, index) => {
      const date = 'report_date' in entry && /^\d{4}-\d{2}-\d{2}$/.test(entry.report_date ?? '') ? entry.report_date : null
      return <li key={entry.observed_at + '-' + index}>
        <TextbookReading book={entry}/>
        <span>{date && <><time dateTime={date}>{date}</time> · </>}
          {entry.source === 'repeated_topic' ? '多帧主题 · 整页待核对，未计时' : <>
          <time dateTime={entry.observed_at}>{time.format(Date.parse(entry.observed_at))}</time>
          {entry.source === 'preview' ? ` · ${entry.observations} 次预览 · 待核对，未计时`
            : ` · 整页记录 · ${visibleTime(entry.estimated_visible_ms)}${entry.review_required ? ' · 待核对' : ''}`}
          </>}
        </span>
      </li>
    })}</ul>
    <small>高拍仪只记录纸面出现的内容。是否读过、读了多久、掌握到哪一步，还需结合作答核实。</small>
  </section>
}

// Match textbook_content.is_category_summary. A topic-only snapshot may not
// show an OCR excerpt, even if an old or malformed snapshot calls it a title.
const categories: [string, string[], RegExp][] = [
  ['语文', ['字词与阅读', '字词', '阅读理解'], /^(拼音|加点字?|词语|字音|字形|组词|选字|形近字|生字|近义词|反义词|课文|阅读理解|自然段|修辞|中心思想|句意|联系上下文)$/],
  ['数学', ['多位数与近似数', '近似数', '数位与计数单位'], /^(四舍五入|近似数|数位|数级|计数单位|万位|亿位|多位数|[一二三四五六七八九十]位数|万级|亿级)$/],
  ['数学', ['四则运算'], /^(加法|乘法|除法|减法|乘数|因数|被除数|除数|余数|运算律|交换律|结合律|分配律)$/],
  ['数学', ['图形与测量'], /^(三角形|四边形|长方形|正方形|面积|周长|垂直|平行线|量角器|锐角|钝角|直角|射线)$/],
  ['英语', ['英语语法'], /^(一般现在时|一般过去时|现在进行时|过去分词|动词原形|第三人称单数|不定式|现在完成时|情态动词|人称代词)$/],
  ['物理', ['电路'], /^(电路|电源|电压|电流|电阻|欧姆定律|串联|并联)$/],
  ['化学', ['化学反应'], /^(化学反应|化学方程式|质量守恒|化合价|反应物|生成物|配平|氧化反应)$/],
  ['生物', ['细胞'], /^(细胞核|细胞质|细胞膜|细胞壁|液泡|叶绿体|线粒体)$/],
  ['地理', ['地球与经纬网'], /^(经线|纬线|经度|纬度|经纬网|地球自转|地球公转|赤道|本初子午线)$/]
]

export function ReportTextbooks({ entries }: { entries?: ReportTextbook[] }) {
  if (!Array.isArray(entries)) return null
  const books = entries.flatMap(entry => {
    const book = readableTopic(entry)
    if (!book || typeof entry.observed_at !== 'string' || !Number.isFinite(Date.parse(entry.observed_at))
        || !Number.isSafeInteger(entry.observations) || entry.observations < 1) return []
    if (entry.source === 'repeated_topic') {
      const { subject, title, topics } = entry
      if (entry.observations < 3 || topics.length < 2 || topics.length > 6 || new Set(topics).size !== topics.length ||
          !categories.some(([name, labels, term]) => name === subject && labels.includes(title)
            && topics.every(t => typeof t === 'string' && term.test(t)))) return []
    } else if (entry.source !== 'formal') return []
    return [{ ...entry, ...book }]
  })
  return books.length ? <DailyTextbooks entries={books}/> : null
}

export function dailyTextbookRows(entries?: DailyTextbook[]): DailyTextbook[] {
  if (!Array.isArray(entries)) return []
  return entries.flatMap(entry => {
    const book = readableTopic(entry)
    if (!book || !['formal', 'preview'].includes(entry.source) || typeof entry.observed_at !== 'string'
        || !Number.isFinite(Date.parse(entry.observed_at))
        || !Number.isSafeInteger(entry.observations) || entry.observations < (entry.source === 'preview' ? 2 : 1)) return []
    return [{ ...entry, ...book }]
  })
}
