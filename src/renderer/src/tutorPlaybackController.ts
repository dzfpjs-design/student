import { ApiError, localApi } from './api'
import type { CompanionSpeechOptions, CompanionSpeechResult } from './companionVoice'
import type { TutorBlackboardPresentation, TutorPlaybackCheckpoint } from './types'

type Operation = 'begin' | 'control' | 'segment'
type Command = 'pause' | 'resume' | 'previous' | 'restart' | 'cancel'
type Speech = (text: string, session: string, result: (value: CompanionSpeechResult) => void,
  started: () => void, options: CompanionSpeechOptions) => void
type Pending = { childId: string; sessionId: string; operation: Operation; values: Record<string, unknown> }

// Only a definitive rejection from the local playback service retires a write.
// Lost responses and timeouts must keep their original idempotency key.
function rejectedReceipt(error: unknown): boolean {
  if (!(error instanceof ApiError) || error.retryable === true || !error.code) return false
  if (error.status === 404) return error.code === 'TUTOR_PLAYBACK_NOT_FOUND'
  return error.status === 409 && ([
    'STALE_GENERATION', 'SOURCE_INVALIDATED', 'SOURCE_VERSION_CONFLICT', 'REVISION_CONFLICT',
    'ACTIVE_PLAYBACK_EXISTS', 'SEGMENT_ORDER', 'NOT_PLAYING', 'TERMINAL_PLAYBACK', 'PLAYBACK_FINISHED',
    'SOURCE_PRESENTATION_UNAVAILABLE', 'SOURCE_UNAVAILABLE', 'PRESENTATION_PREFIX_CONFLICT',
  ].includes(error.code) || error.code.startsWith('INVALID_PRESENTATION'))
}

export function clearTutorPlaybackLocalState(childId: string): void {
  const prefix = `hsc-tutor-playback-pending-v1:${encodeURIComponent(childId)}:`
  for (const key of Object.keys(localStorage)) if (key.startsWith(prefix)) localStorage.removeItem(key)
  window.dispatchEvent(new CustomEvent('hsc-tutor-playback-forget', { detail: { childId } }))
}

/** One runtime owner; saved delivery is not evidence of understanding. */
export class TutorPlaybackController {
  private checkpoint: TutorPlaybackCheckpoint | null = null
  private queue: Promise<unknown> = Promise.resolve()
  private lookup?: AbortController
  private lease = 0
  private cancelling = false
  private disposed = false
  private textOnlyDisplay: { playbackId: string; index: number } | null = null
  private policy: CompanionSpeechOptions = { localOnly: true }
  private localNarrationActive = false
  private readonly key: string

  constructor(private readonly sessionId: string, private readonly childId: string, private readonly ports: {
    speak: Speech; cancel: () => void; allowed: () => boolean;
    localNarration?: (active: boolean) => void;
    display: (state: TutorPlaybackCheckpoint, revealed: number) => void;
    error: (message: string) => void; response?: (state:TutorPlaybackCheckpoint,text:string,current:()=>boolean,sourceAgentTurnId?:string)=>ReturnType<typeof import('./ordinaryResponseGrant').ordinaryPromptPlayback>|undefined; delivery?: (value: CompanionSpeechResult) => void;
  }) { this.key = `hsc-tutor-playback-pending-v1:${encodeURIComponent(childId)}:${encodeURIComponent(sessionId)}` }

