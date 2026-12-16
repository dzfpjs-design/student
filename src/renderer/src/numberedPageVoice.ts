import type { QwenRealtimeInputCapture } from './qwenRealtimeVoice'

// This only reserves an admitted manual utterance for the host. It cannot
// choose a revision or an exercise. The server rechecks the original ASR,
// child, session, current answer owner and frozen-document proof.
const digits = '[0-9零〇一二两三四五六七八九十百]+'
const locator = new RegExp('^(?:小知)?(?:能不能|可以|能)?(?:请)?(?:帮我|给我|帮忙)?'
  + '(?:讲解|讲讲|讲|读读|读|念|看看|看|教我|说说)?(?:一下|一讲|一遍|下)?'
  + '(?:这张|这份|这页|这本|这道)?(?:试卷|卷子|作业|练习册|纸|书|题目)?(?:上的|上|里的|的)?'
  + `(?:第${digits}(?:道|个)?题|例(?:题)?${digits})(?:的)?`
  + `(?:第${digits}(?:小题|小问|问)|(?:第)?\\(${digits}\\)(?:小题|小问|问)?)?`
  + '(?:怎么做|怎么解|怎么算|怎么写|怎么讲|怎么想|是什么意思|我不会做|我不会|我没看懂|讲一下|讲讲)?'
  + '(?:吧|吗|呢|可以吗)?$')

export type OralPagePrompt = { session: string; child: string; phase: string; revision?: string; at: number; awaitingGoal?: boolean; awaitingConditions?: boolean }

// Keep the admission rule aligned with document_voice_question._EXPLICIT_GOAL.
const explicitGoal = /^(?:(?:题目|问题|这道题)?(?:要?求出?|是求|问(?:的是|的)?)(?:平均)?(?:速度|路程|时间|周长|面积|体积|长度|角度|总价|单价|数量)|(?:平均)?每(?:小时|分钟|秒|人|份|盒|箱|辆|本)(?:能|要)?(?:走|跑|行驶|装|分到|有|用|花)?多少(?:米|千米|公里|个|本|元|支|克|千克))[。!?]?$/u

const measurement = /(?:\d+(?:[./]\d+)?|[零〇一二三四五六七八九十百千万两]+)\s*(?:[千厘分毫]?米|公里|小时|分钟|秒|[平立]方[千厘分毫]?米|[千毫]?[克升]|元|角钱|棵|辆|箱|袋|本|支|个|人|张|份|倍)/gu
const singleStem = new RegExp('(?:走|跑|行驶|骑|用|花|买|卖|装|有|长|宽|高|底|半径|直径|单价|路程|时间)(?:了|是|为|有)?\\s*' + measurement.source + '[。.!]?$', 'u')

function spokenStem(text: string, capture: QwenRealtimeInputCapture, phase?: string, prompt?: OralPagePrompt | null) {
  const ref = capture.reference.question_reference
  if (!prompt || capture.sessionId !== prompt.session || capture.reference.child_id !== prompt.child
      || phase !== prompt.phase || capture.capturedAt < prompt.at || capture.capturedAt - prompt.at > 120_000
      || (ref?.kind === 'document' ? ref.binding.revision_id : undefined) !== prompt.revision) return false
  const words = text.normalize('NFKC').trim()
  if (/^(?:小知[,， ]*)?(?:为什么|为啥|能不能|你能|还有多久)|计时|提醒我|休息一下/u.test(words)) return false
  if (words.length < 2 || words.length > 1750 || /换题|换[一了张]*[页题纸卷]|翻页|下一题|上一题|重新拍|取消|打开|关闭|停止|暂停|不讲|换个问题|另一[道个]题|不是第/u.test(words)) return false
  if (/说错|念错|读错|更正|改成|不是\s*[0-9零〇一二两三四五六七八九十百千万]/u.test(words)) return prompt.awaitingGoal === true || prompt.awaitingConditions === true
  if (explicitGoal.test(words)) return true
  const goal = /(?:^|[，,。:：\s]|(?<=[米克升里时钟秒元]))(?:请|试|是|要)?求(?:出|一求)?[^。!?]{1,30}[。!?]?$|多少|几(?:个|分|米|厘米|倍|棵|元)|(?:除以?|乘以?|加|减)(?:什么|几|哪个|谁)|怎么算|怎么做/u.test(words)
  if (prompt.awaitingGoal && (goal || /^(?:平均)?(?:速度|路程|时间|周长|面积|体积|长度|角度|总价|单价|数量)[。!?]?$/u.test(words))) return true
  const measured = words.match(measurement)
  if ((prompt.awaitingConditions || prompt.awaitingGoal || singleStem.test(words)) && measured?.length === 1 && words.length <= 64
      && words.replace(/[。.!]$/u, '').endsWith(measured[0])
      && !/[?？]|吗|呢|怎么|为什么|告诉我|答案|提醒|计时|倒计|休息|打开|阅读|现在是/u.test(words)) return true
  if (measured && measured.length >= 2 && (prompt.awaitingConditions || words.length >= 6)) return true
  if (words.length < 6) return false
  const quantitative = (words.match(/[\d零〇一二两三四五六七八九十百千万]+(?:\.\d+)?/gu)?.length ?? 0) >= 2
  return /^(?:题干|题目|题上|题中|题里|这道题|已知|原题)/u.test(words)
    || (goal || /\?$|为什么/u.test(words))
      && (quantitative || /第.+?问|文中|下面|如下|图中|求出|老师说/u.test(words))
}

export function numberedPageVoiceRequest(text: string, capture: QwenRealtimeInputCapture, phase?: string, prompt?: OralPagePrompt | null): boolean {
  const ref = capture.reference
  return capture.source === 'accepted_onset' && !capture.carryoverConfirmationId
    && (!ref.question_reference || ref.question_reference.kind === 'document') && !ref.mistake_learning
    && !ref.activity_reference && !ref.task_choice_reference && !ref.pending_evaluation_turn_id
    && !ref.local_recovery_only && (locator.test(text.normalize('NFKC').replace(/[\s,。.!?、]/gu, ''))
      || spokenStem(text, capture, phase, prompt))
}
