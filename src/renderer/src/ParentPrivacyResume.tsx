import { useEffect, useRef, useState } from 'react'
import { localApi } from './api'
import { privacyStopKey } from './deviceCommandReceipt'
import { parentDraftAuthorityVersion } from './parentDraftAuthority'
import type { DailySession } from './types'

export type PrivacyTarget = { sessionId: string; childId: string }
type Stop = { session: DailySession; marker: string | null }

export function ParentPrivacyResume({ target, name, onReleased }: {
  target: PrivacyTarget; name: string; onReleased?: () => void
}): React.JSX.Element | null {
  const { sessionId, childId } = target
  const ticket = useRef(0)
  const [refresh, setRefresh] = useState(0)
  const [stop, setStop] = useState<Stop>()
  const [phase, setPhase] = useState<'read' | 'ready' | 'saving' | 'failed' | 'saved'>('read')
  const key = privacyStopKey(sessionId)

  useEffect(() => {
    const attempt = ++ticket.current, authority = parentDraftAuthorityVersion()
    const current = () => ticket.current === attempt && authority === parentDraftAuthorityVersion()
    const changed = () => { ticket.current++; setPhase('failed') }
    const storage = (event: StorageEvent) => { if (event.key === null || event.key === key) changed() }
    window.addEventListener('hsc-privacy-pause', changed)
    window.addEventListener('storage', storage)
    setPhase('read')
    setStop(undefined)
    void localApi.sessionWorkspace(sessionId).then(({ session }) => {
      if (!current() || session.status !== 'active') return
      if (session.session_id !== sessionId || session.child_id !== childId) throw Error()
      const marker = localStorage.getItem(key)
      if (session.full_privacy_paused || marker !== null) {
        setStop({ session, marker })
        setPhase('ready')
      }
    }).catch(() => { if (current()) setPhase('failed') })
    return () => {
      ticket.current++
      window.removeEventListener('hsc-privacy-pause', changed)
      window.removeEventListener('storage', storage)
    }
  }, [sessionId, childId, key, refresh])

  const release = async () => {
    if (!stop || phase !== 'ready') return
    const attempt = ++ticket.current, authority = parentDraftAuthorityVersion()
    const current = () => ticket.current === attempt && authority === parentDraftAuthorityVersion()
    setPhase('saving')
    try {
      if (localStorage.getItem(key) !== stop.marker) throw Error()
      const receipt = await localApi.resumeParentPrivacy(stop.session)
      if (!current()) return
      if (receipt.session_id !== sessionId || receipt.child_id !== childId || receipt.observation_status !== 'enabled'
        || receipt.full_privacy_paused || receipt.observation_generation !== stop.session.observation_generation
        || receipt.observation_revision !== stop.session.observation_revision + 2) throw Error()
      const { session } = await localApi.sessionWorkspace(sessionId)
      if (!current()) return
      if (session.session_id !== sessionId || session.child_id !== childId || session.status !== 'active'
        || session.observation_status !== 'enabled' || session.full_privacy_paused
        || session.observation_generation !== receipt.observation_generation
        || session.observation_revision !== receipt.observation_revision || localStorage.getItem(key) !== stop.marker) throw Error()
      localStorage.removeItem(key)
      if (localStorage.getItem(key) !== null) throw Error()
      setPhase('saved')
      onReleased?.()
    } catch {
      if (current()) setPhase('failed')
    }
  }
  if (phase === 'read') return null
  return <section className="parent-panel" aria-label="本次学习的隐私暂停">
    <h2>{name}的隐私设置</h2>
    {phase === 'saved' ? <p role="status">全局暂停已解除。返回学习后沿用原来的语音模式和高拍仪设置。</p>
      : phase === 'failed' ? <>
        <p role="alert">未能核对当前暂停状态，请重新读取后再决定。</p>
        <button className="secondary-button" onClick={() => setRefresh(n => n + 1)}>重新读取隐私状态</button>
      </> : <>
        <p>已停止全部监听。解除后，返回学习时沿用原来的按键说话或免按设置。单独暂停的高拍仪仍会暂停，人像摄像头保持关闭。</p>
        <button className="primary-button" onClick={() => void release()} disabled={phase === 'saving'}>
          {phase === 'saving' ? '正在核对恢复结果' : '解除本次隐私暂停'}
        </button>
      </>}
  </section>
}