  private valid(lease: number): boolean { return !this.disposed && lease === this.lease && this.ports.allowed() }
  private setLocalNarration(active: boolean): void {
    if (active === this.localNarrationActive) return
    this.localNarrationActive = active
    this.ports.localNarration?.(active)
  }
  private publish(state: TutorPlaybackCheckpoint): void {
    if (state.child_id !== this.childId || state.session_id !== this.sessionId) throw new Error('TUTOR_PLAYBACK_OWNER_MISMATCH')
    this.checkpoint = state
    const textCount = this.textOnlyDisplay?.playbackId === state.playback_id && this.textOnlyDisplay.index === state.segment_index
      ? state.segment_index + 1 : 0
    if (!this.disposed) this.ports.display(state, Math.max(textCount, state.segment_index + Number(state.segment_started)))
  }
  private serial<T>(work: () => Promise<T>): Promise<T> {
    const result = this.queue.catch(() => undefined).then(work)
    this.queue = result
    return result
  }
  private pending(): Pending | null {
    const raw = localStorage.getItem(this.key)
    if (!raw) return null
    const item = JSON.parse(raw) as Pending
    if (item.childId !== this.childId || item.sessionId !== this.sessionId
      || !['begin', 'control', 'segment'].includes(item.operation) || !item.values
      || typeof item.values.client_action_id !== 'string') throw new Error('TUTOR_PLAYBACK_RECOVERY_INVALID')
    return item
  }
  private async read(lease: number): Promise<TutorPlaybackCheckpoint | null> {
    if (this.disposed || lease !== this.lease) return null
    // A read can be abandoned immediately. A write, in contrast, may already
    // have committed and must remain serialized until its receipt is known.
    const controller = new AbortController()
    this.lookup = controller
    const deadline = setTimeout(() => controller.abort(), 5_000)
    try {
      const stopped = new Promise<null>((resolve, reject) => {
        controller.signal.addEventListener('abort', () => {
          if (lease !== this.lease || this.disposed) resolve(null)
          else reject(new Error('TUTOR_PLAYBACK_READ_TIMEOUT'))
        }, { once: true })
      })
      const result = await Promise.race([stopped, localApi.tutorPlayback(this.sessionId, controller.signal)])
      return result?.playback ?? null
    } finally {
      clearTimeout(deadline)
      if (this.lookup === controller) this.lookup = undefined
    }
  }
  private async send(item: Pending, lease?: number): Promise<TutorPlaybackCheckpoint> {
    const owned = () => this.pending()?.values.client_action_id === item.values.client_action_id
    try {
      const { playback } = await localApi.mutateTutorPlayback(this.sessionId, item.operation, item.values)
      if (playback.child_id !== this.childId || playback.session_id !== this.sessionId) throw new Error('TUTOR_PLAYBACK_OWNER_MISMATCH')
      if (owned()) {
        // Recovery is followed by a fresh read. Never show an old board while
        // admitting another turn, even when its receipt finally arrives.
        if (!this.disposed && lease === this.lease) this.publish(playback)
        localStorage.removeItem(this.key)
      }
      return playback
    } catch (error) {
      if (rejectedReceipt(error) && owned()) localStorage.removeItem(this.key)
      throw error
    }
  }
  private async write(operation: Operation, values: Record<string, unknown>): Promise<TutorPlaybackCheckpoint> {
    if (this.pending()) throw new Error('TUTOR_PLAYBACK_RECEIPT_PENDING')
    const item = { childId: this.childId, sessionId: this.sessionId, operation, values }
    localStorage.setItem(this.key, JSON.stringify(item))
    return this.send(item, this.lease)
  }
  private async recover(): Promise<Pending | null> {
    const pending = this.pending()
    if (pending) {
      try { await this.send(pending) }
      catch (error) {
        if (rejectedReceipt(error)) return null
        throw error
      }
    }
    return pending
  }
  private binding(state: TutorPlaybackCheckpoint): Record<string, unknown> {
    return { playback_id: state.playback_id, source_version: state.source_version,
      generation: state.generation, expected_revision: state.revision, client_action_id: crypto.randomUUID() }
  }
  private stopAudio(): void {
    this.lease++
    this.lookup?.abort()
    if (this.cancelling) return
    this.cancelling = true
    try { this.ports.cancel() } finally { this.cancelling = false; this.setLocalNarration(false) }
  }
  private fail(): void {
    this.stopAudio()
    if (!this.disposed) this.ports.error('讲解进度没有确认保存，已暂停。说“继续刚才的讲解”时会先核对原记录，不会跳过未讲完的内容。')
  }

  async restore(): Promise<void> {
    this.disposed = false
    const lease = this.lease
    const state = await this.read(lease)
    if (!this.disposed && lease === this.lease && state) this.publish(state)
    // A reload never starts speech or retries a write automatically.
  }

  present(turnId: string, presentation: TutorBlackboardPresentation, policy: CompanionSpeechOptions, replayFinished = false): Promise<void> {
    this.stopAudio()
    this.textOnlyDisplay = null
    const lease = this.lease
    this.policy = policy
    return this.serial(async () => {
      if (!this.valid(lease)) return
      await this.recover()
      if (!this.valid(lease)) return
      let state = await this.read(lease)
      if (!this.valid(lease)) return
      if (state && state.turn_id !== turnId && ['paused', 'playing'].includes(state.status)) {
        await this.write('control', { ...this.binding(state), command: 'cancel' })
        if (!this.valid(lease)) return
        state = null
      }
      if (!state || state.turn_id !== turnId || ['cancelled', 'invalidated'].includes(state.status)) {
        // A new explicit presentation after cancellation is a new playback.
        // The journal, not the tutor turn, owns retry identity for this begin.
        state = await this.write('begin', { turn_id: turnId, presentation, client_action_id: crypto.randomUUID() })
      }
      if (!this.valid(lease)) return
      this.publish(state)
      if (state.status === 'playback_finished') {
        if (!replayFinished) return
        state = await this.write('control', { ...this.binding(state), command: 'restart' })
        if (!this.valid(lease)) return
      }
      state = await this.write('control', { ...this.binding(state), command: 'resume' })
      if (this.valid(lease)) this.play(state, lease)
    }).catch(error => { if (this.valid(lease)) this.fail(); throw error })
  }

