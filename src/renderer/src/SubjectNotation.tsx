import katex from 'katex'
import 'katex/contrib/mhchem'
import 'katex/dist/katex.min.css'

type NotationProps = { latex: string; print?: boolean; display?: boolean; label?: string }

export function SubjectFormula({ latex, print = false, display = false, label }: NotationProps): React.JSX.Element {
  try {
    // Standalone A4 documents use Chromium's native MathML without fetching fonts.
    const html = katex.renderToString(latex, {
      displayMode: display, output: print ? 'mathml' : 'htmlAndMathml',
      throwOnError: true, trust: false, strict: 'ignore', maxExpand: 300, maxSize: 15,
    })
    return <span className="subject-formula" aria-label={label} dangerouslySetInnerHTML={{ __html: html }} />
  } catch {
    return <span className="formula-unparsed" title="该公式暂未排版">{latex}</span>
  }
}

export function SubjectText({ text, print = false }: { text: string; print?: boolean }): React.JSX.Element {
  const parts: React.ReactNode[] = []
  const expressions = /\\\((.+?)\\\)|\\\[([\s\S]+?)\\\]|\$\$([\s\S]+?)\$\$|\$([^$\n]+?)\$/g
  let end = 0
  for (const match of text.matchAll(expressions)) {
    const start = match.index!
    parts.push(text.slice(end, start))
    parts.push(<SubjectFormula key={start} latex={match[1] ?? match[2] ?? match[3] ?? match[4]}
      display={Boolean(match[2] || match[3])} print={print}/>)
    end = start + match[0].length
  }
  parts.push(text.slice(end))
  return <>{parts}</>
}
