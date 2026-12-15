type Mark = { kind: 'segment' | 'partition' | 'curve'; origin: 'possible_added' | 'uncertain' }
type Figure = {
  figure_label: string
  question_number: number | null
  printed_conditions: string[]
  marks: Mark[]
  visibility: 'readable' | 'partial' | 'unreadable'
  status: 'needs_review'
}

const kinds = { segment: '线段', partition: '分割线', curve: '曲线' }
const visibility = { readable: '图形可见', partial: '只看清一部分', unreadable: '图形看不清，请对照原卷' }

function exact(value: unknown, keys: string[]): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key))
}

function validFigure(value: unknown): value is Figure {
  if (!exact(value, ['figure_label','question_number','printed_conditions','marks','visibility','status'])) return false
  const { figure_label: label, question_number: number, printed_conditions: conditions, marks } = value
  return value.status === 'needs_review' && typeof label === 'string' && /^图\d{1,3}(-\d{1,3})?$/.test(label)
    && (number === null || (typeof number === 'number' && Number.isSafeInteger(number) && number > 0))
    && typeof value.visibility === 'string' && Object.hasOwn(visibility, value.visibility)
    && Array.isArray(conditions) && conditions.length <= 6 && conditions.every(text =>
      typeof text === 'string' && text.trim() && text.length <= 100 && !/[\r\n？?]|多少|怎样|答案|应该|分成|剪成/.test(text))
    && Array.isArray(marks) && marks.length <= 12 && marks.every(mark =>
      exact(mark, ['kind','origin']) && typeof mark.kind === 'string' && Object.hasOwn(kinds, mark.kind)
      && ((mark.origin === 'possible_added' && value.visibility === 'readable') || mark.origin === 'uncertain'))
    && (value.visibility !== 'unreadable' || (!conditions.length && !marks.length && number === null))
}

function describe(marks: Mark[], origin: Mark['origin']) {
  const labels = (Object.keys(kinds) as Mark['kind'][]).flatMap(kind => {
    const count = marks.filter(mark => mark.origin === origin && mark.kind === kind).length
    return count ? [count + ' 条' + kinds[kind]] : []
  })
  return labels.length ? <span>{origin === 'possible_added' ? '可能后添' : '来源待核对'} · {labels.join('、')}</span> : null
}

// Shared by paper history and live review. Never infer answers or authorship from marks.
export function validGeometry(geometry: unknown): geometry is Figure[] {
  if (!Array.isArray(geometry) || !geometry.length || geometry.length > 3 || !geometry.every(validFigure)
    || new Set(geometry.map(figure => figure.figure_label)).size !== geometry.length) return false
  return true
}

export function GeometryReview({ geometry }: { geometry: unknown }) {
  if (!validGeometry(geometry)) return null
  return <span className="geometry-review" role="group" aria-label="图面线索待核对">
    {geometry.map(figure => <span className="geometry-review-figure" key={figure.figure_label}>
      <strong>{figure.figure_label} · {visibility[figure.visibility]}</strong>
      {figure.question_number !== null && <span>印刷题号 {figure.question_number}</span>}
      {!!figure.printed_conditions.length && <span>题干条件 · {figure.printed_conditions.join('、')}</span>}
      {describe(figure.marks, 'possible_added')}
      {describe(figure.marks, 'uncertain')}
    </span>)}
    <small>图面线索待核对。无法判断谁画了线，不评分，也不更新掌握情况。</small>
  </span>
}