  command(command: Command, binding?: { playbackId: string; sourceVersion: string }): Promise<TutorPlaybackCheckpoint | null> {
    this.stopAudio()
    this.textOnlyDisplay = null
    const lease = this.lease
    this.policy = { localOnly: true }
    return this.serial(async () => {
      if (!this.valid(lease)) return null
      const recovered = await this.recover()
      if (!this.valid(lease)) return null
      let state = await this.read(lease)
      if (!state || !this.valid(lease)) return null
      if (binding && (state.playback_id !== binding.playbackId || state.source_version !== binding.sourceVersion)) {
        throw new Error('TUTOR_PLAYBACK_BINDING_CHANGED')
      }
      if (!(recovered?.operation === 'control' && recovered.values.command === command
        && recovered.values.playback_id === state.playback_id && recovered.values.source_version === state.source_version)) {
        state = await this.write('control', { ...this.binding(state), command })
        if (!this.valid(lease)) return null
      } else this.publish(state)
      if (command === 'resume' && this.valid(lease) && state.status === 'playing') this.play(state, lease)
      return state
    }).catch(error => { if (this.valid(lease)) this.fail(); throw error })
  }

  isPlaying(turnId: string): boolean {
    return this.checkpoint?.turn_id === turnId && this.checkpoint.status === 'playing'
  }

  interrupt(): void {
    if (this.cancelling || this.disposed) return
    const previous = this.checkpoint
    this.stopAudio()
    const lease = this.lease
    void this.serial(async () => {
      // An unconfirmed callback is recovered only by an explicit child action.
      if (this.disposed || lease !== this.lease || this.pending()) return
      const state = await this.read(lease)
      if (this.disposed || lease !== this.lease) return
      if (state?.status === 'playing') await this.write('control', { ...this.binding(state), command: 'pause' })
    }).catch(() => {
      // A late read failure for an absent/older board must not stop new speech.
      if (!this.disposed && lease === this.lease && previous?.status === 'playing') {
        this.ports.error('讲解已停止播放，但暂停记录尚未确认。继续时会先核对原记录。')
      }
    })
  }

  private pauseUndelivered(state: TutorPlaybackCheckpoint, lease: number): void {
    if (!this.valid(lease)) return
    const pauseLease = ++this.lease
    this.setLocalNarration(false)
    // The arbiter already owns cancellation. Do not stop another admitted voice.
    void this.serial(async () => {
      if (this.disposed || pauseLease !== this.lease || this.pending()) return
      const current = await this.read(pauseLease)
      if (this.disposed || pauseLease !== this.lease) return
      if (current?.status === 'playing' && current.playback_id === state.playback_id
        && current.source_version === state.source_version && current.generation === state.generation) {
        await this.write('control', { ...this.binding(current), command: 'pause' })
      }
    }).catch(() => {
      if (!this.disposed && pauseLease === this.lease) this.ports.error('讲解已停止播放，但暂停记录尚未确认。继续时会先核对原记录。')
    })
  }

  private play(state: TutorPlaybackCheckpoint, lease: number): void {
    if (!this.valid(lease)) {
      if (lease === this.lease) this.setLocalNarration(false)
      return
    }
    const presentation = state.presentation
    const segment = state.status === 'playing' ? presentation?.segments[state.segment_index] : undefined
    if (!presentation || !segment) { this.setLocalNarration(false); return }
    // Keep one protected interval across all segments and their save receipts.
    this.setLocalNarration(this.policy.localOnly === true)
    const response=state.segment_index===presentation.segments.length-1?this.ports.response?.(state,segment.narration,()=>this.valid(lease)&&(this.policy.isCurrent?.()??true),this.policy.sourceAgentTurnId):undefined
    let started = false
    let ended = false
    this.ports.speak(segment.narration, this.sessionId, result => {
      if (!this.valid(lease)) return
      this.ports.delivery?.(result)
      if (result === 'text_only') {
        response?.grant.revoke()
        this.textOnlyDisplay = { playbackId: state.playback_id, index: state.segment_index }
        this.ports.display(state, state.segment_index + 1)
        this.pauseUndelivered(state, lease)
      }
    }, () => {
      if (!this.valid(lease) || started || ended) return
      started = true
      response?.started()
      this.ports.display(state, state.segment_index + 1)
      void this.serial(async () => {
        if (!this.valid(lease)) return
        await this.write('segment', { ...this.binding(state), segment_id: segment.segment_id, event: 'started' })
      }).catch(() => { if (this.valid(lease)) this.fail() })
    }, { ...this.policy, priority: 'lesson',
      isCurrent: () => this.valid(lease) && (this.policy.isCurrent?.() ?? true),
      onNotDelivered: () => {response?.grant.revoke();this.pauseUndelivered(state, lease)}, onPlaybackEnd: () => {
      if (!this.valid(lease) || !started || ended) return
      ended = true
      response?.grant.naturalEnd()
      void this.serial(async () => {
        if (!this.valid(lease) || !this.checkpoint) return
        const next = await this.write('segment', { ...this.binding(this.checkpoint), segment_id: segment.segment_id, event: 'ended' })
        if (this.valid(lease)) {
          if(response&&next.status==='playback_finished'&&next.playback_id===state.playback_id&&next.source_version===state.source_version&&next.generation===state.generation)response.grant.confirmDelivery()
          else response?.grant.revoke()
          this.play(next, lease)
        } else response?.grant.revoke()
      }).catch(() => {response?.grant.revoke();if (this.valid(lease)) this.fail()})
    } })
  }

  dispose(): void { this.disposed = true; this.stopAudio() }
  forget(): void { this.dispose(); localStorage.removeItem(this.key) }
}
