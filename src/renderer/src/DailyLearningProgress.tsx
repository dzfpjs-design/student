import type { DailyReport, LearningState } from './types'

export function DailyLearningProgress({ items, detail }: {
  items?: DailyReport['summary']['learner_progress']
  detail?: DailyReport['learner_progress_detail']
}): React.JSX.Element | null {
  if (!Array.isArray(items) || !items.length) return null
  return <section aria-label="本次作答与下次教学">
    <h4>本次作答与下次教学</h4>
    <ul>{(detail ?? items).map((item, index) => <li key={index}>
      <b>{item.subject}{item.topic ? ` · ${item.topic}` : ''}{'skill_count' in item && (item.skill_count ?? 0) > 1 && `（${item.skill_count} 个学习点各有以下记录）`}</b>
      <p>{item.observation}</p>
      {item.change && <p>学习变化　{item.change}</p>}
      <p>下次小知会怎么教　{item.next_step}</p>
      {'probe' in item && typeof item.probe === 'string' && item.probe && item.probe !== item.next_step && <p>从这一步开始　{item.probe}</p>}
      {item.parent_action && <p>家长可以这样做　{item.parent_action}</p>}
    </li>)}</ul>
  </section>
}

const studyDate = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: 'numeric', day: 'numeric'
})

export function LongitudinalLearningProgress({ items }: { items: NonNullable<LearningState['learning_progress']> }): React.JSX.Element {
  const bySubject = new Map<string, typeof items>()
  for (const item of items) {
    const group = bySubject.get(item.subject)
    if (group) group.push(item)
    else bySubject.set(item.subject, [item])
  }
  return <section aria-label="跨次学习与复测">
    <h3>跨次学习与复测</h3>
    {!items.length && <p>还没有可以核对的学习过程或作答记录。</p>}
    {Array.from(bySubject, ([subject, skills], index) =>
      <details key={subject} open={index === 0}>
        <summary>{subject} · {skills.length} 个学习点</summary>
        <ul>{skills.map((skill, i) => <li key={i}>
          <strong>{skill.topic}</strong>
          <p>{skill.observation}</p>
          {skill.change && <p>学习变化　{skill.change}</p>}
          <small>最近记录 {studyDate.format(new Date(skill.last_at))} · 共 {skill.recorded_days} 天
            {skill.distinct_tasks > 0 && ` · ${skill.distinct_tasks} 道不同任务，其中 ${skill.independent_tasks} 道曾独立答对`}</small>
          <p>{skill.delayed_check_observed ? '隔后换题已独立答对' : '隔后保持待核对'} · {skill.transfer_observed ? '已有独立迁移证据' : '换情境迁移待核对'}</p>
          <p>下次小知会怎么教　{skill.next_step}</p>
          {skill.probe && skill.probe !== skill.next_step && <p>从这一步开始　{skill.probe}</p>}
          {skill.parent_action && <p>家长可以这样做　{skill.parent_action}</p>}
          {skill.next_review_at && <small>安排复测　{studyDate.format(new Date(skill.next_review_at))}</small>}
        </li>)}</ul>
      </details>)}
  </section>
}
