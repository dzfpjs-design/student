import { act, cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { createHash } from 'node:crypto'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, localApi } from './api'
import { ContinuousDocumentMonitor } from './ContinuousDocumentMonitor'
import { PaperReadReceipt, paperReceipt } from './PaperReadReceipt'
import { DocumentCameraCapture } from './DocumentCameraCapture'
import * as frameMonitor from './documentFrameMonitor'
import { DocumentPreviewPageEpoch } from './documentPreviewPageEpoch'
import { configureDocumentCameraAutofocus } from './mediaDevices'
import { CameraFrameClock, partialDocumentInspectionReceipt, queryCameraDevices, requestCameraDevice } from './cameraDeviceRuntime'
import { requestOwnedVoiceEvent } from './voiceJourneyRuntime'
import { clearVoiceCaptureContext, publishVoiceDocumentCapture, voiceCaptureReference } from './voiceCaptureContext'
import { mistakeLearningApi } from './mistakeLearningApi'

// A successful play() must model the playing state as well as its fulfilled promise.
function mockSuccessfulMediaPlay(this: HTMLMediaElement): Promise<void> {
  Object.defineProperties(this, {
    paused: { configurable: true, value: false },
    ended: { configurable: true, value: false },
    requestVideoFrameCallback: { configurable: true, value: (fn: VideoFrameRequestCallback) => window.setTimeout(() => fn(performance.now(), { presentedFrames: performance.now(), mediaTime: performance.now() / 1000 } as VideoFrameCallbackMetadata), 25) },
    cancelVideoFrameCallback: { configurable: true, value: (id: number) => window.clearTimeout(id) },
  })
  return Promise.resolve()
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

function mockUsableVideoFrame(): void {
  vi.spyOn(HTMLMediaElement.prototype, 'readyState', 'get').mockReturnValue(4)
  vi.spyOn(HTMLVideoElement.prototype, 'videoWidth', 'get').mockReturnValue(1280)
  vi.spyOn(HTMLVideoElement.prototype, 'videoHeight', 'get').mockReturnValue(720)
}

vi.mock('./mediaDevices', () => ({
  configureDocumentCameraAutofocus: vi.fn().mockResolvedValue({ exposed: true, applied: true, requested_mode: 'continuous', active_mode: 'continuous' }),
  resolveBoundVideoDevice: vi.fn().mockResolvedValue({ device: { deviceId: 'document-camera', kind: 'videoinput', label: 'Fic760', groupId: 'group' }, method: 'system_id_hash' }),
  documentCameraVideoConstraints: vi.fn((deviceId: string) => ({ deviceId: { exact: deviceId }, width: { ideal: 1280, max: 1280 }, height: { ideal: 720, max: 720 }, frameRate: { ideal: 10, max: 15 } })),
  openDocumentCameraStream: vi.fn((deviceId: string) => navigator.mediaDevices.getUserMedia({
    audio: false,
    video: { deviceId: { exact: deviceId }, width: { ideal: 1280, max: 1280 }, height: { ideal: 720, max: 720 }, frameRate: { ideal: 10, max: 15 } },
  })),
  mediaDeviceRegistration: vi.fn().mockResolvedValue({ systemIdHash: 'a'.repeat(64), capabilities: { width: 2560, height: 1440 } }),
  mediaDeviceFailure: vi.fn().mockReturnValue({ code: 'DEVICE_ERROR', message: '设备不可用。' })
}))

describe('continuous document monitor device lifecycle', () => {
  const mediaListeners = new Map<string, () => void>()
  const trackListeners = new Map<string, () => void>()
  const stop = vi.fn()
  const track = { readyState: 'live', enabled: true, muted: false, stop, addEventListener: vi.fn((name: string, listener: () => void) => trackListeners.set(name, listener)) }
  const stream = { getTracks: () => [track], getVideoTracks: () => [track] } as unknown as MediaStream

  beforeEach(() => {
    mediaListeners.clear()
    trackListeners.clear()
    stop.mockClear()
    track.enabled = true; track.muted = false
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: {
      enumerateDevices: vi.fn().mockResolvedValue([]),
      getUserMedia: vi.fn().mockResolvedValue(stream),
      addEventListener: vi.fn((name: string, listener: () => void) => mediaListeners.set(name, listener)),
      removeEventListener: vi.fn((name: string) => mediaListeners.delete(name)),
    } })
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(mockSuccessfulMediaPlay)
    vi.spyOn(localApi, 'documentMonitorStatus').mockResolvedValue({ session_id: 'session', status: 'not_started', latest_event: null, latest_revision: null })
    vi.spyOn(localApi, 'agentRuntimeStatus').mockResolvedValue({ document_guidance_preferences: { child_id: 'child', occlusion_reminders_enabled: true, settings_saved: false, source: 'default' } } as never)
    vi.spyOn(localApi, 'startDocumentMonitor').mockResolvedValue({ session_id: 'session', status: 'active', latest_event: null, latest_revision: null })
    vi.spyOn(localApi, 'pendingDocumentReceipts').mockResolvedValue([])
    vi.spyOn(localApi, 'acknowledgeDocumentReceipt').mockImplementation(async (session, operation, action) => ({
      session_id: session, client_action_id: action, operation, status: 'saved', local_only: true, replay_allowed: false,
      artifact_id: 'old-page', revision_id: operation === 'ocr' ? null : 'old-version'
    }))
    vi.spyOn(localApi, 'pauseDocumentMonitor').mockResolvedValue({ session_id: 'session', status: 'paused', latest_event: null, latest_revision: null })
    vi.spyOn(localApi, 'resumeDocumentMonitor').mockResolvedValue({ session_id: 'session', status: 'active', latest_event: null, latest_revision: null })
    vi.spyOn(localApi, 'deviceBindings').mockResolvedValue([{
      device_type: 'document_camera', system_id_hash: 'a'.repeat(64), label: 'Fic760',
      capabilities: { width: 2560, height: 1440 }, verified_at: new Date().toISOString(), updated_at: new Date().toISOString()
    }])
    vi.spyOn(localApi, 'confirmDeviceFrame').mockImplementation(async lease => ({ lease_id: lease, status: 'frame_confirmed', resolved_incidents: 0 }))
    vi.spyOn(localApi, 'registerDevice').mockResolvedValue({ lease_id: 'lease-document', status: 'active', expires_at: new Date().toISOString() })
    vi.spyOn(localApi, 'releaseDeviceLease').mockResolvedValue({ lease_id: 'lease-document', status: 'released' })
    vi.spyOn(localApi, 'renewDeviceLease').mockResolvedValue({ lease_id: 'lease-document', status: 'active', expires_at: new Date().toISOString() })
  })

  afterEach(() => {
    cleanup()
    clearVoiceCaptureContext()
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('automatically opens for an active task and yields before manual capture', async () => {
    mockUsableVideoFrame()
    const view = render(<ContinuousDocumentMonitor sessionId="session" active />)
    await waitFor(() => expect(localApi.registerDevice).toHaveBeenCalledWith('session', 'document_camera', 'a'.repeat(64), expect.any(Object)))
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledWith({
      audio: false,
      video: {
        deviceId: { exact: 'document-camera' },
        width: { ideal: 1280, max: 1280 },
        height: { ideal: 720, max: 720 },
        frameRate: { ideal: 10, max: 15 },
      },
    })
    expect(view.getByText(/持续本地监控已开启/)).toBeTruthy()
    expect(view.getByText(/同页文字可跨多次采样累计为待核对草稿/)).toBeTruthy()

    view.rerender(<ContinuousDocumentMonitor sessionId="session" active={false} />)
    await waitFor(() => expect(localApi.releaseDeviceLease).toHaveBeenCalledWith('lease-document', 'document_monitor_yielded', expect.any(AbortSignal)))
    expect(stop).toHaveBeenCalled()
  })

  it('yields without saving a pause when the workspace is temporarily inactive', async () => {
    mockUsableVideoFrame()
    const view = render(<ContinuousDocumentMonitor sessionId="session" active={false} />)
    expect(localApi.pauseDocumentMonitor).not.toHaveBeenCalled()
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
    view.rerender(<ContinuousDocumentMonitor sessionId="session" active />)
    await view.findByText('实时画面')
    view.rerender(<ContinuousDocumentMonitor sessionId="session" active={false} />)
    expect(stop).toHaveBeenCalledOnce()
    view.rerender(<ContinuousDocumentMonitor sessionId="session" active />)
    await waitFor(() => expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2))
    expect(localApi.pauseDocumentMonitor).not.toHaveBeenCalled()
  })

  it('saves an explicit pause after a pending start and restores it until the learner resumes', async () => {
    mockUsableVideoFrame()
    type Monitor = Awaited<ReturnType<typeof localApi.startDocumentMonitor>>
    const starting = deferred<Monitor>()
    const activeMonitor = { session_id: 'session', status: 'active', latest_event: null, latest_revision: null } as const
    vi.mocked(localApi.startDocumentMonitor).mockReturnValueOnce(starting.promise)
    const first = render(<ContinuousDocumentMonitor sessionId="session" active />)
    await waitFor(() => expect(localApi.startDocumentMonitor).toHaveBeenCalledOnce())
    fireEvent.click(first.getByRole('button', { name: '暂停高拍仪' }))
    expect(first.getByRole('button', { name: '继续高拍仪' })).toBeTruthy()
    expect(localApi.pauseDocumentMonitor).not.toHaveBeenCalled()
    await act(async () => { starting.resolve(activeMonitor) })
    await waitFor(() => expect(localApi.pauseDocumentMonitor).toHaveBeenCalledExactlyOnceWith('session'))
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
    first.unmount()

    vi.mocked(localApi.documentMonitorStatus).mockResolvedValueOnce({ ...activeMonitor, status: 'paused' })
    const second = render(<ContinuousDocumentMonitor sessionId="session" active />)
    await second.findByText('高拍仪监控已暂停。')
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
    fireEvent.click(second.getByRole('button', { name: '继续高拍仪' }))
    await second.findByText('实时画面')
    expect(localApi.resumeDocumentMonitor).toHaveBeenCalledExactlyOnceWith('session')
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce()
  })

  it('hands the bound camera to a one-shot capture only after the live monitor lease is released, then resumes', async () => {
    mockUsableVideoFrame()
    const release = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
    vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(release.promise)
    const view = render(<><ContinuousDocumentMonitor sessionId="session" active /><DocumentCameraCapture sessionId="session" /></>)
    await waitFor(() => expect(localApi.confirmDeviceFrame).toHaveBeenCalled())
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce()
    fireEvent.click(view.getByRole('button', { name: '打开高拍仪' }))
    await waitFor(() => expect(localApi.releaseDeviceLease).toHaveBeenCalledWith('lease-document', 'document_monitor_manual_capture', expect.any(AbortSignal)))
    expect(stop).toHaveBeenCalledOnce()
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce()
    expect(localApi.pauseDocumentMonitor).not.toHaveBeenCalled()
    await act(async () => { release.resolve({ lease_id: 'lease-document', status: 'released' }) })
    const close = await view.findByTitle('关闭高拍仪')
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
    fireEvent.click(close)
    await waitFor(() => expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(3))
    expect(localApi.pauseDocumentMonitor).not.toHaveBeenCalled()
  })

  it('records a normalized startup incident and keeps the active camera intent retryable', async () => {
    const incident = vi.spyOn(localApi, 'recordDeviceIncident').mockResolvedValue({} as never)
    vi.mocked(navigator.mediaDevices.getUserMedia).mockRejectedValueOnce(new DOMException('raw browser details', 'NotReadableError'))
    const view = render(<ContinuousDocumentMonitor sessionId="session" active />)
    await view.findByText('设备不可用。')
    expect(incident).toHaveBeenCalledWith('session', 'document_camera', 'DEVICE_ERROR', '设备不可用。')
    expect(localApi.pauseDocumentMonitor).not.toHaveBeenCalled()
    fireEvent.click(view.getByRole('button', { name: '重新连接高拍仪' }))
    await waitFor(() => expect(localApi.registerDevice).toHaveBeenCalledOnce())
  })

  it('privacy pause closes the document camera and allows an explicit voice resume', async () => {
    const view = render(<ContinuousDocumentMonitor sessionId="session" active />)
    await waitFor(() => expect(localApi.registerDevice).toHaveBeenCalled())
    window.dispatchEvent(new Event('hsc-privacy-pause'))
    await waitFor(() => expect(view.getByTitle('继续书写监控')).toBeTruthy())
    expect(localApi.pauseDocumentMonitor).not.toHaveBeenCalled()
    expect(stop).toHaveBeenCalled()
    const handled = vi.fn()
    vi.spyOn(HTMLMediaElement.prototype, 'readyState', 'get').mockReturnValue(4)
    vi.spyOn(HTMLVideoElement.prototype, 'videoWidth', 'get').mockReturnValue(1280)
    vi.spyOn(HTMLVideoElement.prototype, 'videoHeight', 'get').mockReturnValue(720)
    window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
      detail: { sessionId: 'session', action: 'resume', resolve: handled }
    }))
    expect(handled).not.toHaveBeenCalled()
    await waitFor(() => expect(handled).toHaveBeenCalledWith(true))
    await waitFor(() => expect(localApi.startDocumentMonitor).toHaveBeenCalledTimes(2))
  })

  it('keeps the device off while a failed pause save is retried', async () => {
    mockUsableVideoFrame()
    vi.mocked(localApi.pauseDocumentMonitor).mockRejectedValueOnce(new Error('offline'))
    const view = render(<ContinuousDocumentMonitor sessionId="session" active />)
    await view.findByText('实时画面')
    fireEvent.click(view.getByTitle('暂停书写监控'))
    await view.findByText(/本机已停拍/)
    fireEvent.click(view.getByText('重新保存暂停'))
    await waitFor(() => expect(localApi.pauseDocumentMonitor).toHaveBeenCalledTimes(2))
    expect(view.queryByText(/本机已停拍/)).toBeNull()
    expect(view.getByTitle('继续书写监控')).toBeTruthy()
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledOnce()
  })

  it('automatically reconnects when the bound document camera returns', async () => {
    mockUsableVideoFrame()
    vi.useFakeTimers()
    const getUserMedia = vi.mocked(navigator.mediaDevices.getUserMedia)
      .mockRejectedValueOnce(new DOMException('gone', 'NotFoundError'))
      .mockResolvedValueOnce(stream)
    let view!: ReturnType<typeof render>
    // Commit the failed open and its subscription, not just the error DOM.
    await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" active />) })
    expect(view.getAllByText(/未找到|不可用|gone/).length).toBeGreaterThan(0)
    expect(getUserMedia).toHaveBeenCalledTimes(1)
    const reconnect = mediaListeners.get('devicechange')
    expect(reconnect).toEqual(expect.any(Function))

    // No clock advance: this must reconnect via devicechange, not backoff.
    await act(async () => { reconnect!() })

    expect(getUserMedia).toHaveBeenCalledTimes(2)
    expect(localApi.registerDevice).toHaveBeenCalledTimes(1)
    expect(view.getByText(/持续本地监控已开启/)).toBeTruthy()
  })

  it('does not claim the document camera is live before a usable first frame arrives', async () => {
    const ready = vi.spyOn(HTMLMediaElement.prototype, 'readyState', 'get').mockReturnValue(0)
    const width = vi.spyOn(HTMLVideoElement.prototype, 'videoWidth', 'get').mockReturnValue(0)
    const height = vi.spyOn(HTMLVideoElement.prototype, 'videoHeight', 'get').mockReturnValue(0)
    const view = render(<ContinuousDocumentMonitor sessionId="session" active />)
    await waitFor(() => expect(view.getByText('等待首帧')).toBeTruthy())
    expect(localApi.confirmDeviceFrame).not.toHaveBeenCalled()
    expect(view.queryByText('实时画面')).toBeNull()
    expect(view.getByText(/画面：尚未确认/)).toBeTruthy()

    ready.mockReturnValue(4)
    width.mockReturnValue(1920)
    height.mockReturnValue(1080)
    fireEvent.loadedData(view.getByLabelText('高拍仪实时画面'))
    await waitFor(() => expect(view.getByText('实时画面')).toBeTruthy())
    expect(view.getByText(/画面：1920 × 1080/)).toBeTruthy()
    expect(localApi.confirmDeviceFrame).toHaveBeenCalledExactlyOnceWith('lease-document', 1920, 1080)
    fireEvent.timeUpdate(view.getByLabelText('高拍仪实时画面'))
    expect(localApi.confirmDeviceFrame).toHaveBeenCalledTimes(1)
  })

  describe('continuous sampling and stale request boundaries', () => {
    const artifact = { artifact_id: 'page-artifact', extracted_text: '旧会话页面内容' } as Awaited<ReturnType<typeof localApi.runDocumentMonitorOcr>>
    const saved = {
      revision_id: 'page-revision', artifact_id: artifact.artifact_id, revision_index: 1,
      extracted_text: artifact.extracted_text, ocr_confidence: 0.9, review_required: true,
      intervention: { intervention_id: 'page-intervention', message: '旧会话提醒' },
    } as Awaited<ReturnType<typeof localApi.recordDocumentMonitorRevision>>
    let features: frameMonitor.DocumentFrameFeatures
    let previousPlaybackQuality: PropertyDescriptor | undefined
    let previousSubtle: PropertyDescriptor | undefined
    const intervention = vi.fn()

    beforeEach(() => {
      vi.useFakeTimers()
      // Keep real SHA-256 bytes while completion follows the fake media clock.
      previousSubtle = Object.getOwnPropertyDescriptor(crypto, 'subtle')
      Object.defineProperty(crypto, 'subtle', { configurable: true, value: {
        digest: async (_algorithm: string, bytes: Uint8Array) =>
          Uint8Array.from(createHash('sha256').update(bytes).digest()).buffer
      } })
      previousPlaybackQuality = Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, 'getVideoPlaybackQuality')
      // Model decoded camera frames separately from currentTime: the media
      // clock can advance even when the source is frozen.
      Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', { configurable: true,
        value: () => ({ totalVideoFrames: Math.floor(performance.now() / 20), droppedVideoFrames: 0 }) })
      features = { fingerprint: new Uint8Array(48).fill(140), brightness: 180, contrast: 42, paperRatio: 0.72, skinRatio: 0.01 }
      vi.spyOn(frameMonitor, 'extractDocumentFrameFeatures').mockImplementation(() => ({ ...features,
        contentFingerprint: features.contentFingerprint ?? { width: 8, height: 8, pixels: new Uint8Array(64).fill(Math.min(255, Math.round(features.fingerprint[0] * 1.5))) } }))
      vi.spyOn(HTMLVideoElement.prototype, 'videoWidth', 'get').mockReturnValue(1280)
      vi.spyOn(HTMLVideoElement.prototype, 'videoHeight', 'get').mockReturnValue(720)
      vi.spyOn(HTMLMediaElement.prototype, 'readyState', 'get').mockReturnValue(4)
      vi.spyOn(HTMLMediaElement.prototype, 'currentTime', 'get').mockImplementation(() => Date.now() / 1000)
      vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage: vi.fn(), getImageData: vi.fn().mockReturnValue({}) } as unknown as CanvasRenderingContext2D)
      vi.spyOn(HTMLCanvasElement.prototype, 'toDataURL').mockReturnValue('data:image/jpeg;base64,dGVzdA==')
      vi.spyOn(localApi, 'runDocumentMonitorOcr').mockResolvedValue(artifact)
      vi.spyOn(localApi, 'recordDocumentMonitorRevision').mockResolvedValue(saved)
      vi.spyOn(localApi, 'recordDocumentMonitorEvent').mockResolvedValue({} as never)
      intervention.mockClear()
      window.addEventListener('hsc-agent-intervention', intervention)
    })
    afterEach(() => {
      window.removeEventListener('hsc-agent-intervention', intervention)
      if (previousPlaybackQuality) Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', previousPlaybackQuality)
      else Reflect.deleteProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality')
      if (previousSubtle) Object.defineProperty(crypto, 'subtle', previousSubtle)
      else Reflect.deleteProperty(crypto, 'subtle')
    })

    const advance = async (ms: number): Promise<void> => { await act(async () => { await vi.advanceTimersByTimeAsync(ms) }) }

    it('waits quietly for paper at startup, then separates local question and handwriting counts from cloud availability', async () => {
      features = { ...features, paperRatio: 0.01 }
      vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue({
        ...artifact, details: { lines: [], engine: 'local', cloud_vision_fallback: { status: 'blocked', error_code: 'DOCUMENT_VISION_CLOUD_DISABLED' } }
      } as typeof artifact)
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue({
        ...saved, child_id:'child', session_id:'session', observation_counts_verified:true,
        observed_question_count:5, observed_handwritten_question_count:0, created_at:'2026-12-16T08:00:02Z'
      })
      const view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase="homework_capture" allowDiagnosticFrameCapture={false} />)
      await advance(25_000)
      expect(intervention.mock.calls.some(([event]) => event.detail.sourceType === 'document_monitor_framing')).toBe(false)
      expect(view.queryByText(/当前仅在本机识别/)).toBeNull()
      expect(view.getByText(/家长开启云端补读后/)).toBeTruthy()
      features = { ...features, paperRatio:.72 }
      await advance(3_000)
      const receipt = view.getByLabelText('上次保存的纸面').textContent
      expect(receipt).toContain('分出 5 道题')
      expect(receipt).toContain('手写作答对应到 0 道题')
      expect(view.getByText(/云端页面解析已关闭/)).toBeTruthy()
      expect(view.queryByText(/页面识别暂受阻/)).toBeNull()
    })

    it('separates written candidates and symbol review from confirmed authorship', async () => {
      const latest = { ...saved, child_id:'child', session_id:'session', observation_counts_verified:true,
        observed_question_count:2, observed_handwritten_question_count:0, paper_work_readings:[
          { number:1, text:'1506=800', ink_reading:'150×6=800', review_required:true as const },
          { number:2, text:'84÷12=7', review_required:true as const }] }
      vi.mocked(localApi.startDocumentMonitor).mockResolvedValue({session_id:'session', status:'active', latest_event:null, latest_revision:latest})
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      const receipt=view.getByLabelText('上次保存的纸面').textContent
      expect(receipt).toContain('题下读到 2 行笔迹')
      expect(receipt).toContain('1 行的运算符需要核对')
      expect(receipt).not.toMatch(/手写作答对应到|1506|800/)
    })

    const inventoryPage = {
      ...saved, child_id: 'child', session_id: 'session', observation_counts_verified: true,
      observed_question_count: 39, observed_handwritten_question_count: 18,
      paper_inventory: { located_questions: 3, located_handwriting: 1, partial_fragments: 4, pending_work: 2 },
      paper_work_readings: [{ number: 2, text: '484÷4=121', review_required: true as const }],
    }

    it('restores located questions, attached lines and pending fragments separately from ordinary OCR blocks', async () => {
      vi.mocked(localApi.startDocumentMonitor).mockResolvedValue({
        session_id: 'session', status: 'active', latest_event: null, latest_revision: inventoryPage
      })
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      const receipt = view.getByLabelText('上次保存的纸面').textContent
      expect(receipt).toContain('分出 3 道题')
      expect(receipt).toContain('手写作答对应到 1 道题')
      expect(receipt).toContain('题下读到 1 行笔迹')
      expect(receipt).toContain('题干片段 4 处待核对')
      expect(receipt).toContain('疑似作答 2 处待核对')
      expect(receipt).not.toMatch(/39 道题|18 道题|484|旧会话页面内容/)
      expect(paperReceipt(inventoryPage, 'session', 'child')).toMatchObject({
        verified: true, count: 3, ink: 1, rowCount: 1, fragments: 4, pendingWork: 2,
      })
      expect(paperReceipt({ ...inventoryPage, paper_inventory: undefined }, 'session', 'child')).toMatchObject({
        verified: true, count: 39, ink: 18, fragments: 0, pendingWork: 0,
      })
    })

    it.each([[2, 0], [0, 3], [2, 3]])('asks for visible question numbers without assigning fragments (%i) or possible work (%i)', (fragments, pendingWork) => {
      const page = { ...inventoryPage, paper_inventory: {
        located_questions: 0, located_handwriting: 0, partial_fragments: fragments, pending_work: pendingWork,
      } }
      const value = paperReceipt(page, 'session', 'child')!
      expect(value).toMatchObject({ verified: true, count: 0, ink: 0, rowCount: 0, fragments, pendingWork })
      const text = render(<PaperReadReceipt value={value}/>).container.textContent
      expect(text).toContain('题号')
      expect(text?.includes('题干片段')).toBe(fragments > 0)
      expect(text?.includes('疑似作答')).toBe(pendingWork > 0)
      expect(text).not.toMatch(/手写|笔迹|错|分出|484|旧会话页面内容/)
    })

    it.each([null, { located_questions: 2.5 }, { located_handwriting: 4 }, { pending_work: -1 },
      { partial_fragments: Number.NaN }])('does not fall back to old counts on a damaged inventory (%j)', damage => {
      const page = { ...inventoryPage, paper_inventory: damage === null ? null : { ...inventoryPage.paper_inventory, ...damage } }
      const value = paperReceipt(page, 'session', 'child')!
      expect(value).toMatchObject({ verified: false, count: 0, ink: 0, rowCount: 0, fragments: 0, pendingWork: 0 })
      const text = render(<PaperReadReceipt value={value}/>).container.textContent
      expect(text).toContain('对不上')
      expect(text).not.toMatch(/分出|片段|作答|笔迹|484|旧会话页面内容/)
    })

    it.each(['same','other','wrong-session','damaged'] as const)('restores matching counts and book topics, never old text or a live source (%s)', async kind => {
      const page = { ...saved, child_id:kind==='other'?'other':'child', session_id:kind==='wrong-session'?'other':'session',
        textbook:{subject:'数学',title:'长方形的面积',topics:['面积单位'],anchors:[artifact.extracted_text]},
        observation_counts_verified:kind!=='damaged', observed_question_count:5, observed_handwritten_question_count:3 }
      vi.mocked(localApi.startDocumentMonitor).mockResolvedValue({session_id:'session', status:'active', latest_event:null, latest_revision:page})
      const onSave = vi.fn()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active onSavedRevision={onSave} />) })
      const report = view.queryByLabelText('上次保存的纸面')
      if (kind==='same') expect(report?.textContent).toContain('手写作答对应到 3 道题')
      else if (kind==='damaged') {
        expect(report?.textContent).toContain('对不上')
        expect(report?.textContent).not.toContain('分出')
      } else expect(report).toBeNull()
      if (kind==='same') expect(report).toHaveTextContent('数学 · 长方形的面积')
      else expect(view.queryByText(/长方形的面积/)).toBeNull()
      expect(view.queryByText(artifact.extracted_text)).toBeNull()
      expect(voiceCaptureReference('session','child').question_reference).toBeNull()
      expect(onSave).not.toHaveBeenCalled()
    })

    it('reports a moved object on an empty desk as a camera change', async () => {
      vi.mocked(frameMonitor.extractDocumentFrameFeatures).mockRestore()
      const width = 80, height = 60
      const desk = (objectLeft: number) => {
        const data = new Uint8ClampedArray(width * height * 4)
        for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
          const onObject = x >= objectLeft && x < objectLeft + 24 && y >= 15 && y < 35
          data.set(onObject ? [160, 94, 57, 255] : [205, 205, 205, 255], (y * width + x) * 4)
        }
        return { width, height, data }
      }
      let pixels = desk(9)
      vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue({
        drawImage: vi.fn(), getImageData: () => pixels
      } as unknown as CanvasRenderingContext2D)
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(1000)
      pixels = desk(48)
      await advance(500)
      expect(view.getByText('画面有变化')).toBeTruthy()
      expect(view.getByText('高拍仪画面有变化，稳定后再识别。')).toBeTruthy()
      expect(view.queryByText(/正在书写/)).toBeNull()
      expect(localApi.recordDocumentMonitorEvent).toHaveBeenCalledWith(
        'session', 'scene_motion', expect.any(Number), expect.objectContaining({ raw_frame_stored: false })
      )
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
    })

    const ownedRevision = () => ({ ...saved, session_id: 'session', child_id: 'child', content_sha256: 'c'.repeat(64),
      page_source: { version: 'document_page_source_v1', status: 'retained', sha256: 'd'.repeat(64),
        byte_length: 128, media_type: 'image/png', encrypted: true, local_only: true,
        cloud_transmission_allowed: false, retention_reason: 'accepted_document_page_revision' } }) as typeof saved

    const warmPreview = { preview_id: 'local-preview', created_at: '2026-11-20T10:00:00Z', text: '待核对题目文字', question_count: 2, generation: 7, phase: 'homework_capture' as const }
    const prepareWarmPreview = () => {
      features = { ...features, skinRatio: .184, paperRatio: .297 }
      vi.mocked(localApi.startDocumentMonitor).mockResolvedValue({
        session_id: 'session', status: 'active', generation: 7, latest_event: null, latest_revision: null
      })
      vi.spyOn(localApi, 'documentMonitorPreviews').mockResolvedValue({ items: [] })
      vi.spyOn(localApi, 'archiveInterruptedDocument').mockResolvedValue({ ...warmPreview, history_reason: 'interrupted' })
      vi.spyOn(localApi, 'resolveDocumentMonitorPreview').mockImplementation(async (_sessionId, actionId, generation, _leaseId, phase) =>
        ({ status: 'retired', client_action_id: actionId, generation, phase }))
      return vi.spyOn(localApi, 'createDocumentMonitorPreview').mockResolvedValue(warmPreview)
    }

    it('binds the sole formal homework upload to the shutter tick even in generation zero and releases that scope on a phase change', async () => {
      const preview = prepareWarmPreview()
      vi.mocked(localApi.startDocumentMonitor).mockResolvedValue({
        session_id: 'session', status: 'active', generation: 0, latest_event: null, latest_revision: null
      })
      features = { ...features, skinRatio: .01, paperRatio: .72 }
      let sample = 0
      const observed = vi.spyOn(DocumentPreviewPageEpoch.prototype, 'observe')
        .mockImplementation(() => `12345678-1234-4321-8234-${String(++sample).padStart(12, '0')}`)
      const diagnostic = vi.fn()
      vi.stubGlobal('desktop', { ...window.desktop, recordRendererDiagnostic: diagnostic })
      let view!: ReturnType<typeof render>
      const camera = (phase: 'homework_capture' | 'study') => <ContinuousDocumentMonitor sessionId="session" childId="child"
        active localOcrPreviewPhase={phase} />
      await act(async () => { view = render(camera('homework_capture')) })
      await advance(2000)
      expect(observed.mock.calls.length).toBeGreaterThan(1)
      const token = observed.mock.results.at(-1)?.value
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledExactlyOnceWith('session', 'dGVzdA==', undefined,
        { page_token: token, expected_lease_id: 'lease-document', expected_generation: 0 }, expect.any(Function))
      const owns = vi.mocked(localApi.runDocumentMonitorOcr).mock.calls[0][4]!
      expect(owns()).toBe(true)
      expect(preview).not.toHaveBeenCalled()
      expect(JSON.stringify(diagnostic.mock.calls)).not.toMatch(/12345678|lease-document|dGVzdA==/)
      await act(async () => { view.rerender(camera('study')) })
      expect(owns()).toBe(false)
    })

    it.each(['study', 'plan_review', 'old sample', 'advanced shutter', 'failed trial'] as const)('does not attach the last preview token on %s', async kind => {
      prepareWarmPreview()
      features = { ...features, skinRatio: .01, paperRatio: .72 }
      const first = Date.now()
      const epoch = vi.spyOn(DocumentPreviewPageEpoch.prototype, 'observe')
      if (kind === 'old sample') vi.spyOn(CameraFrameClock.prototype, 'frameAgeMs')
        .mockImplementation(() => Date.now() - first >= 1750 ? 1300 : 0)
      if (kind === 'advanced shutter') {
        let counter = 0
        vi.spyOn(CameraFrameClock.prototype, 'frameToken').mockImplementation(() => ++counter)
      }
      if (kind === 'failed trial') trialPolicy().mockRejectedValue(new Error('test storage unavailable'))
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase={kind === 'study' || kind === 'plan_review' ? kind : 'homework_capture'} />) })
      await advance(2200)
      expect(epoch).toHaveBeenCalled()
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledExactlyOnceWith('session', 'dGVzdA==')
    })

    it.each(['owner', 'camera', 'privacy'])('revokes the captured paper context at a %s boundary', async boundary => {
      prepareWarmPreview()
      features = { ...features, skinRatio: .01, paperRatio: .72 }
      const camera = (child = 'child', active = true) => <ContinuousDocumentMonitor sessionId="session" childId={child}
        active={active} localOcrPreviewPhase="homework_capture" />
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(camera()) })
      await advance(2000)
      const owns = vi.mocked(localApi.runDocumentMonitorOcr).mock.calls[0][4]!
      expect(owns()).toBe(true)
      await act(async () => {
        if (boundary === 'privacy') window.dispatchEvent(new Event('hsc-privacy-pause'))
        else view.rerender(boundary === 'camera' ? camera('child', false) : camera('sibling'))
      })
      expect(owns()).toBe(false)
    })

    // The 1280 × 720 feed is sampled at 320 × 180 by the mounted monitor.
    // Four cells contain illuminated ink, the rest can be in deep shadow.
    function worksheet(top: number, background = 6, handLeft?: number, print = true) {
      const width = 320, height = 180, data = new Uint8ClampedArray(width * height * 4)
      for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
        const lit = x >= 40 && x < 200 && y >= top && y < top + 30
        const ink = print && lit && x % 10 < 3 && y >= top + 5 && y < top + 23
        const hand = handLeft !== undefined && x >= handLeft && x < handLeft + 76 && y >= 80 && y < 164
        const value = ink ? 12 : lit ? 75 : background
        data.set(hand ? [163, 98, 63, 255] : [value, value, value, 255], (y * width + x) * 4)
      }
      return { width, height, data }
    }

    function readPixels(read: () => ReturnType<typeof worksheet>) {
      vi.mocked(frameMonitor.extractDocumentFrameFeatures).mockRestore()
      vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue({
        drawImage: vi.fn(), getImageData: read
      } as unknown as CanvasRenderingContext2D)
    }

    function exposureCamera() {
      const original = { width: { ideal: 1280 }, advanced: [{ focusMode: 'continuous' }] }
      let exposure = 0
      const video = {
        ...track,
        getSettings: () => ({ exposureCompensation: exposure, exposureMode: 'continuous' }),
        getConstraints: () => original,
        getCapabilities: () => ({ exposureCompensation: { min: -2, max: 2, step: .5 } }),
        applyConstraints: vi.fn(async (value: { advanced?: Array<{ exposureCompensation?: number }> }) => {
          exposure = value.advanced?.at(-1)?.exposureCompensation ?? exposure
        })
      }
      vi.mocked(navigator.mediaDevices.getUserMedia).mockResolvedValue({
        getTracks: () => [video], getVideoTracks: () => [video]
      } as unknown as MediaStream)
      return { video, original, value: () => exposure }
    }

    it.each(['privacy', 'unmount', 'pagehide', 'analysis paused'])('restores only the leased document exposure on %s', async boundary => {
      prepareWarmPreview()
      const camera = exposureCamera()
      let pixels = worksheet(30)
      readPixels(() => pixels)
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(1700)
      expect(camera.video.applyConstraints).not.toHaveBeenCalled()
      await advance(1300)
      expect(camera.value()).toBe(1)
      expect(camera.video.applyConstraints).toHaveBeenCalledWith({
        width: { ideal: 1280 }, advanced: [{ focusMode: 'continuous' }, { exposureCompensation: 1 }]
      })
      await advance(14_000)
      expect(camera.value()).toBe(2)
      expect(camera.video.applyConstraints).toHaveBeenCalledTimes(2)
      pixels = worksheet(30, 6, undefined, false)
      await act(async () => {
        if (boundary === 'unmount') view.unmount()
        else if (boundary === 'privacy') window.dispatchEvent(new Event('hsc-privacy-pause'))
        else if (boundary === 'pagehide') window.dispatchEvent(new Event('pagehide'))
        else view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="child" active analysisActive={false} localOcrPreviewPhase="homework_capture" />)
      })
      expect(camera.value()).toBe(0)
      expect(camera.video.applyConstraints).toHaveBeenLastCalledWith(camera.original)
      if (boundary === 'analysis paused') expect(stop).not.toHaveBeenCalled()
      else {
        expect(camera.video.enabled).toBe(false)
        expect(stop).toHaveBeenCalledOnce()
        expect(stop.mock.invocationCallOrder[0]).toBeGreaterThan(camera.video.applyConstraints.mock.invocationCallOrder.at(-1)!)
      }
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it.each(['adjusted', 'hung'])('never freezes the pre-adjustment fourth frame on a dim readable page (%s)', async mode => {
      const camera = exposureCamera()
      if (mode === 'hung') camera.video.applyConstraints.mockReturnValue(new Promise(() => {}))
      features = { ...features, brightness: 98, paperMeter: { paperLuma: 126, clipping: 0, sharpness: .8 } }
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(2150)
      expect(camera.video.applyConstraints).toHaveBeenCalledOnce()
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      if (mode === 'adjusted') {
        features = { ...features, brightness: 144, paperMeter: { paperLuma: 178, clipping: 0, sharpness: .8 } }
      }
      await advance(2200)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
    })

    it('waits for fresh pixels after automatic exposure and resumes formal OCR only on a stable clear sheet', async () => {
      const camera = exposureCamera()
      const bright = features
      features = { ...bright, brightness: 19.6, contrast: 14.4, paperRatio: 0,
        inkRegions: new Map([1, 2, 3, 4].map(i => [i, new Uint8Array(64).fill(2)])) }
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(2900)
      expect(camera.value()).toBe(1)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      features = { ...bright, brightness: 128 }
      await advance(900)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      await advance(3000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
    })

    it.each([
      [179, 133, 237, .11], [173, 137, 238, .13], [199, 104, 236, .11], [177, 144, 242, .21]
    ])('keeps dark print legible under mixed light (%i, %i, %i) without changing the raw camera', async (paperLuma, lowLuma, highLuma, clipping) => {
      const camera = exposureCamera()
      features = { ...features, brightness:101, paperMeter:{ paperLuma, lowLuma, highLuma, clipping, sharpness:.72 } }
      const view = await mount()
      await advance(3500)
      const video = view.getByLabelText('高拍仪实时画面')
      const filter = view.container.querySelector('filter')!
      expect(video.style.filter).toBe('url(#' + filter.id + ')')
      expect(view.getByText(/已提亮预览暗部/)).toBeTruthy()
      const values = filter.querySelector('feFuncR')!.getAttribute('tableValues')!.trim().split(/\s+/).map(Number)
      const display = (v:number) => {
        const position = v * (values.length - 1) / 255, left = Math.floor(position)
        return 255 * (values[left] + (values[Math.ceil(position)] - values[left]) * (position - left))
      }
      expect(display(0)).toBe(0)
      expect(display(32)).toBeLessThan(38)
      expect(display(lowLuma) - lowLuma).toBeGreaterThan(40)
      expect(display(paperLuma)).toBeGreaterThan(208)
      expect(display(highLuma)).toBeLessThan(252)
      expect(display(255)).toBe(255)
      expect(values.every((v,i) => i === 0 || v > values[i-1])).toBe(true)
      expect(camera.video.applyConstraints).not.toHaveBeenCalled()
    })

    it('shows an uneven shadow correction without brightening already white strokes or altering camera settings', async () => {
      const camera = exposureCamera()
      features = { ...features, brightness:92, paperMeter:{ paperLuma:196, lowLuma:88, highLuma:254, clipping:.25, sharpness:.81 } }
      const view = await mount()
      await advance(3500)
      const video = view.getByLabelText('高拍仪实时画面')
      const curve = view.container.querySelector('filter')!
      expect(video.style.filter).toBe('url(#' + curve.id + ')')
      const transfer = curve.firstElementChild!
      expect(transfer.localName).toBe('feComponentTransfer')
      expect(Array.from(transfer.children, node => node.localName)).toEqual(['feFuncR','feFuncG','feFuncB'])
      expect(view.getByText(/已提亮预览暗部/)).toBeTruthy()
      expect(camera.video.applyConstraints).not.toHaveBeenCalled()
      features = { ...features, paperMeter:{paperLuma:190, lowLuma:160, highLuma:213, clipping:0, sharpness:.7} }
      await advance(2600)
      expect(video.style.filter).toBe('')
    })

    it('uses the second exposure to retry an empty preview of the same shaded worksheet', async () => {
      const preview = prepareWarmPreview().mockImplementationOnce(async (...args) => ({
        ...warmPreview, text: '', question_count: 0, client_action_id: args[3]
      }))
      const camera = exposureCamera()
      const frames = [23, 31, 47].map(level => {
        const pixels = worksheet(30, 16)
        for (let i = 0; i < pixels.data.length; i++) if (pixels.data[i] === 75) pixels.data[i] = level
        return pixels
      })
      readPixels(() => frames[camera.value()])
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(5300)
      expect(camera.value()).toBe(1)
      expect(preview).toHaveBeenCalledOnce()
      expect(view.getByLabelText('本机待核对预览').textContent).toContain('这次未读出可核对的文字')
      await advance(25_000)
      expect(camera.value()).toBe(2)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(view.getByLabelText('本机待核对预览').textContent).toContain(warmPreview.text)
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it.each(['unsupported', 'manual', 'rejected', 'ignored', 'hung'])('keeps reading and respects privacy when exposure adjustment is %s', async cause => {
      const preview = prepareWarmPreview()
      const camera = exposureCamera()
      const pixels = worksheet(30)
      readPixels(() => pixels)
      if (cause === 'unsupported') Object.assign(camera.video, { getCapabilities: () => ({}) })
      if (cause === 'manual') Object.assign(camera.video, { getSettings: () => ({ exposureCompensation: 0, exposureMode: 'manual' }) })
      if (cause === 'rejected') camera.video.applyConstraints.mockRejectedValue(new Error('rejected'))
      if (cause === 'ignored') camera.video.applyConstraints.mockResolvedValue(undefined)
      if (cause === 'hung') camera.video.applyConstraints.mockReturnValue(new Promise(() => undefined))
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(15_000)
      expect(camera.value()).toBe(0)
      expect(preview).toHaveBeenCalledOnce()
      expect(camera.video.applyConstraints).toHaveBeenCalledTimes(cause === 'unsupported' || cause === 'manual' ? 0 : 1)
      await act(async () => { window.dispatchEvent(new Event('hsc-privacy-pause')) })
      if (cause === 'hung') expect(camera.video.enabled).toBe(false)
      await advance(1200)
      expect(stop).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('leaves track control untouched on a black frame, blank desk or a clear sheet', async () => {
      const camera = exposureCamera()
      let pixels = worksheet(300, 0)
      readPixels(() => pixels)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(3400)
      pixels = worksheet(30, 6, undefined, false)
      await advance(5000)
      pixels = worksheet(30, 210)
      await advance(5000)
      expect(camera.video.applyConstraints).not.toHaveBeenCalled()
    })

    it('restores an exposure acknowledged during privacy pause before stopping the old track', async () => {
      const camera = exposureCamera()
      const pending = deferred<void>()
      const apply = camera.video.applyConstraints.getMockImplementation()!
      camera.video.applyConstraints.mockImplementationOnce(async value => { await pending.promise; await apply(value) })
      const pixels = worksheet(30)
      readPixels(() => pixels)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(2700)
      expect(camera.video.applyConstraints).toHaveBeenCalledOnce()
      await act(async () => { window.dispatchEvent(new Event('hsc-privacy-pause')) })
      expect(camera.video.enabled).toBe(false)
      expect(stop).not.toHaveBeenCalled()
      await act(async () => pending.resolve())
      expect(camera.value()).toBe(0)
      expect(stop).toHaveBeenCalledOnce()
      expect(camera.video.applyConstraints).toHaveBeenLastCalledWith(camera.original)
    })

    it('does not overwrite a later manual exposure setting when the user turns on the lamp', async () => {
      const camera = exposureCamera()
      let pixels = worksheet(30)
      readPixels(() => pixels)
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(2700)
      expect(camera.value()).toBe(1)
      await camera.video.applyConstraints({ advanced: [{ exposureCompensation: -.5 }] })
      pixels = worksheet(30, 210)
      await advance(4500)
      await act(async () => view.unmount())
      expect(camera.value()).toBe(-.5)
      expect(stop).toHaveBeenCalledOnce()
    })

    it('uses visible ink for a partial preview when the whole frame fails both light gates', async () => {
      const preview = prepareWarmPreview()
      const pixels = worksheet(30)
      readPixels(() => pixels)
      const frame = frameMonitor.extractDocumentFrameFeatures(pixels)
      expect(frame.brightness).toBeLessThan(28)
      expect(frame.paperRatio).toBeLessThan(.1)
      const record = vi.fn().mockResolvedValue(undefined)
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        let view!: ReturnType<typeof render>
        await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
        await advance(3100)
        expect(preview).not.toHaveBeenCalled()
        expect(view.getByText('部分纸面可见')).toBeTruthy()
        await advance(1400)
        expect(preview).toHaveBeenCalledOnce()
        expect(view.getByLabelText('本机待核对预览').textContent).toContain(warmPreview.text)
        const event = record.mock.calls.map(([item]) => item).find(item => item.event === 'document.preview.region_ready')
        expect(event.details).toEqual({ count: 4, latency_ms: expect.any(Number) })
        expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
        expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
        expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
        expect(intervention).not.toHaveBeenCalled()
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it('reads fine print under a dim lamp and notices a single added vertical stroke without re-reading shadows', async () => {
      const preview = prepareWarmPreview()
      const pixels = worksheet(30, 18, undefined, false)
      const mark = (x: number, y: number) => pixels.data.set([11, 11, 11, 255], (y * 320 + x) * 4)
      for (let y = 30; y < 60; y++) for (let x = 40; x < 200; x++) {
        // Four cells of warm paper below the formal paper gate. Thin 1px
        // digits on the even rows/columns missed by a stride-two sampler.
        pixels.data.set([45, 36, 24, 255], (y * 320 + x) * 4)
        if ((x % 40 === 6 || x % 40 === 32) && y >= 36 && y <= 52) mark(x, y)
        if (x % 40 >= 14 && x % 40 <= 24 && y === 44) mark(x, y)
      }
      readPixels(() => pixels)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(22_000)
      expect(preview).toHaveBeenCalledOnce()
      for (let y = 38; y <= 50; y++) mark(60, y) // minus becomes plus
      await advance(2000)
      expect(preview).toHaveBeenCalledOnce()
      await advance(2500)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    // A hand holds the left edge down. Only a faint, narrow question number
    // is newly exposed. The whole-frame comparison does not see this stroke.
    function heldWorksheet(kind: 'covered' | 'revealed' | 'next', left = 48) {
      const width = 320, height = 180, data = new Uint8ClampedArray(width * height * 4)
      for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
        const printed = x >= 46 && x < 290 && (kind === 'next'
          ? x % 17 < 9 && y % 10 < 5 : x % 13 < 7 && y % 14 < 3)
        const number = kind === 'revealed' && ((x === left && y >= 34 && y <= 41) || (x === left + 3 && y === 41))
        const gray = number ? 120 : printed ? 40 : 202
        data.set(x < 42 ? [199, 151, 119, 255] : [gray, gray, gray, 255], 4 * (y * width + x))
      }
      return { width, height, data }
    }

    it.each(['revealed', 'next'] as const)('rechecks a faint question number on held paper without repeats or an obsolete shot (%s)', async target => {
      const preview = prepareWarmPreview()
      const sheets = { covered: heldWorksheet('covered'), revealed: heldWorksheet('revealed'), next: heldWorksheet('next') }
      let current: keyof typeof sheets = 'covered'
      readPixels(() => sheets[current])
      const images = { covered: 'b2xk', revealed: 'bmV3', next: 'cGFnZTI=' }
      vi.mocked(HTMLCanvasElement.prototype.toDataURL).mockImplementation(() => 'data:image/jpeg;base64,' + images[current])
      const before = frameMonitor.extractDocumentFrameFeatures(sheets.covered)
      const after = frameMonitor.extractDocumentFrameFeatures(sheets.revealed)
      expect(frameMonitor.contentChanged(before.contentFingerprint, after.contentFingerprint, 12)).toBe(false)
      expect(after.skinRatio).toBeGreaterThan(.1)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(23_000)
      expect(preview).toHaveBeenCalledOnce()
      current = 'revealed'
      await advance(2500)
      expect(preview).toHaveBeenCalledOnce()
      current = target
      await advance(4500)
      expect(preview.mock.calls.map(call => call[1])).toEqual([images.covered, images[target]])
      await advance(23_000)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
    })

    it('does not repeatedly capture a moving shadow in the same warm cell as a newly uncovered digit', async () => {
      const preview = prepareWarmPreview()
      let sheet = heldWorksheet('covered')
      const movement = [heldWorksheet('revealed'), heldWorksheet('revealed', 66)]
      readPixels(() => sheet)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(23_000)
      for (let i = 0; i < 16; i++) {
        sheet = movement[i % 2]
        await advance(500)
      }
      expect(preview).toHaveBeenCalledOnce()
      await advance(4000)
      expect(preview).toHaveBeenCalledTimes(2)
    })

    it('drops a warm reread when the number moves between the settled samples and the shutter', async () => {
      const preview = prepareWarmPreview()
      const old = heldWorksheet('covered'), exposed = heldWorksheet('revealed'), moved = heldWorksheet('revealed', 66)
      let visible = false, moveAtShutter = true, tick = -1
      readPixels(() => {
        if (!visible) return old
        const shutter = tick === Date.now()
        tick = Date.now()
        return shutter && moveAtShutter ? moved : exposed
      })
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(23_000)
      visible = true
      await advance(5000)
      expect(preview).toHaveBeenCalledOnce()
      moveAtShutter = false
      await advance(5000)
      expect(preview).toHaveBeenCalledTimes(2)
    })

    it('retries an empty partial read when the lamp brightens the same writing, then suppresses duplicates', async () => {
      const preview = prepareWarmPreview().mockImplementationOnce(async (...args) => ({
        ...warmPreview, text: '', question_count: 0, client_action_id: args[3]
      }))
      let pixels = worksheet(30, 8)
      readPixels(() => pixels)
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(25_000)
      expect(preview).toHaveBeenCalledOnce()
      expect(view.getByLabelText('本机待核对预览').textContent).toContain('这次未读出可核对的文字')
      expect(view.getByText(/光线改善后会自动重读/)).toBeTruthy()
      pixels = worksheet(30, 8)
      for (let i = 0; i < pixels.data.length; i++) if (pixels.data[i] === 75) pixels.data[i] = 104
      await advance(2400)
      expect(preview).toHaveBeenCalledOnce()
      await advance(24_000)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(view.getByLabelText('本机待核对预览').textContent).toContain(warmPreview.text)
      expect(view.queryByText(/光线改善后会自动重读/)).toBeNull()
      expect(view.getByText(/最近一次本机预览找到 2 道可能的题/)).toBeTruthy()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('reads through moving occlusion once and waits for newly visible stable ink before reading again', async () => {
      const preview = prepareWarmPreview()
      let frames = [worksheet(30, 207, 161), worksheet(30, 207, 242)]
      readPixels(() => frames[Math.floor(performance.now() / 500) % 2])
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(27_000)
      expect(preview).toHaveBeenCalledOnce()
      frames = [worksheet(0, 207, 161), worksheet(0, 207, 242)]
      await advance(2600)
      expect(preview).toHaveBeenCalledOnce()
      await advance(2000)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(preview.mock.calls[0][3]).not.toEqual(preview.mock.calls[1][3])
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('does not pool observations across a page change or accept a different frozen page', async () => {
      const preview = prepareWarmPreview()
      const first = worksheet(30), second = worksheet(90)
      let visible = first
      let lastTick = -1
      readPixels(() => {
        const tick = performance.now()
        if (lastTick === tick) return first // replace only the frozen JPEG's pixels
        lastTick = tick
        return visible
      })
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(2500)
      visible = second
      await advance(2100)
      expect(HTMLCanvasElement.prototype.toDataURL).not.toHaveBeenCalled()
      await advance(2800)
      expect(preview).not.toHaveBeenCalled()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('discards partial samples across a blank shadow, black frames and privacy pause', async () => {
      const preview = prepareWarmPreview()
      let pixels = worksheet(30)
      readPixels(() => pixels)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(2400)
      pixels = worksheet(30, 6, undefined, false)
      await advance(4100)
      pixels = worksheet(30)
      await advance(2300)
      pixels = worksheet(300, 0)
      await advance(2200)
      pixels = worksheet(30)
      await advance(2300)
      await act(async () => { window.dispatchEvent(new Event('hsc-privacy-pause')) })
      await advance(4200)
      expect(preview).not.toHaveBeenCalled()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('renders complementary saved page reads without granting a formal page', async () => {
      const preview = prepareWarmPreview().mockImplementationOnce(async (...args) => ({ ...warmPreview,
        page_draft: { page_token: args[9]!, anchor_preview_id: 'first', merged: true, frame_count: 2, reason: 'matched',
          lines: ['前帧读到第一道题', '当前读到第二道题'].map((text, index) => ({ text, status: index ? 'current' as const : 'historical' as const,
            conflict: false, preview_id: `source-${index}`, frame_sha256: 'a'.repeat(64), confidence: .96,
            original_polygon: [[0, 0], [1, 0], [1, .1], [0, .1]], canonical_polygon: [[0, 0], [1, 0], [1, .1], [0, .1]] })) } }))
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      expect(preview.mock.calls[0][9]).toMatch(/^[0-9a-f-]{36}$/)
      expect(view.getByText('前帧读到第一道题')).toBeTruthy()
      expect(view.getByText('当前读到第二道题')).toBeTruthy()
      expect(view.getByText('先前画面 ·')).toBeTruthy()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
    })

    it.each([['worksheet_photo_rows_v1','isolated_photo_and_local_ink',true],['worksheet_photo_rows_v1','old_mixed_sheet',false],['other_gate','isolated_photo_and_local_ink',false]] as const)(
      'labels cloud-only candidate handwriting without assigning a question for %s', async (gate, basis, visible) => {
        prepareWarmPreview().mockResolvedValueOnce({...warmPreview,cloud_vision_fallback:{
          status:'needs_review',privacy:{gate_version:gate,uploaded:'worksheet_photo_regions'},
          region_review:{rows:[{role:'unread',status:'cloud_only',reading:'14+15=30',reading_basis:basis}]},
        }})
        let view!: ReturnType<typeof render>
        await act(async () => { view=render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture"/>) })
        await advance(3000)
        expect(!!view.queryByRole('region',{name:'云端新读到的笔迹，题号待核对'})).toBe(visible)
        expect(!!view.queryByText('14+15=30')).toBe(visible)
        if (basis==='old_mixed_sheet') expect(view.getByText(/检测到 1 处未读清的笔迹/)).toBeTruthy()
        expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
        expect(voiceCaptureReference('session','child').question_reference).toBeNull()
      })

    it('rejects a draft returned for a different physical page group', async () => {
      prepareWarmPreview().mockResolvedValueOnce({ ...warmPreview, text: '错误页面不可显示', page_draft: {
        page_token: 'wrong-page', anchor_preview_id: 'other', merged: false, frame_count: 1, reason: 'unmatched', lines: []
      } })
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockRejectedValueOnce(new ApiError('source mismatch', 409))
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      expect(view.queryByText('错误页面不可显示')).toBeNull()
      expect(view.getByText(/暂未确认保存/)).toBeTruthy()
    })

    it('retains readable single-frame text when its geometry cannot be accumulated', async () => {
      prepareWarmPreview().mockImplementationOnce(async (...args) => ({ ...warmPreview, page_draft: {
        page_token: args[9]!, anchor_preview_id: 'first', merged: false, frame_count: 1, reason: 'geometry_unavailable', lines: []
      } }))
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      expect(view.getByText('待核对题目文字')).toBeTruthy()
      expect(view.getByText(/单独保留，未参与跨帧累计/)).toBeTruthy()
    })

    it('starts a different page group after sustained black video then resumes reading', async () => {
      const preview = prepareWarmPreview()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      const firstToken = preview.mock.calls[0][9], lit = { ...features }
      features = { ...features, brightness: 0, contrast: 0, paperRatio: 0 }
      await advance(2500)
      features = lit
      await advance(3500)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(preview.mock.calls[1][9]).not.toBe(firstToken)
    })

    it('keeps a warm voice inspection alive when the aborted automatic reader still owns the server lock', async () => {
      const preview = prepareWarmPreview().mockImplementationOnce(async (...args) => new Promise((_resolve, reject) => {
        args[4].addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
      })).mockRejectedValueOnce(new ApiError('DOCUMENT_OCR_BUSY', 409, 'DOCUMENT_OCR_BUSY'))
        .mockImplementationOnce(async (...args) => ({ ...warmPreview, client_action_id: args[3], inspection_turn_id: args[7],
          inspection_response_text: '本次已重新读取，请核对当前题目。' }))
      const resolve = vi.fn(), report = vi.fn()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'warm-busy', resolve, report }
      })))
      await advance(3000)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(resolve).not.toHaveBeenCalled()
      expect(report).not.toHaveBeenCalled()
      await advance(8000)
      expect(preview).toHaveBeenCalledTimes(3)
      expect(resolve).toHaveBeenCalledExactlyOnceWith(true)
      expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ page_status: 'partial_local_preview' }))
    })

    it('explains sustained near-black decoded frames and automatically recognizes the page when light returns', async () => {
      const preview = prepareWarmPreview()
      const litPage = { ...features, skinRatio: .01 }
      features = { ...features, brightness: .3, contrast: .5, paperRatio: 0, skinRatio: 0 }
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(600)
      expect(view.queryByText(/高拍仪画面接近全黑/)).toBeNull()
      const resolve = vi.fn()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'inspect-black', resolve }
      })))
      await advance(9000)
      expect(view.getByText(/高拍仪画面接近全黑.*增加桌面照明/)).toBeTruthy()
      expect(view.queryByText('等待放好书本或作业纸')).toBeNull()
      expect(view.queryByText('等待页面稳定')).toBeNull()
      expect((view.getByRole('button', { name: '检查当前页' }) as HTMLButtonElement).disabled).toBe(true)
      expect(resolve).toHaveBeenCalledExactlyOnceWith(false)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(preview).not.toHaveBeenCalled()
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(localApi.recordDocumentMonitorEvent).toHaveBeenCalledWith('session', 'no_page', expect.any(Number), expect.objectContaining({ brightness: .3 }))
      expect(intervention).not.toHaveBeenCalled()

      features = litPage
      await advance(3000)
      expect(view.queryByText(/高拍仪画面接近全黑/)).toBeNull()
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledTimes(1)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
    })

    it.each(['brief black frame', 'dark lettering with contrast', 'ordinary hand occlusion'] as const)('avoids a near-black alert for %s', async (scenario) => {
      const original = features
      features = scenario === 'brief black frame' ? { ...features, brightness: .5, contrast: 2, paperRatio: 0 }
        : scenario === 'dark lettering with contrast' ? { ...features, brightness: 7, contrast: 20 }
          : { ...features, brightness: 50, contrast: 4, skinRatio: .37 }
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" active />) })
      if (scenario === 'brief black frame') {
        await advance(600)
        features = original
      }
      await advance(2500)
      expect(view.queryByText(/高拍仪画面接近全黑/)).toBeNull()
    })

    const startDecodedBlackPaper = async () => {
      const lit = { ...features }
      features = { ...lit, brightness: 1, contrast: 0, paperRatio: 0, skinRatio: 0 }
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(30_000)
      expect(stop).not.toHaveBeenCalled()
      await advance(600)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledExactlyOnceWith('lease-document','document_monitor_sustained_black',expect.any(AbortSignal))
      return {lit, dark: { ...features }, view}
    }

    it('reopens the bound camera once for continuously decoded black frames and rearms after a readable page', async () => {
      const { lit, dark } = await startDecodedBlackPaper()
      await advance(2100)
      const media = vi.mocked(navigator.mediaDevices.getUserMedia)
      expect(media).toHaveBeenCalledTimes(2)
      expect(media.mock.calls[1][0]).toEqual(media.mock.calls[0][0])
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(intervention).not.toHaveBeenCalled()
      features = lit
      await advance(9_000)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalled()
      const readablePagePrompts = intervention.mock.calls.length
      features = dark
      await advance(30_600)
      await advance(2_100)
      expect(media).toHaveBeenCalledTimes(3)
      expect(intervention).toHaveBeenCalledTimes(readablePagePrompts)
    })

    it('keeps a dark room and an isolated bright flash in the same black-frame incident', async () => {
      const { lit, dark } = await startDecodedBlackPaper()
      await advance(2100)
      await advance(65_000)
      features = lit
      await advance(600)
      features = dark
      await advance(65_000)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(stop).toHaveBeenCalledTimes(1)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(intervention).not.toHaveBeenCalled()
    })

    it.each(['manual','devicechange'] as const)('stops timed retries after a failed black-frame reopen and accepts %s recovery', async action => {
      const { view } = await startDecodedBlackPaper()
      vi.mocked(navigator.mediaDevices.getUserMedia).mockRejectedValue(new DOMException('Unavailable','NotReadableError'))
      await advance(2100)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      await advance(125_000)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(view.getByText(/检查连接后，可点击/)).toBeTruthy()
      expect(intervention).not.toHaveBeenCalled()
      vi.mocked(navigator.mediaDevices.getUserMedia).mockResolvedValue(stream)
      await act(async () => {
        if (action === 'manual') fireEvent.click(view.getByRole('button',{name:'重新连接高拍仪'}))
        else mediaListeners.get('devicechange')?.()
      })
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(3)
    })

    it('honors a privacy pause while the black-frame reconnect awaits the lease release', async () => {
      const ack = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(ack.promise)
      await startDecodedBlackPaper()
      await advance(2100)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      act(() => { window.dispatchEvent(new CustomEvent('hsc-privacy-pause')) })
      await act(async () => { ack.resolve({lease_id:'lease-document',status:'released'}) })
      await advance(70_000)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
    })

    it('cannot open for a different paused child when the previous black-frame lease is finally released', async () => {
      const ack = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(ack.promise)
      const { view } = await startDecodedBlackPaper()
      const oldDeviceChange = mediaListeners.get('devicechange')
      expect(oldDeviceChange).toEqual(expect.any(Function))
      await advance(2100)
      vi.mocked(localApi.documentMonitorStatus).mockResolvedValue({
        session_id:'other-session', status:'paused', latest_event:null, latest_revision:null,
      })
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="other-session" childId="other-child" active />) })
      await act(async () => {
        oldDeviceChange?.()
        ack.resolve({lease_id:'lease-document',status:'released'})
      })
      await advance(70_000)
      expect(localApi.documentMonitorStatus).toHaveBeenCalledWith('other-session')
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(localApi.registerDevice).toHaveBeenCalledTimes(1)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(view.getByRole('button',{name:'继续高拍仪'})).toBeTruthy()
    })

    it('saves a single local review preview during stationary warm-color flicker without creating a formal revision', async () => {
      const preview = prepareWarmPreview()
      let samples = 0
      vi.mocked(frameMonitor.extractDocumentFrameFeatures).mockImplementation(() => ({ ...features,
        contentFingerprint: { width: 8, height: 8, pixels: new Uint8Array(64).fill(++samples % 2 ? 100 : 160) } }))
      const commit = vi.fn()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" onSavedRevision={commit}/>) })
      await advance(3000)
      expect(preview).toHaveBeenCalledOnce()
      expect(preview.mock.calls[0].slice(0, 6)).toEqual(['session', 'dGVzdA==', 7, expect.any(String), expect.any(AbortSignal), 'lease-document'])
      expect(view.getByLabelText('本机待核对预览').textContent).toContain('待核对题目文字')
      await advance(30_000)
      expect(preview).toHaveBeenCalledTimes(1)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(commit).not.toHaveBeenCalled()
      expect(intervention).not.toHaveBeenCalled()
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
    })

    it('lists a saved preview on remount and skips the same frame signature', async () => {
      const preview = prepareWarmPreview()
      const signature = createHash('sha256').update('test').digest('hex')
      const subtle = Object.getOwnPropertyDescriptor(crypto, 'subtle')
      Object.defineProperty(crypto, 'subtle', { configurable: true, value: {
        digest: async (_algorithm: string, bytes: Uint8Array) => Uint8Array.from(createHash('sha256').update(bytes).digest()).buffer
      } })
      vi.mocked(localApi.documentMonitorPreviews).mockResolvedValue({ items: [{ ...warmPreview, frame_signature: signature, generation: 6 }] })
      let view!: ReturnType<typeof render>
      try {
        await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
        await advance(3000)
        expect(view.getByLabelText('本机待核对预览').textContent).toContain('待核对题目文字')
        expect(preview).not.toHaveBeenCalled()
      } finally {
        if (subtle) Object.defineProperty(crypto, 'subtle', subtle)
        else Reflect.deleteProperty(crypto, 'subtle')
      }
    })

    it('uses one separate high-quality local read during fixed flicker, then saves a clear sheet normally', async () => {
      prepareWarmPreview()
      let dark = false
      const frames = [false, true].map(phase => {
        const width = 320, height = 180, data = new Uint8ClampedArray(width * height * 4)
        for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
          const ink = x >= 32 && x < 290 && x % 13 < 7 && y % 14 < 3
          const gray = ink ? 40 : phase && x >= 161 && x < 164 && y >= 91 && y < 94 ? 95 : 202
          data.set(x < 16 ? [199, 151, 119, 255] : [gray, gray, gray, 255], 4 * (y * width + x))
        }
        return { width, height, data }
      })
      readPixels(() => frames[Number(dark)])
      const reread = vi.spyOn(localApi, 'rereadFlickeringDocument').mockImplementation(async (_, image, generation, lease, id) => {
        expect(vi.mocked(HTMLCanvasElement.prototype.toDataURL).mock.lastCall).toEqual(['image/jpeg', .94])
        expect([image, generation, lease]).toEqual(['dGVzdA==', 7, 'lease-document'])
        const history = { ...warmPreview, history_reason: 'fixed_flicker' as const, client_action_id: id }
        vi.mocked(localApi.documentMonitorPreviews).mockResolvedValue({ items: [history] })
        return history
      })
      const review = vi.fn(), publish = vi.fn()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" active childId="child"
        localOcrPreviewPhase="homework_capture" onReviewRevision={review} onSavedRevision={publish} />) })
      for (let i = 0; i < 54; i++) {
        dark = !dark
        await advance(500)
      }
      expect(reread).toHaveBeenCalledOnce()
      expect(view.getByLabelText('本机待核对预览').textContent).toContain('局部闪动 · 高清复读')
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(review).not.toHaveBeenCalled()
      expect(publish).not.toHaveBeenCalled()
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
      await advance(2500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
      expect(publish).toHaveBeenCalledOnce()
    })

    it('keeps small edge noise as capture history without binding the answer to a live question', async () => {
      prepareWarmPreview()
      features = { ...features, skinRatio: .01, paperRatio: .72 }
      const review = vi.fn(), publish = vi.fn()
      const proto = frameMonitor.DocumentFrameMonitor.prototype
      const match = proto.matchesStableFrame
      const check = vi.spyOn(proto, 'matchesStableFrame').mockImplementation(function(this: frameMonitor.DocumentFrameMonitor, ...args) {
        return args[3] === true ? false : match.apply(this, args)
      })
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" active childId="child"
        localOcrPreviewPhase="homework_capture" onReviewRevision={review} onSavedRevision={publish} />) })
      await advance(4500)
      expect(check.mock.calls.filter(call => call[3] === 'submission')).toHaveLength(2)
      expect(localApi.archiveInterruptedDocument).toHaveBeenCalledExactlyOnceWith('session', artifact.artifact_id, 7, 'lease-document')
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(review).not.toHaveBeenCalled()
      expect(publish).not.toHaveBeenCalled()
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
    })

    it('saves new writing during slow cloud review and attaches the late result to the original row', async () => {
      const diagnostic = vi.fn().mockResolvedValue(undefined)
      vi.stubGlobal('desktop', {recordRendererDiagnostic: diagnostic})
      const saves = () => diagnostic.mock.calls.filter(([entry]) => entry.event === 'document.preview.saved')
      const delayed = deferred<Awaited<ReturnType<typeof localApi.createDocumentMonitorPreview>>>()
      const preview = prepareWarmPreview().mockReturnValueOnce(delayed.promise)
        .mockResolvedValueOnce({ ...warmPreview, preview_id: 'new-writing', text: '新写的算式' })
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      const original = preview.mock.calls[0]
      const receipt = { ...warmPreview, client_action_id: original[3], frame_signature: original[6] }
      const history = vi.mocked(localApi.documentMonitorPreviews)
      history.mockResolvedValue({ items: [{ ...receipt, frame_signature: 'f'.repeat(64) }] })
      await advance(5000)
      expect(view.queryByText(warmPreview.text)).toBeNull()
      history.mockResolvedValue({ items: [receipt] })
      await advance(5000)
      expect(view.getByText(warmPreview.text)).toBeTruthy()
      expect(saves()).toHaveLength(1)
      expect(localApi.resolveDocumentMonitorPreview).not.toHaveBeenCalled()
      const pixels = new Uint8Array(64).fill(210)
      pixels.fill(70,20,40)
      features = { ...features, contentFingerprint: { width: 8, height: 8, pixels } }
      await advance(21_000)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(original[4].aborted).toBe(false)
      const first = view.getByText(warmPreview.text).closest('details')!
      const newest = view.getByText('新写的算式').closest('details')!
      expect(view.getByLabelText('本机待核对预览').querySelector('details')).toBe(newest)
      await act(async () => { delayed.resolve({ ...receipt, cloud_vision_fallback: {
        status: 'needs_review', privacy: {gate_version:'worksheet_photo_rows_v1', uploaded:'worksheet_photo_regions'},
        region_review: { geometry:[{figure_label:'图4-9',question_number:3,printed_conditions:['两个正方形'],marks:[],visibility:'readable',status:'needs_review'}], rows: [{ role: 'work', local_text: '8 + 4 = 13', reading:'8 - 4 = 13',
        status:'conflicts', local_disputed: true }] }
      } }) })
      expect(saves()).toHaveLength(2)
      expect(first.textContent).toContain('图4-9')
      expect(newest.textContent).not.toContain('图4-9')
      expect(first.querySelector('[aria-label="本次云端复读"]')).toBeTruthy()
      expect(newest.querySelector('[aria-label="本次云端复读"]')).toBeNull()
      expect(view.getByLabelText('本机待核对预览').querySelector('details')).toBe(newest)
    })

    it('keeps a named inspection pending when an earlier worksheet photo finishes cloud review', async () => {
      type Preview = Awaited<ReturnType<typeof localApi.createDocumentMonitorPreview>>
      const automatic = deferred<Preview>(), inspection = deferred<Preview>()
      const post = prepareWarmPreview().mockReturnValueOnce(automatic.promise).mockReturnValueOnce(inspection.promise)
      const resolve = vi.fn(), report = vi.fn()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      const original = post.mock.calls[0]
      const receipt = { ...warmPreview, client_action_id: original[3], frame_signature: original[6] }
      vi.mocked(localApi.documentMonitorPreviews).mockResolvedValue({ items: [receipt] })
      await advance(5000)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'read-the-next-question', resolve, report }
      })))
      await advance(3500)
      expect(post).toHaveBeenCalledTimes(2)
      const named = post.mock.calls[1]
      await act(async () => { automatic.resolve({ ...receipt, cloud_vision_fallback: { status:'unchanged' } }) })
      expect(named[4].aborted).toBe(false)
      expect(report).not.toHaveBeenCalled()
      await act(async () => { inspection.resolve({ ...warmPreview, preview_id:'current-inspection',
        client_action_id:named[3], inspection_turn_id:named[7],inspection_response_text:'刚才写的第二行。' }) })
      expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({preview_id:'current-inspection'}))
      expect(localApi.resolveDocumentMonitorPreview).not.toHaveBeenCalled()
    })

    it('saves a different settled paper during slow formal OCR without resending the stationary page', async () => {
      const formal = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(formal.promise)
      const local = prepareWarmPreview()
      const pixels = new Uint8Array(64).fill(180)
      features = { ...features, paperRatio:.72,skinRatio:.01, contentFingerprint:{width:8,height:8,pixels} }
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(16_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(local).not.toHaveBeenCalled()
      features = { ...features,
        fingerprint: Uint8Array.from({length:48},(_,i) => i%2 ? 80 : 200),
        contentFingerprint:{width:8,height:8,pixels:Uint8Array.from(pixels,(_,i) => i%2 ? 65 : 170)} }
      await advance(8_000)
      expect(local).toHaveBeenCalledOnce()
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.resolveDocumentMonitorPreview).not.toHaveBeenCalled()
      await act(async () => { formal.resolve(artifact) })
    })

    it('records a changed settled paper and new handwriting in the same observation generation', async () => {
      const preview = prepareWarmPreview()
      preview.mockResolvedValueOnce(warmPreview).mockResolvedValueOnce({ ...warmPreview, preview_id: 'after-writing' })
        .mockResolvedValueOnce({ ...warmPreview, preview_id: 'turned-paper' })
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      expect(preview).toHaveBeenCalledTimes(1)
      const pixels = new Uint8Array(64).fill(210)
      pixels.fill(70, 20, 40)
      features = { ...features, contentFingerprint: { width: 8, height: 8, pixels } }
      await advance(21_000)
      expect(preview).toHaveBeenCalledTimes(2)
      features = { ...features, fingerprint: new Uint8Array(48).fill(151) }
      await advance(21_000)
      expect(preview).toHaveBeenCalledTimes(3)
      expect(preview.mock.calls.map(call => call[2])).toEqual([7, 7, 7])
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('rereads a settled warm page after five minutes even when no content change was detected', async () => {
      const preview = prepareWarmPreview()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      expect(preview).toHaveBeenCalledTimes(1)
      await advance(295_000)
      expect(preview).toHaveBeenCalledTimes(1)
      await advance(7000)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(preview.mock.calls[1][3]).not.toBe(preview.mock.calls[0][3])
      expect(preview.mock.calls[1][9]).toBe(preview.mock.calls[0][9])
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('records bounded preview start, save and periodic stages without page content or identities', async () => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      const record = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        const preview = prepareWarmPreview()
        await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
        await advance(305_000)
        const entries = record.mock.calls.map(([entry]) => entry).filter(entry => entry.event.startsWith('document.preview.') && entry.event !== 'document.preview.page_boundary')
        expect(entries.map(entry => entry.event)).toEqual(['document.preview.started', 'document.preview.saved',
          'document.preview.refresh_due', 'document.preview.started', 'document.preview.saved'])
        expect(entries.every(entry => Object.keys(entry.details).every(key => ['latency_ms', 'count'].includes(key)))).toBe(true)
        const output = JSON.stringify(entries)
        for (const privateValue of [warmPreview.text, 'dGVzdA==', 'lease-document', preview.mock.calls[0][3], preview.mock.calls[0][9]]) {
          expect(output).not.toContain(privateValue)
        }
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it('keeps broad scene changes in the candidate domain and records them separately from token creation', async () => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      const record = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        const preview = prepareWarmPreview()
        await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
        await advance(3000)
        const fingerprint = new Uint8Array(48).fill(140)
        for (const index of [0, 1, 2, 8, 9, 10, 16, 17, 18, 4, 5, 12, 13, 24, 25, 32, 33]) fingerprint[index] = 220
        features = { ...features, fingerprint }
        await advance(23_000)
        const entries = record.mock.calls.map(([entry]) => entry).filter(entry => entry.event === 'document.preview.page_boundary')
        expect(entries.map(entry => entry.details.preview_boundary_reason)).toEqual(['initial'])
        const scene = record.mock.calls.map(([entry]) => entry).filter(entry => entry.event === 'document.preview.scene_change')
        expect(scene).toHaveLength(1)
        expect(scene[0].details).toMatchObject({ preview_scene_reason: 'broad_spatial_change', strong_cells: 17, quadrants: 3,
          exposure_offset_abs: 0, missing_elapsed_ms: 0, scene_elapsed_ms: 0 })
        expect(preview).toHaveBeenCalledTimes(2)
        expect(preview.mock.calls[1][9]).toBe(preview.mock.calls[0][9])
        const output = JSON.stringify([...entries, ...scene])
        for (const value of [warmPreview.text, 'dGVzdA==', 'lease-document', preview.mock.calls[0][3], preview.mock.calls[0][9]]) {
          expect(output).not.toContain(value)
        }
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it.each(['verified', 'text_identity_unconfirmed', 'conflicting_page', 'text_only', 'wrong_action'])('leaves draft grouping to the backend after %s scene evidence', async status => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      const record = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        const preview = prepareWarmPreview().mockResolvedValueOnce(warmPreview)
          .mockImplementationOnce(async (...args) => ({ ...warmPreview, preview_id: 'next-candidate',
            client_action_id: status === 'wrong_action' ? 'another-action' : args[3], page_draft: {
            page_token: args[9]!, anchor_preview_id: status === 'conflicting_page' ? 'new-backend-anchor' : 'first-anchor',
            merged: status === 'verified' || status === 'text_only' || status === 'wrong_action', frame_count: status === 'verified' ? 2 : 1,
            reason: status === 'conflicting_page' ? 'conflicting_page' : status === 'verified' ? 'merged' : 'insufficient_anchors',
            alignment_method: status === 'text_only' ? undefined : 'local_orb_v1',
            registration: status === 'text_only' ? undefined : { method: 'local_orb_v1', status: status === 'wrong_action' ? 'verified' : status }, lines: []
          } }))
        await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
        await advance(3000)
        const fingerprint = new Uint8Array(48).fill(140)
        for (const index of [0, 1, 2, 8, 9, 10, 16, 17, 18, 4, 5, 12, 13, 24, 25, 32, 33]) fingerprint[index] = 220
        features = { ...features, fingerprint }
        await advance(23_000)
        expect(preview).toHaveBeenCalledTimes(2)
        expect(preview.mock.calls[1][9]).toBe(preview.mock.calls[0][9])
        const scene = record.mock.calls.map(([entry]) => entry).filter(entry => entry.event === 'document.preview.scene_change')
        expect(scene.map(entry => entry.details.preview_scene_reason)).toEqual(status === 'verified'
          ? ['broad_spatial_change', 'registered'] : ['broad_spatial_change'])
        expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
        expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it.each(['saved', 'retired', 'source_blocked'] as const)('records a closed unknown-to-%s recovery stage', async outcome => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      const record = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        prepareWarmPreview().mockRejectedValueOnce(new Error('PRIVATE_TRANSPORT_DETAIL'))
        if (outcome === 'source_blocked') {
          vi.mocked(localApi.resolveDocumentMonitorPreview).mockRejectedValueOnce(new ApiError('PRIVATE_SCOPE_DETAIL', 409, 'DOCUMENT_PREVIEW_SOURCE_CHANGED'))
        } else if (outcome === 'saved') {
          vi.mocked(localApi.resolveDocumentMonitorPreview).mockImplementationOnce(async (_session, actionId, generation, _lease, phase) => ({
            status: 'saved', client_action_id: actionId, generation, phase, preview: { ...warmPreview, client_action_id: actionId }
          }))
        }
        await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
        await advance(3000)
        const entries = record.mock.calls.map(([entry]) => entry).filter(entry => entry.event.startsWith('document.preview.') && entry.event !== 'document.preview.page_boundary')
        expect(entries.map(entry => entry.event)).toEqual(['document.preview.started', 'document.preview.unconfirmed', `document.preview.resolve_${outcome}`])
        expect(entries.every(entry => Object.keys(entry.details).every(key => ['latency_ms', 'count', 'error_code'].includes(key)))).toBe(true)
        expect(entries[1].details.error_code).toBe('DOCUMENT_PREVIEW_RESULT_UNCONFIRMED')
        expect(JSON.stringify(entries)).not.toMatch(/PRIVATE_|dGVzdA|待核对|lease-document|client_action_id|page_token|child_id/)
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it('eventually rereads settled warm pixels whose change decision flickers around the saved page', async () => {
      const preview = prepareWarmPreview()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      let samples = 0
      vi.mocked(frameMonitor.extractDocumentFrameFeatures).mockImplementation(() => ({ ...features,
        contentFingerprint: { width: 8, height: 8, pixels: new Uint8Array(64).fill(++samples % 2 ? 210 : 160) } }))
      await advance(30_000)
      expect(preview).toHaveBeenCalledTimes(1)
      await advance(275_000)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it.each([false, true])('can capture visible text after a longer stationary high-warm scene (dim: %s)', async dim => {
      const preview = prepareWarmPreview()
      features = { ...features, skinRatio: .35, ...(dim ? { brightness: 62, contrast: 6, dimPaperWithInk: true } : {}) }
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(2800)
      expect(preview).not.toHaveBeenCalled()
      await advance(1600)
      expect(preview).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('waits for an atomic retirement receipt before retrying changed pixels after a sustained blackout', async () => {
      const delayed = deferred<typeof warmPreview>()
      const preview = prepareWarmPreview().mockReturnValueOnce(delayed.promise)
      const resolution = deferred<Awaited<ReturnType<typeof localApi.resolveDocumentMonitorPreview>>>()
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockReturnValueOnce(resolution.promise)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      const lit = { ...features }
      features = { ...features, brightness: 0, contrast: 0, paperRatio: 0 }
      await advance(2000)
      expect(preview.mock.calls[0][4].aborted).toBe(true)
      await act(async () => { delayed.reject(new DOMException('cancelled', 'AbortError')) })
      features = { ...lit, fingerprint: new Uint8Array(48).fill(151) }
      await advance(305_000)
      expect(preview).toHaveBeenCalledTimes(1)
      const original = preview.mock.calls[0]
      expect(localApi.resolveDocumentMonitorPreview).toHaveBeenCalledExactlyOnceWith('session', original[3], 7,
        'lease-document', 'homework_capture', original[9], expect.any(AbortSignal), undefined)
      expect(vi.mocked(localApi.resolveDocumentMonitorPreview).mock.calls[0][6].aborted).toBe(false)
      await act(async () => { resolution.resolve({ status: 'retired', client_action_id: original[3], generation: 7, phase: 'homework_capture' }) })
      await advance(4000)
      expect(preview).toHaveBeenCalledTimes(2)
      await advance(30_000)
      expect(preview).toHaveBeenCalledTimes(2)
    })

    it('retries identical fresh pixels only after the lost original action is retired', async () => {
      const preview = prepareWarmPreview().mockRejectedValueOnce(new Error('response lost'))
      const resolution = deferred<Awaited<ReturnType<typeof localApi.resolveDocumentMonitorPreview>>>()
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockReturnValueOnce(resolution.promise)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(25_000)
      expect(preview).toHaveBeenCalledTimes(1)
      const action = preview.mock.calls[0][3]
      await act(async () => { resolution.resolve({ status: 'retired', client_action_id: action, generation: 7, phase: 'homework_capture' }) })
      await advance(4000)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(preview.mock.calls[1][3]).not.toBe(action)
    })

    it('recovers an exact saved action even if recent history does not include it', async () => {
      const preview = prepareWarmPreview().mockRejectedValueOnce(new Error('response lost'))
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockImplementationOnce(async (_session, actionId, generation, _lease, phase) => ({
        status: 'saved', client_action_id: actionId, generation, phase, preview: { ...warmPreview, client_action_id: actionId }
      }))
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(25_000)
      expect(preview).toHaveBeenCalledTimes(1)
      expect(view.getByLabelText('本机待核对预览').textContent).toContain('待核对题目文字')
      expect(view.queryByText(/暂未确认保存/)).toBeNull()
    })

    it('keeps changed pixels blocked after scope rejection instead of polling or replaying', async () => {
      const preview = prepareWarmPreview().mockRejectedValueOnce(new Error('response lost'))
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockRejectedValue(new ApiError('source changed', 409, 'DOCUMENT_PREVIEW_SOURCE_CHANGED'))
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      features = { ...features, fingerprint: new Uint8Array(48).fill(151) }
      await advance(305_000)
      expect(preview).toHaveBeenCalledTimes(1)
      expect(localApi.resolveDocumentMonitorPreview).toHaveBeenCalledTimes(1)
    })

    it('rejects a retirement receipt for a different original action', async () => {
      const preview = prepareWarmPreview().mockRejectedValueOnce(new Error('response lost'))
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockResolvedValue({
        status: 'retired', client_action_id: 'another-action', generation: 7, phase: 'homework_capture'
      })
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      features = { ...features, fingerprint: new Uint8Array(48).fill(151) }
      await advance(305_000)
      expect(preview).toHaveBeenCalledTimes(1)
    })

    it('rechecks a transiently unavailable retirement without resending the unresolved frame', async () => {
      const preview = prepareWarmPreview().mockRejectedValueOnce(new Error('response lost'))
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockRejectedValueOnce(new Error('readback unavailable'))
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(21_000)
      expect(preview).toHaveBeenCalledTimes(1)
      expect(localApi.resolveDocumentMonitorPreview).toHaveBeenCalledTimes(1)
      await advance(5000)
      expect(localApi.resolveDocumentMonitorPreview).toHaveBeenCalledTimes(2)
      expect(preview).toHaveBeenCalledTimes(2)
    })

    it('keeps exact recovered text when an earlier empty recent-history read arrives later', async () => {
      const preview = prepareWarmPreview().mockRejectedValueOnce(new Error('response lost'))
      const history = deferred<Awaited<ReturnType<typeof localApi.documentMonitorPreviews>>>()
      vi.mocked(localApi.documentMonitorPreviews).mockResolvedValueOnce({ items: [] }).mockReturnValueOnce(history.promise)
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockImplementationOnce(async (_session, actionId, generation, _lease, phase) => ({
        status: 'saved', client_action_id: actionId, generation, phase, preview: { ...warmPreview, client_action_id: actionId }
      }))
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      expect(view.getByLabelText('本机待核对预览').textContent).toContain('待核对题目文字')
      await act(async () => { history.resolve({ items: [] }) })
      expect(view.getByLabelText('本机待核对预览').textContent).toContain('待核对题目文字')
      expect(preview).toHaveBeenCalledTimes(1)
    })

    it('ignores a retirement response from the old child and aborts its readback', async () => {
      const preview = prepareWarmPreview().mockRejectedValueOnce(new Error('response lost'))
      const resolution = deferred<Awaited<ReturnType<typeof localApi.resolveDocumentMonitorPreview>>>()
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockReturnValueOnce(resolution.promise)
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      const original = preview.mock.calls[0]
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="other" active localOcrPreviewPhase="homework_capture" />) })
      expect(vi.mocked(localApi.resolveDocumentMonitorPreview).mock.calls[0][6].aborted).toBe(true)
      await act(async () => { resolution.resolve({ status: 'retired', client_action_id: original[3], generation: 7, phase: 'homework_capture' }) })
      expect(view.queryByText('待核对题目文字')).toBeNull()
      expect(preview).toHaveBeenCalledTimes(1)
    })

    it('does not start a local preview outside the homework preview scope', async () => {
      const preview = prepareWarmPreview()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(4000)
      expect(localApi.documentMonitorPreviews).not.toHaveBeenCalled()
      expect(preview).not.toHaveBeenCalled()
    })

    it.each([false, true])('keeps a delayed frame hash bound to its inspection owner (scope changes: %s)', async (changeScope) => {
      const preview = prepareWarmPreview()
      const hash = deferred<ArrayBuffer>()
      const resolve = vi.fn(), report = vi.fn()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      expect(preview).toHaveBeenCalledTimes(1)
      vi.spyOn(crypto.subtle, 'digest').mockReturnValueOnce(hash.promise)
      preview.mockImplementationOnce(async (_session, _image, _generation, actionId, _signal, _lease, _signature, inspectionTurnId) =>
        ({ ...warmPreview, preview_id: 'hashed-current', inspection_turn_id: inspectionTurnId,
          inspection_response_text: '这次画面中的读值', client_action_id: actionId }))
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'hash-owned', resolve, report }
      })))
      await advance(3000)
      expect(preview).toHaveBeenCalledTimes(1)
      expect(report).not.toHaveBeenCalled()
      if (changeScope) {
        await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="other" active localOcrPreviewPhase="homework_capture" />) })
      }
      await act(async () => { hash.resolve(Uint8Array.from(createHash('sha256').update('test').digest()).buffer as ArrayBuffer) })
      if (changeScope) {
        expect(preview.mock.calls.some(call => call[7] === 'hash-owned')).toBe(false)
        expect(report).not.toHaveBeenCalled()
      } else {
        expect(preview.mock.calls[1][7]).toBe('hash-owned')
        expect(report).toHaveBeenCalledExactlyOnceWith({ preview_id: 'hashed-current', page_status: 'partial_local_preview', response_text: '这次画面中的读值' })
      }
    })

    it('reads a new warm frame for the owning inspect command and does not reuse historical OCR', async () => {
      const preview = prepareWarmPreview()
      const spoken = '刚才只读到一部分，请说出你想问的题号。'
      preview.mockImplementationOnce(async () => warmPreview)
        .mockImplementationOnce(async (_session, _image, _generation, actionId, _signal, _lease, _signature, inspectionTurnId) =>
          ({ ...warmPreview, preview_id: 'fresh-current', inspection_turn_id: inspectionTurnId, inspection_response_text: spoken, client_action_id: actionId }))
      const resolve = vi.fn(), report = vi.fn()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      expect(preview).toHaveBeenCalledTimes(1)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'inspect-current', resolve, report }
      })))
      await advance(1000)
      expect(report).not.toHaveBeenCalled()
      expect(preview).toHaveBeenCalledTimes(1)
      await advance(1500)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(preview.mock.calls[1][7]).toBe('inspect-current')
      expect(report).toHaveBeenCalledExactlyOnceWith({ preview_id: 'fresh-current', page_status: 'partial_local_preview', response_text: spoken })
      const receipt = partialDocumentInspectionReceipt(report.mock.calls[0][0])
      expect(receipt).toEqual({ output: { preview_id: 'fresh-current', page_status: 'partial_local_preview' },
        recordedResponse: '这次已在本机试读，纸面文字仍需核对。' })
      expect(JSON.stringify(receipt)).not.toContain(spoken)
      expect(resolve).toHaveBeenCalledExactlyOnceWith(true)
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
    })

    it.each([{ recovery: 'resolve_saved', consumerThrows: false }, { recovery: 'history_hit_saved', consumerThrows: false },
      { recovery: 'resolve_saved', consumerThrows: true }])('settles the interrupted owning inspection unavailable after $recovery (consumer throws: $consumerThrows) and lets a new turn read current pixels', async ({ recovery, consumerThrows }) => {
      const original = deferred<typeof warmPreview>()
      const next = deferred<Awaited<ReturnType<typeof localApi.createDocumentMonitorPreview>>>()
      const preview = prepareWarmPreview().mockReturnValueOnce(original.promise).mockReturnValueOnce(next.promise)
      const recovered = deferred<Awaited<ReturnType<typeof localApi.resolveDocumentMonitorPreview>>>()
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockReturnValueOnce(recovered.promise)
      const savedOriginal = () => ({ ...warmPreview, preview_id: 'historical-interrupted-A', text: '已保存的旧画面A',
        client_action_id: preview.mock.calls[0][3] })
      if (recovery === 'history_hit_saved') vi.mocked(localApi.documentMonitorPreviews)
        .mockResolvedValueOnce({ items: [] }).mockImplementationOnce(async () => ({ items: [savedOriginal()] }))
      const oldResolve = vi.fn(() => { if (consumerThrows) throw new Error('inspection consumer unavailable') })
      const oldReport = vi.fn(), nextResolve = vi.fn(), nextReport = vi.fn()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(700)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'interrupted-turn-A', resolve: oldResolve, report: oldReport }
      })))
      await advance(2400)
      expect(preview).toHaveBeenCalledOnce()
      const oldCall = preview.mock.calls[0]
      features = { ...features, fingerprint: new Uint8Array(48).fill(151) }
      await advance(600)
      expect(oldCall[4].aborted).toBe(true)
      await act(async () => { original.reject(new DOMException('Aborted', 'AbortError')) })
      if (recovery === 'resolve_saved') await act(async () => { recovered.resolve({
        status: 'saved', client_action_id: oldCall[3], generation: 7, phase: 'homework_capture', preview: savedOriginal()
      }) })
      expect(oldResolve).toHaveBeenCalledExactlyOnceWith(false)
      expect(oldReport).not.toHaveBeenCalled()
      expect(view.getByLabelText('本机待核对预览').textContent).toContain('已保存的旧画面A')
      await advance(2500)
      expect(preview).toHaveBeenCalledOnce()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'fresh-turn-B', resolve: nextResolve, report: nextReport }
      })))
      await advance(2500)
      expect(preview).toHaveBeenCalledTimes(2)
      expect(preview.mock.calls[1][7]).toBe('fresh-turn-B')
      expect(preview.mock.calls[1][9]).toBe(oldCall[9])
      if (recovery === 'history_hit_saved') await act(async () => { recovered.resolve({
        status: 'saved', client_action_id: oldCall[3], generation: 7, phase: 'homework_capture', preview: savedOriginal()
      }) })
      expect(nextResolve).not.toHaveBeenCalled()
      expect(nextReport).not.toHaveBeenCalled()
      const nextCall = preview.mock.calls[1]
      await act(async () => { next.resolve({ ...warmPreview, preview_id: 'current-B', client_action_id: nextCall[3],
        inspection_turn_id: 'fresh-turn-B', inspection_response_text: '这是当前B画面的试读。' }) })
      expect(oldResolve).toHaveBeenCalledExactlyOnceWith(false)
      expect(oldReport).not.toHaveBeenCalled()
      expect(nextResolve).toHaveBeenCalledExactlyOnceWith(true)
      expect(nextReport).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ preview_id: 'current-B' }))
      expect(preview.mock.calls.map(call => call[7])).toEqual(['interrupted-turn-A', 'fresh-turn-B'])
    })

    it.each(['phase', 'child', 'session', 'lease'] as const)('ignores a late interrupted inspection recovery after %s changes without settling the new owner', async boundary => {
      const original = deferred<typeof warmPreview>()
      const next = deferred<Awaited<ReturnType<typeof localApi.createDocumentMonitorPreview>>>()
      const preview = prepareWarmPreview().mockReturnValueOnce(original.promise).mockReturnValueOnce(next.promise)
      const recovered = deferred<Awaited<ReturnType<typeof localApi.resolveDocumentMonitorPreview>>>()
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockReturnValueOnce(recovered.promise)
      const oldResolve = vi.fn(), nextResolve = vi.fn(), nextReport = vi.fn()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(700)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { cancelable: true,
        detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'old-scope-turn', resolve: oldResolve } })))
      await advance(2400)
      const oldCall = preview.mock.calls[0]
      features = { ...features, fingerprint: new Uint8Array(48).fill(151) }
      await advance(600)
      await act(async () => { original.reject(new DOMException('Aborted', 'AbortError')) })
      const phase = boundary === 'phase' ? 'study' : 'homework_capture'
      const nextSession = boundary === 'session' ? 'next-session' : 'session'
      await act(async () => {
        if (boundary === 'lease') trackListeners.get('ended')?.()
        else view.rerender(<ContinuousDocumentMonitor sessionId={nextSession} childId={boundary === 'child' ? 'next-child' : 'child'} active localOcrPreviewPhase={phase} />)
      })
      await advance(boundary === 'lease' ? 2700 : 700)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { cancelable: true,
        detail: { sessionId: nextSession, action: 'inspect', inspectionTurnId: 'new-scope-turn', resolve: nextResolve, report: nextReport } })))
      await advance(2400)
      expect(preview).toHaveBeenCalledTimes(boundary === 'lease' ? 1 : 2)
      await act(async () => { recovered.resolve({ status: 'saved', client_action_id: oldCall[3], generation: 7,
        phase: 'homework_capture', preview: { ...warmPreview, client_action_id: oldCall[3], text: '旧scope文字不能结束新请求' } }) })
      expect(oldResolve).toHaveBeenCalledExactlyOnceWith(false)
      expect(nextResolve).not.toHaveBeenCalled()
      expect(nextReport).not.toHaveBeenCalled()
      if (boundary === 'lease') await advance(2500)
      expect(preview).toHaveBeenCalledTimes(2)
      const nextCall = preview.mock.calls[1]
      await act(async () => { next.resolve({ ...warmPreview, phase, client_action_id: nextCall[3],
        inspection_turn_id: 'new-scope-turn', inspection_response_text: '新scope当前文字。' }) })
      expect(nextResolve).toHaveBeenCalledExactlyOnceWith(true)
      expect(nextReport).toHaveBeenCalledOnce()
    })

    it('rechecks stable homework once promptly after a busy reader without looping on repeated conflicts', async () => {
      const busy = new ApiError('DOCUMENT_OCR_BUSY', 409, 'DOCUMENT_OCR_BUSY')
      vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(busy).mockRejectedValueOnce(busy)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(2500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      await advance(5500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      await advance(9000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      await advance(6500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(3)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
    })

    it('lets automatic preview OCR finish before submitting a fresh stable page to the same reader', async () => {
      const result = deferred<typeof warmPreview>()
      const preview = prepareWarmPreview().mockReturnValueOnce(result.promise)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3500)
      expect(preview).toHaveBeenCalledOnce()
      features = { ...features, skinRatio: .01 }
      await advance(2500)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(preview.mock.calls[0][4]?.aborted).toBe(false)
      await act(async () => { result.resolve(warmPreview) })
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      await advance(1000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
    })

    it('never submits a previously clear frame when the page is covered before the preview finishes', async () => {
      const result = deferred<typeof warmPreview>()
      const preview = prepareWarmPreview().mockReturnValueOnce(result.promise)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3500)
      expect(preview).toHaveBeenCalledOnce()
      features = { ...features, skinRatio: .01 }
      await advance(2500)
      features = { ...features, skinRatio: .35 }
      await advance(500)
      await act(async () => { result.resolve(warmPreview) })
      await advance(5000)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      features = { ...features, skinRatio: .01 }
      await advance(2500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
    })

    it('does not let a missing preview receipt block a stable worksheet indefinitely', async () => {
      const result = deferred<typeof warmPreview>()
      const preview = prepareWarmPreview().mockReturnValueOnce(result.promise)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3500)
      expect(preview).toHaveBeenCalledOnce()
      features = { ...features, skinRatio: .01 }
      await advance(13_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
      await act(async () => { result.resolve(warmPreview) })
      await advance(1000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
    })

    it('keeps a warm inspection exclusive when the camera then sees a formally stable clear page', async () => {
      const decisions = vi.spyOn(frameMonitor.DocumentFrameMonitor.prototype, 'observeFreshFrame')
      const result = deferred<typeof warmPreview & { inspection_turn_id: string; inspection_response_text: string; client_action_id: string }>()
      const preview = prepareWarmPreview().mockReturnValueOnce(result.promise)
      const resolve = vi.fn(), report = vi.fn()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(700)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'inspect-warm-to-clear', resolve, report }
      })))
      await advance(500)
      features = { ...features, skinRatio: .01 }
      await advance(2100)
      expect(decisions.mock.results.some(result => result.value?.state === 'stable' && result.value.captureRecommended)).toBe(true)
      expect(preview).toHaveBeenCalledExactlyOnceWith('session', expect.any(String), 7, expect.any(String), expect.any(AbortSignal),
        'lease-document', expect.any(String), 'inspect-warm-to-clear', 'homework_capture', expect.any(String))
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(report).not.toHaveBeenCalled()

      const spoken = '我从当前画面试读到这段文字：「待核对题目文字」。请和纸上的原题核对。'
      await act(async () => { result.resolve({ ...warmPreview, inspection_turn_id: 'inspect-warm-to-clear',
        inspection_response_text: spoken, client_action_id: preview.mock.calls[0][3] }) })
      expect(report).toHaveBeenCalledExactlyOnceWith({ preview_id: 'local-preview', page_status: 'partial_local_preview', response_text: spoken })
      expect(resolve).toHaveBeenCalledExactlyOnceWith(true)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()

      await advance(500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
    })

    it('does not speak a partial result for a different command or after privacy pauses', async () => {
      const delayed = deferred<typeof warmPreview & { inspection_turn_id: string; inspection_response_text: string; client_action_id: string }>()
      const preview = prepareWarmPreview().mockReturnValueOnce(delayed.promise)
      const resolve = vi.fn(), report = vi.fn()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(700)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'inspect-current', resolve, report }
      })))
      await advance(2400)
      expect(preview).toHaveBeenCalledOnce()
      act(() => window.dispatchEvent(new Event('hsc-privacy-pause')))
      await act(async () => { delayed.resolve({ ...warmPreview, inspection_turn_id: 'inspect-other',
        inspection_response_text: '不应播报的旧内容。', client_action_id: preview.mock.calls[0][3] }) })
      expect(preview.mock.calls[0][4].aborted).toBe(true)
      expect(report).not.toHaveBeenCalled()
      expect(resolve).toHaveBeenCalledExactlyOnceWith(false)
    })

    it.each(['plan_review', 'study'] as const)('sends the exact %s phase in new local preview ownership', async (phase) => {
      const preview = prepareWarmPreview()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase={phase} />) })
      await advance(3000)
      expect(preview).toHaveBeenCalledOnce()
      expect(preview.mock.calls[0][8]).toBe(phase)
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('cancels a homework inspection if the workspace advances to study during local OCR', async () => {
      const delayed = deferred<typeof warmPreview & { inspection_turn_id: string; inspection_response_text: string; client_action_id: string }>()
      const preview = prepareWarmPreview().mockReturnValueOnce(delayed.promise)
      const resolve = vi.fn(), report = vi.fn()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(700)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'inspect-homework', resolve, report }
      })))
      await advance(2400)
      expect(preview).toHaveBeenCalledOnce()
      await act(async () => {
        view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="study" />)
      })
      expect(preview.mock.calls[0][4].aborted).toBe(true)
      await act(async () => {
        delayed.resolve({ ...warmPreview, inspection_turn_id: 'inspect-homework', inspection_response_text: '过期的作业文字。', client_action_id: preview.mock.calls[0][3] })
      })
      expect(report).not.toHaveBeenCalled()
      expect(resolve).toHaveBeenCalledExactlyOnceWith(false)
    })

    it.each([undefined, 'inspect-other'])('rejects a partial readback with inspection identity %s while active', async (inspectionTurnId) => {
      const unboundText = '未确认取自这次检查的文字。'
      const preview = prepareWarmPreview().mockImplementationOnce(async (_session, _image, _generation, actionId) =>
        ({ ...warmPreview, text: unboundText, inspection_turn_id: inspectionTurnId, inspection_response_text: '不应采用。', client_action_id: actionId }))
      vi.mocked(localApi.resolveDocumentMonitorPreview).mockRejectedValueOnce(new ApiError('inspection mismatch', 409))
      const resolve = vi.fn(), report = vi.fn()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(700)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', inspectionTurnId: 'inspect-current', resolve, report }
      })))
      await advance(2400)
      expect(preview).toHaveBeenCalledOnce()
      expect(report).not.toHaveBeenCalled()
      expect(resolve).toHaveBeenCalledExactlyOnceWith(false)
      expect(view.queryByText(unboundText)).toBeNull()
      expect(view.getByText(/暂未确认保存/)).toBeTruthy()
      expect(vi.mocked(localApi.resolveDocumentMonitorPreview).mock.calls[0][7]).toBe('inspect-current')
    })

    it.each(['hand movement', 'occlusion', 'hand enters clear frame', 'shadow'] as const)(
      'saves the already-submitted automatic homework draft during %s without granting it to the tutor', async interruption => {
        vi.mocked(localApi.pendingDocumentReceipts).mockResolvedValueOnce([{
          session_id: 'session', client_action_id: 'unconfirmed-formal-ocr', operation: 'ocr', status: 'unconfirmed', local_only: true, replay_allowed: false
        }])
        const delayed = deferred<Awaited<ReturnType<typeof localApi.createDocumentMonitorPreview>>>()
        const preview = prepareWarmPreview().mockReturnValueOnce(delayed.promise)
        if (interruption === 'hand enters clear frame') {
          features = { ...features, skinRatio: .01, paperRatio: .72 }
          vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(
            new ApiError('unconfirmed', undefined, 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED'))
        }
        const savedRevision = vi.fn()
        let view!: ReturnType<typeof render>
        await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
          localOcrPreviewPhase="homework_capture" onSavedRevision={savedRevision} />) })
        await advance(6000)
        expect(preview).toHaveBeenCalledOnce()
        const [, , generation, action, signal, lease, signature, turn, phase] = preview.mock.calls[0]
        expect([generation, lease, turn, phase]).toEqual([7, 'lease-document', undefined, 'homework_capture'])
        if (interruption === 'hand movement') features = { ...features, fingerprint: new Uint8Array(48).fill(151) }
        else if (interruption === 'hand enters clear frame') features = { ...features, skinRatio: .184 }
        else if (interruption === 'shadow') features = { ...features, brightness: 13 }
        else features = { ...features, skinRatio: .84 }
        await advance(3000)
        expect(signal.aborted).toBe(false)
        await act(async () => { delayed.resolve({ ...warmPreview, client_action_id: action, frame_signature: signature }) })
        expect(view.getByLabelText('本机待核对预览').textContent).toContain(warmPreview.text)
        expect(preview).toHaveBeenCalledOnce()
        expect(localApi.resolveDocumentMonitorPreview).not.toHaveBeenCalled()
        expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(interruption === 'hand enters clear frame' ? 1 : 0)
        expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
        expect(savedRevision).not.toHaveBeenCalled()
        expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
      })

    it.each(['sustained blackout', 'privacy', 'child switch', 'phase change', 'lease ended'] as const)('ignores a late automatic local preview after %s', async boundary => {
      const delayed = deferred<typeof warmPreview>()
      const preview = prepareWarmPreview().mockReturnValueOnce(delayed.promise)
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      expect(preview).toHaveBeenCalledTimes(1)
      if (boundary === 'sustained blackout') features = { ...features, brightness: 0, contrast: 0, paperRatio: 0 }
      else if (boundary === 'privacy') await act(async () => { window.dispatchEvent(new Event('hsc-privacy-pause')) })
      else if (boundary === 'lease ended') await act(async () => { trackListeners.get('ended')?.() })
      else if (boundary === 'phase change') await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="study" />) })
      else await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="other" active localOcrPreviewPhase="homework_capture" />) })
      await advance(boundary === 'sustained blackout' ? 2000 : 500)
      expect(preview.mock.calls[0][4].aborted).toBe(true)
      await act(async () => { delayed.resolve(warmPreview) })
      expect(view.queryByText('待核对题目文字')).toBeNull()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('does not capture a preview if the exact frozen frame becomes occluded after its warm samples', async () => {
      const preview = prepareWarmPreview()
      let samples = 0
      vi.mocked(frameMonitor.extractDocumentFrameFeatures).mockImplementation(() =>
        ({ ...features, skinRatio: ++samples === 5 ? .245 : .184 }))
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(2400)
      expect(preview).not.toHaveBeenCalled()
    })

    it('discards an automatic candidate interrupted while hashing before any image was submitted', async () => {
      const preview = prepareWarmPreview()
      const hashing = deferred<ArrayBuffer>()
      const digest = vi.spyOn(crypto.subtle, 'digest').mockReturnValueOnce(hashing.promise)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(3000)
      expect(digest).toHaveBeenCalledOnce()
      expect(preview).not.toHaveBeenCalled()
      features = { ...features, skinRatio: .84 }
      await advance(600)
      await act(async () => { hashing.resolve(new ArrayBuffer(32)) })
      expect(preview).not.toHaveBeenCalled()
      expect(localApi.resolveDocumentMonitorPreview).not.toHaveBeenCalled()
    })

    it('does not count the same decoded frame twice toward a local preview', async () => {
      const preview = prepareWarmPreview()
      Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', { configurable: true,
        value: () => ({ totalVideoFrames: Math.min(30, Math.floor(performance.now() / 20)), droppedVideoFrames: 0 }) })
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(4000)
      expect(preview).not.toHaveBeenCalled()
    })

    it('reads saved local history after a lost preview response without sending the image again', async () => {
      const preview = prepareWarmPreview().mockImplementationOnce(async (_sessionId, _image, _gen, actionId) => {
        vi.mocked(localApi.documentMonitorPreviews).mockResolvedValue({ items: [{ ...warmPreview, client_action_id: actionId }] })
        throw new Error('lost response')
      })
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />) })
      await advance(25_000)
      expect(preview).toHaveBeenCalledTimes(1)
      expect(localApi.documentMonitorPreviews).toHaveBeenCalledTimes(2)
      expect(view.getByLabelText('本机待核对预览').textContent).toContain('待核对题目文字')
      expect(view.queryByText(/暂未确认保存/)).toBeNull()
    })

    it('does not OCR a periodic capture if the frozen snapshot is obstructed after the stable sample', async () => {
      features = { ...features, contentFingerprint: { width: 8, height: 8, pixels: new Uint8Array(64).fill(100) } }
      let calls = 0
      vi.mocked(frameMonitor.extractDocumentFrameFeatures).mockImplementation(() => ++calls === 5 ? { ...features, skinRatio: .8 } : features)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(2300)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
    })

    it('does not save or publish an OCR response after decoded video stops advancing', async () => {
      features = { ...features, contentFingerprint: { width: 8, height: 8, pixels: new Uint8Array(64).fill(100) } }
      let frozenToken: number | null = null
      Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', { configurable: true,
        value: () => ({ totalVideoFrames: frozenToken ?? Math.floor(performance.now() / 20), droppedVideoFrames: 0 }) })
      const delayed = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(delayed.promise)
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue(ownedRevision())
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(2300)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      frozenToken = Math.floor(performance.now() / 20)
      await advance(2000)
      await act(async () => { delayed.resolve(artifact) })
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
    })

    it('does not publish a revision receipt if the camera freezes while saving', async () => {
      features = { ...features, contentFingerprint: { width: 8, height: 8, pixels: new Uint8Array(64).fill(100) } }
      let frozenToken: number | null = null
      Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', { configurable: true,
        value: () => ({ totalVideoFrames: frozenToken ?? Math.floor(performance.now() / 20), droppedVideoFrames: 0 }) })
      const delayed = deferred<typeof saved>()
      vi.mocked(localApi.recordDocumentMonitorRevision).mockReturnValueOnce(delayed.promise)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(2300)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
      frozenToken = Math.floor(performance.now() / 20)
      await advance(1000) // Earlier than the 1.5 s stability invalidation.
      await act(async () => { delayed.resolve(ownedRevision()) })
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
    })

    it('rejects newly obstructed draft before OCR even when the last sampled state was stable', async () => {
      features = { ...features, contentFingerprint: { width: 8, height: 8, pixels: new Uint8Array(64).fill(100) } }
      const capture = { current: null as ((signal: AbortSignal) => Promise<string>) | null }
      const ocr = vi.spyOn(mistakeLearningApi, 'captureReview').mockResolvedValue({ artifact_id: 'review-artifact' })
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active reviewCapture={capture} />) })
      await advance(2500)
      await advance(100)
      expect(capture.current).not.toBeNull()
      features = { ...features, skinRatio: .8 }
      await expect(capture.current!(new AbortController().signal)).rejects.toThrow(/放稳|移开手/)
      expect(ocr).not.toHaveBeenCalled()
    })

    it('submits a stable, clear draft and rejects late results after camera yield', async () => {
      features = { ...features, contentFingerprint: { width: 8, height: 8, pixels: new Uint8Array(64).fill(100) } }
      const capture = { current: null as ((signal: AbortSignal) => Promise<string>) | null }
      const delayed = deferred<{ artifact_id: string }>()
      const ocr = vi.spyOn(mistakeLearningApi, 'captureReview').mockResolvedValueOnce({ artifact_id: 'review-artifact' }).mockReturnValueOnce(delayed.promise)
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active reviewCapture={capture} />) })
      await advance(2500)
      await advance(100)
      const draw = (HTMLCanvasElement.prototype.getContext as ReturnType<typeof vi.fn>).mock.results[0].value.drawImage as ReturnType<typeof vi.fn>
      draw.mockClear()
      const encodedDimensions: Array<[number, number]> = []
      vi.mocked(HTMLCanvasElement.prototype.toDataURL).mockImplementationOnce(function (this: HTMLCanvasElement) {
        encodedDimensions.push([this.width, this.height])
        return 'data:image/jpeg;base64,dGVzdA=='
      })
      await expect(capture.current!(new AbortController().signal)).resolves.toBe('review-artifact')
      expect(ocr).toHaveBeenCalledWith('session', 'child', 'lease-document', 'dGVzdA==', expect.any(AbortSignal))
      expect(draw).toHaveBeenCalledTimes(3)
      expect(draw.mock.calls[0][0]).toBeInstanceOf(HTMLVideoElement)
      expect(draw.mock.calls[1][0]).toBeInstanceOf(HTMLCanvasElement)
      expect(draw.mock.calls[2][0]).toBe(draw.mock.calls[1][0])
      // For a 16:9 source the encoded draft must retain both outer sides.
      expect(draw.mock.calls[2].slice(1)).toEqual([0, 0, 1280, 720])
      expect(encodedDimensions).toEqual([[1280, 720]])
      const pending = capture.current!(new AbortController().signal)
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="child" active={false} reviewCapture={capture} />) })
      delayed.resolve({ artifact_id: 'late-artifact' })
      await expect(pending).rejects.toThrow(/连接|识别状态/)
    })

    it('rejects a completed OCR when the current child changes while it is pending', async () => {
      features = { ...features, contentFingerprint: { width: 8, height: 8, pixels: new Uint8Array(64).fill(100) } }
      const capture = { current: null as ((signal: AbortSignal) => Promise<string>) | null }
      const delayed = deferred<{ artifact_id: string }>()
      vi.spyOn(mistakeLearningApi, 'captureReview').mockReturnValue(delayed.promise)
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active reviewCapture={capture} />) })
      await advance(2500)
      await advance(100)
      const pending = capture.current!(new AbortController().signal)
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="other-child" active reviewCapture={capture} />) })
      delayed.resolve({ artifact_id: 'old-child-artifact' })
      await expect(pending).rejects.toThrow(/连接|识别状态/)
    })

    it('rejects a frozen decoded frame and accepts a new one after the camera recovers', async () => {
      features = { ...features, contentFingerprint: { width: 8, height: 8, pixels: new Uint8Array(64).fill(100) } }
      let frozenToken: number | null = null
      Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', { configurable: true,
        value: () => ({ totalVideoFrames: frozenToken ?? Math.floor(performance.now() / 20), droppedVideoFrames: 0 }) })
      const capture = { current: null as ((signal: AbortSignal) => Promise<string>) | null }
      const ocr = vi.spyOn(mistakeLearningApi, 'captureReview').mockResolvedValue({ artifact_id: 'review-artifact' })
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active reviewCapture={capture} />) })
      await advance(2500)
      await advance(100)
      await expect(capture.current!(new AbortController().signal)).resolves.toBe('review-artifact')
      frozenToken = Math.floor(performance.now() / 20)
      await advance(1000) // Less than the existing five-second device watchdog.
      await expect(capture.current!(new AbortController().signal)).rejects.toThrow(/放稳|移开手/)
      expect(ocr).toHaveBeenCalledTimes(1)
      frozenToken = null
      await advance(100)
      await expect(capture.current!(new AbortController().signal)).resolves.toBe('review-artifact')
      expect(ocr).toHaveBeenCalledTimes(2)
    })

    it('retains the full oversized frame while scaling inside the OCR pixel budget', async () => {
      features = { ...features, contentFingerprint: { width: 8, height: 8, pixels: new Uint8Array(64).fill(100) } }
      vi.spyOn(HTMLVideoElement.prototype, 'videoWidth', 'get').mockReturnValue(5000)
      vi.spyOn(HTMLVideoElement.prototype, 'videoHeight', 'get').mockReturnValue(3000)
      const capture = { current: null as ((signal: AbortSignal) => Promise<string>) | null }
      vi.spyOn(mistakeLearningApi, 'captureReview').mockResolvedValue({ artifact_id: 'review-artifact' })
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active reviewCapture={capture} />) })
      await advance(2500)
      await advance(100)
      const draw = (HTMLCanvasElement.prototype.getContext as ReturnType<typeof vi.fn>).mock.results[0].value.drawImage as ReturnType<typeof vi.fn>
      draw.mockClear()
      const encodedDimensions: Array<[number, number]> = []
      vi.mocked(HTMLCanvasElement.prototype.toDataURL).mockImplementationOnce(function (this: HTMLCanvasElement) {
        encodedDimensions.push([this.width, this.height])
        return 'data:image/jpeg;base64,dGVzdA=='
      })
      await expect(capture.current!(new AbortController().signal)).resolves.toBe('review-artifact')
      const [width, height] = encodedDimensions[0]
      expect(width * height).toBeLessThanOrEqual(4160 * 3120)
      expect(width / height).toBeCloseTo(5000 / 3000, 3)
      expect(draw.mock.calls[2].slice(1)).toEqual([0, 0, width, height])
      expect(draw.mock.calls[2][0]).toBe(draw.mock.calls[1][0])
    })

    it('submits bounded local page estimates only for advancing frames and the owned matched revision', async () => {
      vi.mocked(localApi.startDocumentMonitor).mockResolvedValue({ session_id: 'session', status: 'active', latest_event: null,
        latest_revision: null, generation: 7 } as never)
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue(ownedRevision())
      vi.spyOn(localApi, 'documentObservationEpoch').mockResolvedValue({ epoch: 'epoch', local_only: true })
      const submit = vi.spyOn(localApi, 'recordDocumentObservationSegment').mockImplementation(async (_session, data) => ({ segment_id: data.segment_id, recorded: true }))
      const previous = Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, 'getVideoPlaybackQuality')
      Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', { configurable: true,
        value: () => ({ totalVideoFrames: Math.floor(performance.now() / 20) }) })
      try {
        let view!: ReturnType<typeof render>
        await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
        await advance(14000)
        expect(submit).toHaveBeenCalled()
        expect(submit.mock.calls[0][1]).toMatchObject({ child_id: 'child', revision_id: 'page-revision', lease_id: 'lease-document', epoch: 'epoch', generation: 7, seq: 0 })
        expect(submit.mock.calls[0][1].visible_ms).toBeGreaterThan(0)
        expect(submit.mock.calls[0][1].visible_ms).toBeLessThanOrEqual(10000)
        view.unmount()
      } finally {
        if (previous) Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', previous)
        else Reflect.deleteProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality')
      }
    })

    it('does not attribute time to a frozen frame counter', async () => {
      vi.mocked(localApi.startDocumentMonitor).mockResolvedValue({ session_id: 'session', status: 'active', latest_event: null,
        latest_revision: null, generation: 7 } as never)
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue(ownedRevision())
      vi.spyOn(localApi, 'documentObservationEpoch').mockResolvedValue({ epoch: 'epoch', local_only: true })
      const submit = vi.spyOn(localApi, 'recordDocumentObservationSegment').mockImplementation(async (_session, data) => ({ segment_id: data.segment_id, recorded: true }))
      const previous = Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, 'getVideoPlaybackQuality')
      Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', { configurable: true,
        value: () => ({ totalVideoFrames: 1 }) })
      try {
        let view!: ReturnType<typeof render>
        await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
        await advance(8000)
        expect(submit).not.toHaveBeenCalled()
        view.unmount()
      } finally {
        if (previous) Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', previous)
        else Reflect.deleteProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality')
      }
    })

    it('publishes only the stable owned original and freezes onset through occlusion and analysis pause', async () => {
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue(ownedRevision())
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
      await advance(2500)
      const onset = voiceCaptureReference('session', 'child')
      expect(onset.question_reference).toMatchObject({ kind: 'document', binding: { revision_id: 'page-revision' } })
      features = { ...features, skinRatio: .8 }
      await advance(500)
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
      expect(onset.question_reference).toMatchObject({ kind: 'document', binding: { revision_id: 'page-revision' } })
      features = { ...features, skinRatio: .01 }
      await advance(2000)
      expect(voiceCaptureReference('session', 'child').question_reference?.kind).toBe('document')
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="child" active analysisActive={false} />) })
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
      const other = { ...ownedRevision(), revision_id: 'new-owner' }
      publishVoiceDocumentCapture('session', 'child', other)
      view.unmount()
      expect(voiceCaptureReference('session', 'child').question_reference).toMatchObject({ binding: { revision_id: 'new-owner' } })
    })

    it('does not publish a late OCR after analysis is paused or a foreign source receipt', async () => {
      const delayed = deferred<typeof saved>()
      vi.mocked(localApi.recordDocumentMonitorRevision).mockReturnValue(delayed.promise)
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(2500)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalled()
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="child" active analysisActive={false} />) })
      await act(async () => { delayed.resolve(ownedRevision()) })
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue({ ...ownedRevision(), child_id: 'other' })
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="child" active />) })
      await advance(12000)
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
    })
    async function mount(onReviewRevision = vi.fn()) {
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" active onReviewRevision={onReviewRevision} />) })
      return view
    }

    function trialPolicy() {
      vi.mocked(localApi.startDocumentMonitor).mockResolvedValue({ session_id: 'session', status: 'active', latest_event: null,
        latest_revision: null, generation: 7, trial_capture_policy: { enabled: true, interval_seconds: 30, local_only: true,
          cloud_transmission_allowed: false, diagnostic_only: true } } as never)
      return vi.spyOn(localApi, 'retainTrialDocumentFrame').mockResolvedValue({ artifact_id: 'retained-frame', image_available: true } as never)
    }

    it('retains periodic diagnostic frames during occlusion without treating them as OCR authority', async () => {
      const retained = trialPolicy()
      features = { ...features, skinRatio: 0.9 }
      const view = await mount()
      await advance(2500)
      expect(retained).toHaveBeenCalledExactlyOnceWith('session', 'dGVzdA==', 'lease-document', 7, 'periodic')
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      await advance(30000)
      expect(retained).toHaveBeenCalledTimes(2)
      view.unmount()
      await advance(30000)
      expect(retained).toHaveBeenCalledTimes(2)
    })

    it('binds stable-page OCR to the exact retained capture and stops saving after pause', async () => {
      const retained = trialPolicy()
      await mount()
      await advance(2500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledWith('session', 'dGVzdA==', 'retained-frame')
      expect(retained.mock.calls.some(call => call[4] === 'ocr_capture')).toBe(true)
      const pause = requestCameraDevice('session', 'document_camera', 'pause')
      await advance(100); await pause
      const before = retained.mock.calls.length
      await advance(60000)
      expect(retained).toHaveBeenCalledTimes(before)
    })

    it('continues identification with a visible diagnostic fault when frame storage fails', async () => {
      trialPolicy().mockRejectedValue(new Error('capacity'))
      const view = await mount()
      await advance(2500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledWith('session', 'dGVzdA==')
      expect(view.getByText(/未取得保存回执/)).toBeTruthy()
    })

    it('never retains diagnostic frames in preview-only mode', async () => {
      const retained = trialPolicy()
      await act(async () => render(<ContinuousDocumentMonitor sessionId="session" active analysisActive={false} />))
      await advance(45000)
      expect(retained).not.toHaveBeenCalled()
    })

    it('recognizes pages in preparation without retaining diagnostic frames', async () => {
      const retained = trialPolicy()
      await act(async () => render(<ContinuousDocumentMonitor sessionId="session" childId="child" active analysisActive allowDiagnosticFrameCapture={false} />))
      await advance(2500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalled()
      await advance(45_000)
      expect(retained).not.toHaveBeenCalled()
    })

    it('recovers a saved delivery on remount without replaying its OCR, review or teaching', async () => {
      const first = await mount(); first.unmount()
      vi.mocked(localApi.pendingDocumentReceipts).mockResolvedValueOnce([{
        session_id: 'session', client_action_id: 'old-request', operation: 'revision', status: 'saved',
        local_only: true, replay_allowed: false, artifact_id: 'old-page', revision_id: 'old-version'
      }])
      const review = vi.fn()
      const restored = await mount(review)
      expect(localApi.acknowledgeDocumentReceipt).toHaveBeenCalledExactlyOnceWith('session', 'revision', 'old-request')
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(review).not.toHaveBeenCalled()
      expect(restored.getByText(/保存结果已找回/)).toBeTruthy()
    })

    it('keeps the live document preview open before study without creating learning evidence', async () => {
      let view!: ReturnType<typeof render>
      await act(async () => {
        view = render(<ContinuousDocumentMonitor sessionId="session" active analysisActive={false} />)
      })
      await advance(15_000)
      expect(view.getByText(/当前只显示本地实时预览/)).toBeTruthy()
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(localApi.startDocumentMonitor).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorEvent).not.toHaveBeenCalled()
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
    })

    it('promptly declines a page inspection before study instead of leaving it waiting', async () => {
      const view = render(<ContinuousDocumentMonitor sessionId="session" active analysisActive={false} />)
      await advance(2_000)
      const done = vi.fn()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', resolve: done }
      })))
      expect(done).toHaveBeenCalledExactlyOnceWith(false)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(view.queryByRole('button', { name: '检查当前页' })).toBeNull()
    })

    it('ends an outstanding inspection when the learning stage ends', async () => {
      const view = await mount()
      const done = vi.fn()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'inspect', resolve: done }
      })))
      expect(done).not.toHaveBeenCalled()
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" active analysisActive={false} />) })
      expect(done).toHaveBeenCalledExactlyOnceWith(false)
      await advance(180_000)
      expect(done).toHaveBeenCalledTimes(1)
    })

    it.each([
      { phase: 'homework_capture', operation: 'ocr', clearPage: true },
      { phase: 'plan_review', operation: 'revision', clearPage: false },
      { phase: 'study', operation: 'revision', clearPage: true },
    ] as const)('continues saving fresh $phase frames while an old $operation delivery remains unconfirmed', async ({ phase, operation, clearPage }) => {
      vi.mocked(localApi.pendingDocumentReceipts).mockResolvedValueOnce([{
        session_id: 'session', client_action_id: 'old-request', operation, status: 'unconfirmed', local_only: true, replay_allowed: false
      }])
      const preview = prepareWarmPreview().mockImplementation(async (...args) => ({
        ...warmPreview, client_action_id: args[3], phase
      }))
      if (clearPage) features = { ...features, skinRatio: .01, paperRatio: .72 }
      const savedRevision = vi.fn()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase={phase} onSavedRevision={savedRevision} />) })
      await advance(6000)

      expect(preview).toHaveBeenCalledOnce()
      const [session, , generation, action, , lease, , turn, ownerPhase] = preview.mock.calls[0]
      expect([session, generation, lease, turn, ownerPhase]).toEqual(['session', 7, 'lease-document', undefined, phase])
      expect(action).toBeTruthy()
      expect(action).not.toBe('old-request')
      expect(view.getByLabelText('本机待核对预览').textContent).toContain(warmPreview.text)
      await advance(30_000)
      expect(preview).toHaveBeenCalledOnce()
      expect(localApi.acknowledgeDocumentReceipt).not.toHaveBeenCalled()
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(clearPage ? 1 : 0)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledTimes(clearPage ? 1 : 0)
      expect(savedRevision).toHaveBeenCalledTimes(clearPage ? 1 : 0)
    })

    it('saves a new clear homework page after reconnect without replaying an older generation', async () => {
      vi.mocked(localApi.pendingDocumentReceipts).mockResolvedValueOnce([{
        session_id: 'session', client_action_id: 'old-request', operation: 'ocr', status: 'unconfirmed',
        previous_monitor_generation: true, local_only: true, replay_allowed: false
      }])
      const onSaved = vi.fn()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase="homework_capture" onSavedRevision={onSaved} />) })
      await advance(2500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
      expect(localApi.acknowledgeDocumentReceipt).not.toHaveBeenCalled()
      expect(onSaved).toHaveBeenCalledOnce()
    })

    it.each(['settled', 'settling', 'new ink', 'hand', 'turned', 'never settles'] as const)(
      'checks the actual shutter image again after a slow automatic read with speckles (%s)', async kind => {
        prepareWarmPreview()
        const pixels = new Uint8Array(320 * 180).fill(146)
        for (let y = 10; y < 170; y += 20) for (let x = 20; x < 300; x += 30) {
          pixels.fill(62, y * 320 + x, y * 320 + x + 8)
        }
        const page = { ...features, skinRatio: .046, paperRatio: .55, contentFingerprint: { width: 320, height: 180, pixels } }
        const speckled = pixels.slice()
        for (const index of [8014, 14524, 22915, 32082, 38002, 41706]) speckled[index] -= 27
        const noise = { ...page, contentFingerprint: { ...page.contentFingerprint, pixels: speckled } }
        const edited = speckled.slice()
        for (const index of [20324,20325,20644,20645]) edited[index] -= 32
        features = page
        vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue({
          ...saved, session_id: 'session', child_id: 'child', observation_counts_verified: true
        })
        const ocr = deferred<typeof artifact>()
        vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
        const published = vi.fn()
        await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
          localOcrPreviewPhase="homework_capture" onSavedRevision={published} />) })
        await advance(2000)
        expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
        await advance(14500)
        features = kind === 'hand' ? { ...page, skinRatio: .15 }
          : kind === 'turned' ? { ...page, fingerprint: new Uint8Array(48).fill(177) }
          : kind === 'new ink' ? { ...page, contentFingerprint: { ...page.contentFingerprint, pixels: edited } } : noise
        await advance(500)
        if (kind !== 'never settles') features = page
        await advance(kind === 'settling' ? 1000 : 9500)
        await act(async () => { ocr.resolve(artifact) })
        if (kind === 'settling') {
          expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
          await advance(2500)
        }
        if (kind === 'never settles') await advance(5100)
        if (kind === 'settled' || kind === 'settling') {
          expect(localApi.archiveInterruptedDocument).not.toHaveBeenCalled()
          expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledExactlyOnceWith(
            'session', artifact.artifact_id, frameMonitor.fingerprintSignature(page.fingerprint))
        } else {
          expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
          expect(localApi.archiveInterruptedDocument).toHaveBeenCalledOnce()
        }
        expect(published).not.toHaveBeenCalled()
        expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
        if (kind === 'settled') {
          const resolve = vi.fn()
          const next = deferred<typeof artifact>()
          vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(next.promise)
          await act(async () => { window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
            cancelable: true, detail: { sessionId: 'session', action: 'inspect', resolve }
          })) })
          await advance(1000)
          expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
          expect(resolve).not.toHaveBeenCalled()
          expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
        }
      })

    it('gives a new preview a bounded turn when successive full readings become history', async () => {
      const preview = prepareWarmPreview()
      features = { ...features, skinRatio: .01, paperRatio: .72 }
      const first = deferred<typeof artifact>(), second = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
      const published = vi.fn()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase="homework_capture" onSavedRevision={published} />) })
      await advance(2000)
      for (const [i, pending] of [first, second].entries()) {
        expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(i + 1)
        // A slow read has already consumed the full capture interval.
        await advance(15500)
        features = { ...features, skinRatio: .8 }
        await advance(500)
        await act(async () => { pending.resolve(artifact) })
        expect(localApi.archiveInterruptedDocument).toHaveBeenCalledTimes(i + 1)
        features = { ...features, skinRatio: .01 }
        if (!i) await advance(2000)
      }
      expect(preview).not.toHaveBeenCalled()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(published).not.toHaveBeenCalled()
      await advance(11000)
      expect(preview).toHaveBeenCalled()
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(3)
      expect(preview.mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(localApi.runDocumentMonitorOcr).mock.invocationCallOrder[2])
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
    })

    it.each(['writing', 'phase', 'privacy', 'blackout and recovery', 'page turn before first revision'] as const)('handles an already captured homework page during %s', async boundary => {
      prepareWarmPreview()
      features = { ...features, skinRatio: .01, paperRatio: .72 }
      const ocr = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
      const published = vi.fn()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase="homework_capture" onSavedRevision={published} />) })
      await advance(2000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      features = { ...features, skinRatio: .8, fingerprint: new Uint8Array(48).fill(90) }
      await advance(500)
      if (boundary === 'page turn before first revision') {
        features = { ...features, skinRatio: .01, fingerprint: new Uint8Array(48).fill(165) }
        await advance(2000)
      }
      if (boundary === 'blackout and recovery') {
        const paper = features
        features = { ...paper, brightness: 3, contrast: 1, paperRatio: 0, skinRatio: 0 }
        await advance(1600)
        features = { ...paper, brightness: 170, paperRatio: .72, skinRatio: .01 }
        await advance(2000)
      }
      await act(async () => {
        if (boundary === 'privacy') window.dispatchEvent(new Event('hsc-privacy-pause'))
        if (boundary === 'phase') view.rerender(<ContinuousDocumentMonitor sessionId="session" childId="child" active
          localOcrPreviewPhase="plan_review" onSavedRevision={published} />)
      })
      await act(async () => { ocr.resolve(artifact) })
      if (boundary === 'writing') expect(localApi.archiveInterruptedDocument)
        .toHaveBeenCalledExactlyOnceWith('session', artifact.artifact_id, 7, 'lease-document')
      else expect(localApi.archiveInterruptedDocument).not.toHaveBeenCalled()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(published).not.toHaveBeenCalled()
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
    })

    it('waits for the recovery store, retries it and saves current homework without a voice command', async () => {
      vi.mocked(localApi.pendingDocumentReceipts).mockRejectedValueOnce(new Error('recovery store unavailable'))
      const preview = prepareWarmPreview()
      let view!: ReturnType<typeof render>
      await act(async () => { view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase="homework_capture" />) })
      await advance(3500)
      expect(view.getByText(/恢复状态暂时无法读取/)).toBeTruthy()
      expect(preview).not.toHaveBeenCalled()
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(localApi.acknowledgeDocumentReceipt).not.toHaveBeenCalled()
      features = { ...features, skinRatio: .01, paperRatio: .72 }
      await advance(6500)
      expect(localApi.pendingDocumentReceipts).toHaveBeenCalledTimes(2)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
    })

    it('cancels recovery retries on privacy pause and prevents a voice check bypassing an unreadable store', async () => {
      vi.mocked(localApi.pendingDocumentReceipts).mockRejectedValue(new Error('unavailable'))
      await mount()
      await advance(3500)
      const done = vi.fn()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        detail: { sessionId: 'session', action: 'inspect', resolve: done }
      })))
      expect(done).toHaveBeenCalledExactlyOnceWith(false)
      await advance(12_000)
      expect(localApi.pendingDocumentReceipts).toHaveBeenCalledTimes(3)
      act(() => window.dispatchEvent(new Event('hsc-privacy-pause')))
      await advance(75_000)
      expect(localApi.pendingDocumentReceipts).toHaveBeenCalledTimes(3)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('continues previewing new homework frames when a formal revision loses its receipt during the lesson', async () => {
      const preview = prepareWarmPreview()
      const warmPaper = { ...features }
      features = { ...features, skinRatio: .01, paperRatio: .72 }
      vi.mocked(localApi.recordDocumentMonitorRevision).mockRejectedValueOnce(
        new ApiError('unconfirmed', undefined, 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED'))
      const savedRevision = vi.fn()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase="homework_capture" onSavedRevision={savedRevision} />) })
      await advance(2000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
      expect(preview).not.toHaveBeenCalled()

      features = { ...warmPaper, fingerprint: new Uint8Array(48).fill(110) }
      await advance(45_000)
      expect(preview).toHaveBeenCalledOnce()
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
      expect(localApi.acknowledgeDocumentReceipt).not.toHaveBeenCalled()
      expect(savedRevision).not.toHaveBeenCalled()
    })

    it('saves a newly observed stable page even with a current-generation unconfirmed entry on startup', async () => {
      vi.mocked(localApi.pendingDocumentReceipts).mockResolvedValueOnce([{
        session_id: 'session', client_action_id: 'old-request', operation: 'ocr', status: 'unconfirmed', local_only: true, replay_allowed: false
      }])
      await mount()
      await advance(60_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.acknowledgeDocumentReceipt).not.toHaveBeenCalled()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
    })

    it.each(['ocr', 'revision'] as const)('isolates an uncertain %s snapshot from new handwriting and the next page', async operation => {
      const first = { width: 80, height: 100, pixels: new Uint8Array(8000).fill(170) }
      features = { ...features, contentFingerprint: first }
      const error = new ApiError('unconfirmed', undefined, 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED')
      if (operation === 'ocr') vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(error)
      else vi.mocked(localApi.recordDocumentMonitorRevision).mockRejectedValueOnce(error)
      const published = vi.fn()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase="homework_capture" onSavedRevision={published} />) })
      await advance(320_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(published).not.toHaveBeenCalled()
      const changed = { ...first, pixels: first.pixels.slice() }
      changed.pixels.set([71, 71, 71, 71, 71, 71], 2220)
      features = { ...features, contentFingerprint: changed }
      await advance(3000)
      expect(published).toHaveBeenCalledOnce()
      features = { ...features, fingerprint: new Uint8Array(48).fill(80),
        contentFingerprint: { ...first, pixels: new Uint8Array(8000).fill(80) } }
      await advance(18_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(3)
      expect(published).toHaveBeenCalledTimes(2)
      expect(localApi.acknowledgeDocumentReceipt).not.toHaveBeenCalled()
    })

    it('recovers a late committed OCR by its original ID and saves stationary homework exactly once', async () => {
      const id = 'lost-ocr-response'
      const pending = new ApiError('pending', 409, 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED', undefined, undefined, { document_action_id: id })
      vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(pending)
      const lookup = vi.spyOn(localApi, 'readSavedDocumentOcr').mockRejectedValueOnce(pending)
        .mockRejectedValueOnce(pending).mockResolvedValue(artifact)
      const published = vi.fn()
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase="homework_capture" onSavedRevision={published} />) })
      const signature = frameMonitor.fingerprintSignature(features.fingerprint)
      await advance(90_000)
      expect(lookup).toHaveBeenCalledTimes(3)
      expect(lookup.mock.calls.every(([session, action]) => session === 'session' && action === id)).toBe(true)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledExactlyOnceWith('session', artifact.artifact_id, signature, expect.any(AbortSignal))
      expect(published).not.toHaveBeenCalled()
      expect(voiceCaptureReference('session', 'child').question_reference).toBeNull()
    })

    it('stops looking up an unfinished OCR after five minutes and keeps new pages eligible', async () => {
      const pending = new ApiError('pending', 409, 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED', undefined, undefined, { document_action_id: 'never-delivered' })
      vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(pending)
      const lookup = vi.spyOn(localApi, 'readSavedDocumentOcr').mockRejectedValue(pending)
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" childId="child" active
        localOcrPreviewPhase="homework_capture" />) })
      await advance(305_000)
      const count = lookup.mock.calls.length
      expect(count).toBeGreaterThan(1)
      expect(count).toBeLessThan(15)
      expect(lookup.mock.calls[count - 1][2].aborted).toBe(true)
      await advance(120_000)
      expect(lookup).toHaveBeenCalledTimes(count)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      features = { ...features, fingerprint: new Uint8Array(48).fill(70) }
      await advance(4000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
    })

    it.each(['page turn', 'new writing', 'privacy', 'phase', 'child', 'camera release'] as const)('cancels a late OCR read after %s without delaying new work', async boundary => {
      const pending = new ApiError('pending', undefined, 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED', undefined, undefined, { document_action_id: 'old-ocr' })
      vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(pending)
        .mockResolvedValue({ ...artifact, artifact_id: 'new-homework' })
      const reply = deferred<typeof artifact>()
      const lookup = vi.spyOn(localApi, 'readSavedDocumentOcr').mockReturnValue(reply.promise)
      let view!: ReturnType<typeof render>
      const camera = (child: string, phase: 'study' | 'homework_capture', active = true) => <ContinuousDocumentMonitor
        sessionId="session" childId={child} localOcrPreviewPhase={phase} active={active} />
      await act(async () => { view = render(camera('child', 'homework_capture')) })
      await advance(6000)
      expect(lookup).toHaveBeenCalledOnce()
      const [, , signal] = lookup.mock.calls[0]
      if (boundary === 'page turn') features = { ...features, fingerprint: new Uint8Array(48).fill(70) }
      if (boundary === 'new writing') {
        const pixels = new Uint8Array(64).fill(210)
        pixels.set([60, 60, 60, 60], 20)
        features = { ...features, contentFingerprint: { width: 8, height: 8, pixels } }
      }
      await act(async () => {
        if (boundary === 'privacy') window.dispatchEvent(new Event('hsc-privacy-pause'))
        if (boundary === 'phase') view.rerender(camera('child', 'study'))
        if (boundary === 'child') view.rerender(camera('sibling', 'homework_capture'))
        if (boundary === 'camera release') view.rerender(camera('child', 'homework_capture', false))
      })
      await advance(20_000)
      expect(signal.aborted).toBe(true)
      if (boundary === 'page turn' || boundary === 'new writing') {
        expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
        expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
      }
      await act(async () => { reply.resolve(artifact) })
      expect(vi.mocked(localApi.recordDocumentMonitorRevision).mock.calls.every(([, artifactId]) => artifactId === 'new-homework')).toBe(true)
    })

    it('keeps small writing made during an OCR request eligible for a new saved page', async () => {
      features.contentFingerprint = { width: 80, height: 100, pixels: new Uint8Array(8000).fill(128) }
      const pending = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(pending.promise)
      await mount()
      await advance(2500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      const newContent = { ...features.contentFingerprint, pixels: features.contentFingerprint.pixels.slice() }
      newContent.pixels.set([40, 40, 40, 40], 2200)
      features = { ...features, contentFingerprint: newContent }
      await advance(2500)
      await act(async () => { pending.resolve(artifact) })
      // The older snapshot was superseded, so it must not become a revision.
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      await advance(1500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      await advance(1000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledTimes(1)
      await advance(16000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      expect(JSON.stringify(vi.mocked(localApi.recordDocumentMonitorEvent).mock.calls)).not.toContain('contentFingerprint')
      expect(vi.mocked(localApi.recordDocumentMonitorRevision).mock.calls.every(call => call[2].length === 96)).toBe(true)
    })

    it('restores a saved pause after remount and only resumes with a real frame receipt', async () => {
      vi.mocked(localApi.documentMonitorStatus).mockResolvedValue({ session_id: 'session', status: 'paused', latest_event: null, latest_revision: null })
      const view = await mount()
      expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
      expect(queryCameraDevices('session', 'document_camera').devices[0].frame_confirmed).toBe(false)
      const resumed = requestCameraDevice('session', 'document_camera', 'resume')
      await advance(100)
      expect(await resumed).toEqual({ device_type: 'document_camera', device_status: 'active', frame_confirmed: true, lease_confirmed: true, persisted_status: 'active' })
      const pause = requestCameraDevice('session', 'document_camera', 'pause')
      await advance(100)
      expect(await pause).toMatchObject({ device_status: 'paused', frame_confirmed: false })
      expect(stop).toHaveBeenCalled()
      view.unmount(); vi.mocked(navigator.mediaDevices.getUserMedia).mockClear()
      await mount()
      expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
    })

    it('labels textbook previews on the saved paper, retaining exercises and excluding quarantined labels', async () => {
      prepareWarmPreview()
      vi.mocked(localApi.documentMonitorStatus).mockResolvedValue({
        session_id: 'session', status: 'paused', latest_event: null, latest_revision: null
      })
      const textbook = { title:'Patterns',subject:'英语',topics:['What shape is it?'],anchors:['不要显示原始锚点'] }
      vi.mocked(localApi.documentMonitorPreviews).mockResolvedValue({items:[
        {...warmPreview, preview_id:'page', question_count:0, textbook},
        {...warmPreview, preview_id:'mixed', textbook:{...textbook,title:'My school'}},
        {...warmPreview, preview_id:'old', history_reason:'quarantined', textbook:{...textbook,title:'已隔离内容'}}
      ]})
      let view!: ReturnType<typeof render>
      await act(async () => {
        view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />)
      })
      const history = view.getByLabelText('本机待核对预览')
      expect(history).toHaveTextContent('课本预览 · 英语 · Patterns')
      expect(history).toHaveTextContent('What shape is it?')
      expect(history).toHaveTextContent('课本预览 · 英语 · My school · 2 个题目候选')
      expect(history).not.toHaveTextContent(/0 个题目|没分清|已隔离内容|不要显示原始锚点/)
    })

    it('opens saved paper history on a paused camera without requesting camera access', async () => {
      const capture = prepareWarmPreview()
      vi.mocked(localApi.documentMonitorStatus).mockResolvedValue({
        session_id: 'session', status: 'paused', latest_event: null, latest_revision: null
      })
      vi.mocked(localApi.documentMonitorPreviews).mockResolvedValue({ items: [{
        preview_id: 'saved-page', created_at: '2026-11-23T10:00:00Z', question_count: 1,
        text: '513÷43', phase: 'homework_capture'
      }] })
      let view!: ReturnType<typeof render>
      await act(async () => {
        view = render(<ContinuousDocumentMonitor sessionId="session" childId="child" active localOcrPreviewPhase="homework_capture" />)
      })
      await advance(100)
      expect(view.getByLabelText('本机待核对预览').textContent).toContain('513÷43')
      expect(view.getByText(/已暂停拍摄，仍可查阅/)).toBeTruthy()
      expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
      expect(capture).not.toHaveBeenCalled()
      act(() => window.dispatchEvent(new CustomEvent('hsc-privacy-pause')))
      expect(view.queryByLabelText('本机待核对预览')).toBeNull()
    })

    it('keeps document resume failed when persistence or frames are unavailable', async () => {
      vi.mocked(localApi.documentMonitorStatus).mockResolvedValue({ session_id: 'session', status: 'paused', latest_event: null, latest_revision: null })
      await mount()
      vi.mocked(localApi.resumeDocumentMonitor).mockRejectedValueOnce(new Error('not saved'))
      const failedSave = requestCameraDevice('session', 'document_camera', 'resume').catch((error) => error)
      await advance(100)
      expect(await failedSave).toBeInstanceOf(Error)
      expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
      vi.mocked(HTMLMediaElement.prototype, true)
      vi.spyOn(HTMLMediaElement.prototype, 'readyState', 'get').mockReturnValue(0)
      const noFrame = requestCameraDevice('session', 'document_camera', 'resume').catch((error) => error)
      await advance(5_200)
      expect(await noFrame).toBeInstanceOf(Error)
      expect(stop).toHaveBeenCalled()
    })

    it('treats ordinary hand occlusion as a silent transient frame without loosening capture gates', async () => {
      features.skinRatio = 0.9
      const view = await mount()
      await advance(2_000)
      expect(intervention).not.toHaveBeenCalled()
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      features.skinRatio = 0.01; await advance(1_000)
      features.skinRatio = 0.9; await advance(21_000)
      expect(intervention.mock.calls.some(([event]) => event.detail.sourceType === 'document_monitor_framing' && event.detail.message.includes('遮'))).toBe(false)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      view.unmount(); intervention.mockClear()
      await mount(); await advance(2_000)
      expect(intervention).not.toHaveBeenCalled()
    })

    it.each(['pause', 'privacy', 'session', 'unmount'].flatMap((boundary) => ['ocr', 'revision'].map((phase) => ({ boundary, phase }))))('ignores a late $phase response after $boundary', async ({ boundary, phase }) => {
      const ocr = deferred<typeof artifact>()
      const revision = deferred<typeof saved>()
      if (phase === 'ocr') vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
      else vi.mocked(localApi.recordDocumentMonitorRevision).mockReturnValueOnce(revision.promise)
      const review = vi.fn()
      const view = await mount(review)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { detail: { sessionId: 'session', action: 'inspect' } })))
      await advance(2_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      await act(async () => {
        if (boundary === 'privacy') window.dispatchEvent(new Event('hsc-privacy-pause'))
        else if (boundary === 'unmount') view.unmount()
        else view.rerender(<ContinuousDocumentMonitor sessionId={boundary === 'session' ? 'next-session' : 'session'} active={boundary === 'session'} onReviewRevision={review} />)
      })
      expect(stop).toHaveBeenCalled()
      await act(async () => {
        if (phase === 'ocr') ocr.resolve(artifact)
        else revision.resolve(saved)
      })
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledTimes(phase === 'ocr' ? 0 : 1)
      expect(review).not.toHaveBeenCalled()
      expect(intervention).not.toHaveBeenCalled()
      expect(view.queryByText(artifact.extracted_text)).toBeNull()
      if (boundary === 'session') expect(localApi.startDocumentMonitor).toHaveBeenLastCalledWith('next-session')
    })

    it('does not report a stale OCR error as a failure in the new session', async () => {
      const ocr = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
      const view = await mount()
      await advance(2_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="next-session" active />) })
      await act(async () => { ocr.reject(new Error('old request failed')) })
      expect(vi.mocked(localApi.recordDocumentMonitorEvent).mock.calls.some(([, state]) => state === 'capture_failed')).toBe(false)
      expect(view.queryByText(/识别失败/)).toBeNull()
    })

    it('keeps one OCR in flight and captures the latest settled page instead of queuing intermediate pages', async () => {
      const ocr = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
      await mount()
      await advance(2_000)
      features = { ...features, fingerprint: new Uint8Array(48).fill(70) }
      await advance(20_000)
      features = { ...features, fingerprint: new Uint8Array(48).fill(90) }
      await advance(2_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      await act(async () => { ocr.resolve(artifact) })
      // The first attempt is already older than the 15-second throttle and
      // was discarded; the latest stable page may be sent on the next tick.
      await advance(500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenLastCalledWith('session', artifact.artifact_id, frameMonitor.fingerprintSignature(features.fingerprint))
    })

    it('discards an OCR interrupted by the hand and retries only a new stable frame sooner', async () => {
      const ocr = deferred<typeof artifact>()
      const old = { ...artifact, artifact_id: 'old-stale-artifact' }
      const current = { ...artifact, artifact_id: 'fresh-artifact' }
      const currentSaved = { ...saved, artifact_id: current.artifact_id, revision_id: 'fresh-revision' }
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise).mockResolvedValue(current)
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue(currentSaved)
      await mount()
      await advance(2000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      features = { ...features, skinRatio: .8 }
      await advance(500)
      await act(async () => { ocr.resolve(old) })
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      features = { ...features, skinRatio: .01, fingerprint: new Uint8Array(48).fill(110) }
      await advance(4500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledExactlyOnceWith('session', current.artifact_id, frameMonitor.fingerprintSignature(features.fingerprint))
    })

    it('records bounded metadata for an interrupted OCR and fresh retry without page contents', async () => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      const record = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        const ocr = deferred<typeof artifact>()
        vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise).mockResolvedValue(artifact)
        await mount(); await advance(2000)
        features = { ...features, skinRatio: .8 }; await advance(500)
        await act(async () => { ocr.resolve(artifact) })
        features = { ...features, skinRatio: .01, fingerprint: new Uint8Array(48).fill(110) }
        await advance(4500)
        const events = record.mock.calls.map(([entry]) => entry.event)
        expect(events.filter((event) => event === 'document.monitor.ocr_started')).toHaveLength(2)
        expect(events).toContain('document.monitor.ocr_discarded')
        expect(events).toContain('document.monitor.ocr_retry_considered')
        expect(events).toContain('document.monitor.revision_saved')
        expect(JSON.stringify(record.mock.calls)).not.toContain(artifact.extracted_text)
        expect(JSON.stringify(record.mock.calls)).not.toContain('dGVzdA')
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it('rate limits continuous frame-state diagnostic events during rapid changes', async () => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      const record = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        await mount()
        for (let i = 0; i < 40; i++) {
          features = { ...features, skinRatio: i % 2 ? .8 : .01 }
          await advance(500)
        }
        const states = record.mock.calls.filter(([entry]) => entry.event === 'document.monitor.frame_state')
        expect(states.length).toBeGreaterThan(0)
        expect(states.length).toBeLessThanOrEqual(5)
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it('records one bounded pending alert for a long OCR and stops it after pause', async () => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      const record = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        const ocr = deferred<typeof artifact>()
        vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
        const view = await mount(); await advance(2000)
        features = { ...features, skinRatio: .8 }; await advance(31_000)
        expect(record.mock.calls.filter(([entry]) => entry.event === 'document.monitor.ocr_pending')).toHaveLength(1)
        await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" active={false} />) })
        await act(async () => { ocr.resolve(artifact) })
        await advance(40_000)
        expect(record.mock.calls.filter(([entry]) => entry.event === 'document.monitor.ocr_pending')).toHaveLength(1)
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it.each(['ocr', 'revision'] as const)('classifies a %s failure without mislabeling the other stage', async (phase) => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      const record = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        if (phase === 'ocr') vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(new Error('PRIVATE_ERROR'))
        else vi.mocked(localApi.recordDocumentMonitorRevision).mockRejectedValueOnce(new Error('PRIVATE_ERROR'))
        await mount(); await advance(2000)
        const events = record.mock.calls.map(([entry]) => entry.event)
        expect(events).toContain(`document.monitor.${phase}_failed`)
        expect(events).not.toContain(`document.monitor.${phase === 'ocr' ? 'revision' : 'ocr'}_failed`)
        expect(JSON.stringify(record.mock.calls)).not.toContain('PRIVATE_ERROR')
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it.each(['ocr', 'revision'] as const)('does not label an unconfirmed %s result as failed', async (phase) => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      const record = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        const unknown = new ApiError('unconfirmed', undefined, 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED')
        if (phase === 'ocr') vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(unknown)
        else vi.mocked(localApi.recordDocumentMonitorRevision).mockRejectedValueOnce(unknown)
        await mount(); await advance(2000)
        const events = record.mock.calls.map(([entry]) => entry.event)
        expect(events).toContain(`document.monitor.${phase}_unconfirmed`)
        expect(events).not.toContain(`document.monitor.${phase}_failed`)
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it('does not let a synchronous diagnostics failure interrupt OCR', async () => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: () => { throw new Error('diagnostics offline') } } })
      try {
        await mount(); await advance(2000)
        expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
        expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it('does not accelerate when only diagnostic frame retention was interrupted before OCR', async () => {
      const pending = deferred<{ artifact_id: string; image_available: boolean }>()
      trialPolicy().mockImplementation(async (_session, _image, _lease, _generation, reason) =>
        reason === 'ocr_capture' ? pending.promise : { artifact_id: 'diagnostic-frame', image_available: true } as never)
      await mount(); await advance(2000)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      features = { ...features, skinRatio: .8 }; await advance(500)
      await act(async () => { pending.resolve({ artifact_id: 'retained-frame', image_available: true }) })
      features = { ...features, skinRatio: .01 }; await advance(5000)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
      await advance(11_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
    })

    it('does not accelerate another OCR if a revision was already being saved when the hand appeared', async () => {
      const revision = deferred<typeof saved>()
      vi.mocked(localApi.recordDocumentMonitorRevision).mockReturnValueOnce(revision.promise)
      await mount(); await advance(2000)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
      features = { ...features, skinRatio: .8 }; await advance(500)
      await act(async () => { revision.resolve(saved) })
      features = { ...features, skinRatio: .01, fingerprint: new Uint8Array(48).fill(110) }
      await advance(5000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledTimes(1)
      await advance(11_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
    })

    it('records a saved revision as historical when the page changes while saving', async () => {
      const previous = Object.getOwnPropertyDescriptor(window, 'desktop')
      const record = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(window, 'desktop', { configurable: true, value: { recordRendererDiagnostic: record } })
      try {
        const revision = deferred<typeof saved>()
        vi.mocked(localApi.recordDocumentMonitorRevision).mockReturnValueOnce(revision.promise)
        await mount(); await advance(2000)
        features = { ...features, skinRatio: .8 }; await advance(500)
        await act(async () => { revision.resolve(saved) })
        const events = record.mock.calls.map(([entry]) => entry.event)
        expect(events).toContain('document.monitor.revision_saved')
        expect(events).toContain('document.monitor.revision_historical')
        expect(events).not.toContain('document.monitor.ocr_discarded')
        expect(events).not.toContain('document.monitor.ocr_retry_considered')
      } finally {
        if (previous) Object.defineProperty(window, 'desktop', previous)
        else Reflect.deleteProperty(window, 'desktop')
      }
    })

    it('does not accelerate an OCR after analysis was suspended and resumed', async () => {
      const ocr = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
      const view = await mount(); await advance(2000)
      features = { ...features, skinRatio: .8 }; await advance(500)
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" active analysisActive={false} />) })
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" active analysisActive />) })
      await act(async () => { ocr.resolve(artifact) })
      features = { ...features, skinRatio: .01 }; await advance(5000)
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
    })

    it('does not schedule another capture from a rejected duplicate inspection', async () => {
      const ocr = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
      const review = vi.fn(), first = vi.fn(), duplicate = vi.fn()
      await mount(review)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { detail: { sessionId: 'session', action: 'inspect', resolve: first } })))
      await advance(2_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { detail: { sessionId: 'session', action: 'inspect', resolve: duplicate } })))
      expect(duplicate).toHaveBeenCalledExactlyOnceWith(false)
      await act(async () => { ocr.resolve(artifact) })
      expect(first).toHaveBeenCalledExactlyOnceWith(true)
      expect(review).toHaveBeenCalledExactlyOnceWith(saved)
      await advance(17_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(review).toHaveBeenCalledOnce()
    })

    it.each(['inspect', 'review'])('leaves fresh %s confirmation to its original goal without a second review or reminder', async action => {
      const review = vi.fn(), done = vi.fn(), report = vi.fn()
      await mount(review)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        detail: { sessionId: 'session', action, deferReview: true, resolve: done, report }
      })))
      await advance(2_000)
      expect(done).toHaveBeenCalledExactlyOnceWith(true)
      expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ artifact_id: artifact.artifact_id, revision_id: saved.revision_id }))
      expect(review).not.toHaveBeenCalled()
      expect(intervention).not.toHaveBeenCalled()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { detail: { sessionId: 'session', action: 'review' } })))
      expect(review).toHaveBeenCalledExactlyOnceWith(saved)
    })

    it('hands a marked current page to the mistake dialogue without a competing OCR or behavior prompt', async () => {
      const marked = { ...saved, marked_question_count: 1 }
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValueOnce(marked)
      const review = vi.fn(() => 'mistake' as const), done = vi.fn(), report = vi.fn()
      await mount(review)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        detail: { sessionId: 'session', action: 'inspect', resolve: done, report }
      })))
      await advance(2_000)
      expect(review).toHaveBeenCalledExactlyOnceWith(marked)
      expect(done).toHaveBeenCalledExactlyOnceWith(true)
      expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ artifact_id: marked.artifact_id }))
      expect(intervention).not.toHaveBeenCalled()
    })

    it('hands an unchanged page to the original goal without a second local review or OCR', async () => {
      const review = vi.fn(), done = vi.fn(), report = vi.fn()
      await mount(review); await advance(2_000)
      intervention.mockClear()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        detail: { sessionId: 'session', action: 'review', deferReview: true, resolve: done, report }
      })))
      expect(done).toHaveBeenCalledExactlyOnceWith(true)
      expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ revision_id: saved.revision_id }))
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(review).not.toHaveBeenCalled()
      expect(intervention).not.toHaveBeenCalled()
    })

    it.each([undefined, 'another-session'])('ignores a page review without its own session (%s)', async sessionId => {
      const review = vi.fn(), done = vi.fn(), report = vi.fn()
      await mount(review); await advance(2_000)
      const event = new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId, action: 'review', resolve: done, report }
      })
      act(() => window.dispatchEvent(event))
      expect(event.defaultPrevented).toBe(false)
      expect(done).not.toHaveBeenCalled()
      expect(report).not.toHaveBeenCalled()
      expect(review).not.toHaveBeenCalled()
    })

    it('ignores a page command already owned by an earlier receiver', async () => {
      const review = vi.fn(), done = vi.fn(), report = vi.fn()
      await mount(review); await advance(2_000)
      const event = new CustomEvent('hsc-document-monitor-voice-action', {
        cancelable: true, detail: { sessionId: 'session', action: 'review', resolve: done, report }
      })
      event.preventDefault()
      act(() => window.dispatchEvent(event))
      expect(done).not.toHaveBeenCalled()
      expect(report).not.toHaveBeenCalled()
      expect(review).not.toHaveBeenCalled()
    })

    it('does not let an inactive foreign receiver settle the current inspection', async () => {
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="old-session" active={false} />) })
      const review = vi.fn()
      await mount(review); await advance(2_000)
      let pending!: Promise<boolean>
      act(() => { pending = requestOwnedVoiceEvent('hsc-document-monitor-voice-action', {
        sessionId: 'session', action: 'review'
      }) })
      expect(await pending).toBe(true)
      expect(review).toHaveBeenCalledExactlyOnceWith(saved)
    })

    it('lets only one live same-session receiver return the original page receipt', async () => {
      const first = vi.fn(), second = vi.fn(), report = vi.fn()
      await mount(first)
      await mount(second)
      await advance(2_000)
      let pending!: Promise<boolean>
      act(() => { pending = requestOwnedVoiceEvent('hsc-document-monitor-voice-action', {
        sessionId: 'session', action: 'review', report
      }) })
      expect(await pending).toBe(true)
      expect(first).toHaveBeenCalledExactlyOnceWith(saved)
      expect(second).not.toHaveBeenCalled()
      expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ revision_id: saved.revision_id }))
    })

    it('owns a slow page check beyond the legacy deadline and resolves only its saved page', async () => {
      const review = vi.fn(), done = vi.fn(), report = vi.fn()
      await mount(review); await advance(2_000)
      const ocr = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
      let pending!: Promise<boolean>
      act(() => { pending = requestOwnedVoiceEvent('hsc-document-monitor-voice-action', { sessionId: 'session', action: 'inspect', report }).then(value => { done(value); return value }) })
      await advance(50_000)
      expect(done).not.toHaveBeenCalled()
      expect(review).not.toHaveBeenCalled()
      await act(async () => { ocr.resolve(artifact); await Promise.resolve() })
      expect(await pending).toBe(true)
      expect(review).toHaveBeenCalledExactlyOnceWith(saved)
      expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ revision_id: saved.revision_id }))
    })

    it.each(['ocr', 'revision'])('does not speak or review a page changed while %s was pending', async stage => {
      const review = vi.fn(), handled = vi.fn(), report = vi.fn(), intervention = vi.fn()
      await mount(review); await advance(2_000)
      const late = deferred<any>()
      if (stage === 'ocr') vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(late.promise)
      else vi.mocked(localApi.recordDocumentMonitorRevision).mockReturnValueOnce(late.promise)
      features = { ...features, fingerprint: new Uint8Array(48).fill(70) }
      window.addEventListener('hsc-agent-intervention', intervention)
      try {
        act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
          detail: { sessionId: 'session', action: 'review', resolve: handled, report }
        })))
        await advance(17_000)
        expect(handled).not.toHaveBeenCalled()
        features = { ...features, fingerprint: new Uint8Array(48).fill(90) }
        intervention.mockClear()
        await act(async () => { late.resolve(stage === 'ocr' ? artifact : saved); await Promise.resolve() })
        expect(review).not.toHaveBeenCalled()
        expect(handled).not.toHaveBeenCalled()
        expect(report).not.toHaveBeenCalled()
        expect(intervention).not.toHaveBeenCalled()
        const next = { ...artifact, artifact_id: 'new-paper', extracted_text: 'New page' }
        const nextSaved = { ...saved, artifact_id: next.artifact_id, revision_id: 'new-paper-version', extracted_text: next.extracted_text }
        vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue(next)
        vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue(nextSaved)
        await advance(17_000)
        expect(review).toHaveBeenCalledExactlyOnceWith(nextSaved)
        expect(handled).toHaveBeenCalledExactlyOnceWith(true)
        expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ artifact_id: next.artifact_id }))
      } finally { window.removeEventListener('hsc-agent-intervention', intervention) }
    })

    it('ends a hung inspection without claiming success, replaying it, or starting concurrent OCR', async () => {
      const review = vi.fn(), done = vi.fn(), report = vi.fn()
      await mount(review); await advance(2_000)
      const ocr = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        detail: { sessionId: 'session', action: 'inspect', resolve: done, report }
      })))
      await advance(181_000)
      expect(done).toHaveBeenCalledExactlyOnceWith(false)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      await act(async () => { ocr.resolve(artifact); await Promise.resolve() })
      expect(done).toHaveBeenCalledTimes(1)
      expect(report).not.toHaveBeenCalled()
      expect(review).not.toHaveBeenCalled()
    })

    it('does not automatically resubmit after an unknown OCR result, but accepts a new voice check', async () => {
      const view = await mount()
      vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(new ApiError('Result unknown', undefined, 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED'))
      await advance(60_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(view.getByText(/保存结果待核对/)).toBeTruthy()
      const done = vi.fn()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        detail: { sessionId: 'session', action: 'inspect', resolve: done }
      })))
      await advance(2_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      expect(done).toHaveBeenCalledExactlyOnceWith(true)
    })

    it('reviews an unchanged live page with its saved source receipt without another OCR', async () => {
      const review = vi.fn(), handled = vi.fn(), report = vi.fn()
      await mount(review); await advance(2_000)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        detail: { sessionId: 'session', action: 'review', resolve: handled, report }
      })))
      expect(review).toHaveBeenCalledExactlyOnceWith(saved)
      expect(handled).toHaveBeenCalledExactlyOnceWith(true)
      expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ artifact_id: artifact.artifact_id, revision_id: saved.revision_id }))
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
    })

    it.each(['page', 'ink'])('waits for the current %s instead of reviewing the previous OCR after a change between timer ticks', async change => {
      features.contentFingerprint = { width: 80, height: 100, pixels: new Uint8Array(8000).fill(128) }
      const review = vi.fn(), handled = vi.fn(), report = vi.fn()
      await mount(review); await advance(2_000)
      const freshArtifact = { ...artifact, artifact_id: 'review-current-page', extracted_text: '当前页的题目' }
      const freshSaved = { ...saved, artifact_id: freshArtifact.artifact_id, revision_id: 'review-current-version', extracted_text: freshArtifact.extracted_text }
      if (change === 'page') features = { ...features, fingerprint: new Uint8Array(48).fill(70), contentFingerprint: undefined }
      else {
        const pixels = features.contentFingerprint!.pixels.slice()
        pixels.set([40, 40, 40, 40], 2200)
        features = { ...features, contentFingerprint: { ...features.contentFingerprint!, pixels } }
      }
      vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue(freshArtifact)
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue(freshSaved)
      // No timer advance: a cached previous-frame decision is insufficient.
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        detail: { sessionId: 'session', action: 'review', resolve: handled, report }
      })))
      expect(review).not.toHaveBeenCalled()
      expect(handled).not.toHaveBeenCalled()
      await advance(17_000)
      expect(review).toHaveBeenCalledExactlyOnceWith(freshSaved)
      expect(handled).toHaveBeenCalledExactlyOnceWith(true)
      expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ artifact_id: freshArtifact.artifact_id, revision_id: freshSaved.revision_id }))
    })

    it('does not review an old page through occlusion and cancels the pending review without replay', async () => {
      const review = vi.fn(), handled = vi.fn(), controller = new AbortController()
      await mount(review); await advance(2_000)
      features = { ...features, skinRatio: .9 }
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        detail: { sessionId: 'session', action: 'review', resolve: handled, signal: controller.signal }
      })))
      expect(review).not.toHaveBeenCalled()
      await advance(17_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(handled).not.toHaveBeenCalled()
      act(() => controller.abort())
      expect(handled).toHaveBeenCalledExactlyOnceWith(false)
      features = { ...features, skinRatio: .01 }; await advance(20_000)
      expect(review).not.toHaveBeenCalled()
    })

    it('does not capture or ask for review for an already cancelled inspection', async () => {
      const review = vi.fn(), handled = vi.fn(), controller = new AbortController()
      await mount(review); await advance(2_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      controller.abort()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', {
        detail: { sessionId: 'session', action: 'inspect', signal: controller.signal, resolve: handled }
      })))
      expect(handled).toHaveBeenCalledExactlyOnceWith(false)
      await advance(17_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      expect(review).not.toHaveBeenCalled()
    })

    it.each(['ocr', 'revision'] as const)('does not let a yielded %s response consume the next inspection receipt', async phase => {
      const ocr = deferred<typeof artifact>(), revision = deferred<typeof saved>()
      const freshArtifact = { ...artifact, artifact_id: 'fresh-page', extracted_text: '新页面题目' }
      const freshSaved = { ...saved, artifact_id: 'fresh-page', revision_id: 'fresh-revision', extracted_text: '新页面题目' }
      if (phase === 'ocr') vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
      else vi.mocked(localApi.recordDocumentMonitorRevision).mockReturnValueOnce(revision.promise)
      const review = vi.fn(), first = vi.fn(), next = vi.fn(), report = vi.fn()
      const view = await mount(review)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { detail: { sessionId: 'session', action: 'inspect', resolve: first } })))
      await advance(2_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" active={false} onReviewRevision={review} />) })
      expect(first).toHaveBeenCalledExactlyOnceWith(false)
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" active onReviewRevision={review} />) })
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { detail: { sessionId: 'session', action: 'inspect', resolve: next, report } })))
      await advance(2_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledOnce()
      vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue(freshArtifact)
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue(freshSaved)
      await act(async () => { if (phase === 'ocr') ocr.resolve(artifact); else revision.resolve(saved) })
      expect(first).toHaveBeenCalledOnce()
      expect(next).not.toHaveBeenCalled()
      expect(report).not.toHaveBeenCalled()
      await advance(2_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      await advance(13_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      expect(next).toHaveBeenCalledExactlyOnceWith(true)
      expect(report).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ artifact_id: 'fresh-page', revision_id: 'fresh-revision' }))
      expect(review).toHaveBeenCalledExactlyOnceWith(freshSaved)
    })

    it('retries failed OCR after the minimum interval without waiting five minutes for an unchanged page', async () => {
      vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(new Error('temporary failure'))
      await mount()
      await advance(2_000)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      await advance(14_500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      await advance(500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledTimes(1)
    })

    it.each([undefined, 'DOCUMENT_OCR_BUSY'])('retries backend busy without a failure event or blocking voice (code: %s)', async (code) => {
      vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(new ApiError('DOCUMENT_OCR_BUSY', 409, code))
      const view = await mount()
      await advance(2_000)
      expect(view.getByText(/页面解析正忙/)).toBeTruthy()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
      expect(vi.mocked(localApi.recordDocumentMonitorEvent).mock.calls.some(([, state]) => state === 'capture_failed')).toBe(false)
      const handled = vi.fn()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { detail: { sessionId: 'session', action: 'inspect', resolve: handled } })))
      expect(handled).not.toHaveBeenCalled()
      await advance(14_500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      await advance(500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(2)
      expect(handled).toHaveBeenCalledExactlyOnceWith(true)
    })

    it('keeps the same requested inspection pending while a prior preview owns OCR', async () => {
      const view = await mount()
      await advance(2000)
      vi.mocked(localApi.runDocumentMonitorOcr).mockRejectedValueOnce(new ApiError('DOCUMENT_OCR_BUSY', 409, 'DOCUMENT_OCR_BUSY'))
      const handled = vi.fn()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { detail: { sessionId: 'session', action: 'inspect', resolve: handled } })))
      await advance(15_000)
      expect(view.getByText(/正在完成上一帧读取/)).toBeTruthy()
      expect(handled).not.toHaveBeenCalled()
      await advance(5500)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(3)
      expect(handled).toHaveBeenCalledExactlyOnceWith(true)
    })

    it.each(['status', 'state'])('reports an unconfigured cloud fallback as blocked using %s even when local OCR returned some text', async (field) => {
      vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue({
        ...artifact, details: { lines: [], engine: 'local', cloud_vision_fallback: { [field]: 'blocked', source: 'not_configured' } },
      } as typeof artifact)
      const view = await mount()
      await advance(2_000)
      expect(view.getByText(/页面云端解析暂不可用/)).toBeTruthy()
      expect(view.getByText(/原视频不上传；合格页内图按配置解析/)).toBeTruthy()
      expect(view.queryByText(/云端图片调用 0|原始画面不保存、不上传/)).toBeNull()
      expect(view.getByText(artifact.extracted_text)).toBeTruthy()
    })

    it('displays cloud page readings as unconfirmed without changing the review callback or local text', async () => {
      vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue({
        ...artifact, details: { lines: [], engine: 'local', cloud_vision_fallback: { status: 'needs_review', blocks: [{ text: '未核对的云端猜测' }], privacy: { uploaded: 'page_region_binary_ink' } } },
      } as typeof artifact)
      const review = vi.fn()
      const view = await mount(review)
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { detail: { sessionId: 'session', action: 'inspect' } })))
      await advance(2_000)
      expect(view.getByText(/云端已给出待核对文字/)).toBeTruthy()
      expect(view.getByText(/本次上传了页内二值文字图/)).toBeTruthy()
      expect(view.getByText(artifact.extracted_text)).toBeTruthy()
      expect(view.getByText('未核对的云端猜测')).toBeTruthy()
      expect(review).toHaveBeenCalledExactlyOnceWith(saved)
      expect(review.mock.calls[0][0].extracted_text).toBe(artifact.extracted_text)
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledExactlyOnceWith('session', artifact.artifact_id, expect.any(String))
    })

    it('rotates the live preview from the OCR orientation result without altering the raw capture stream', async () => {
      vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue({
        ...artifact,
        details: {
          lines: [], engine: 'local',
          local_pipeline: {
            engine: 'paddleocr', route: 'printed_text',
            quality: {
              passed: true, issues: [], metrics: {},
              transforms: { orientation_degrees: 90, orientation_auto_corrected: true },
              orientation_evidence: { ambiguous: false, review_reasons: [] },
            },
            question_blocks: [], manual_review: { required: false, reasons: [], handwriting: 'none', math: 'none' },
            queue: { task_id: 'orientation-check', behavior_fps_cap: 2 },
          },
        },
      } as never)
      const view = await mount()
      await advance(2_000)
      const video = view.getByLabelText('高拍仪实时画面') as HTMLVideoElement
      expect(video.dataset.autoOrientation).toBe('90')
      expect(video.style.transform).toContain('rotate(90deg)')
      expect(view.getByText('已自动转正 90°')).toBeTruthy()
      expect(video.srcObject).toBe(stream)
    })

    it('does not rotate the live preview when orientation evidence is absent', async () => {
      vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue({
        ...artifact,
        details: {
          lines: [], engine: 'local',
          local_pipeline: {
            engine: 'paddleocr', route: 'printed_text',
            quality: { passed: true, issues: [], metrics: {}, transforms: { orientation_degrees: 270, orientation_auto_corrected: true } },
            question_blocks: [], manual_review: { required: false, reasons: [], handwriting: 'none', math: 'none' },
            queue: { task_id: 'legacy-orientation', behavior_fps_cap: 2 },
          },
        },
      } as never)
      const view = await mount()
      await advance(2_000)
      const video = view.getByLabelText('高拍仪实时画面') as HTMLVideoElement
      expect(video.dataset.autoOrientation).toBe('0')
      expect(video.style.transform).toContain('rotate(0deg)')
      expect(view.queryByText(/已自动转正/)).toBeNull()
    })

    it('shows cloud-only text without claiming local OCR found it or submitting it as a confirmed question', async () => {
      vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue({
        ...artifact, extracted_text: '', details: { lines: [], engine: 'local', cloud_vision_fallback: { status: 'needs_review', blocks: [{ text: '云端识别的待核对公式' }] } },
      } as typeof artifact)
      vi.mocked(localApi.recordDocumentMonitorRevision).mockResolvedValue({ ...saved, extracted_text: '', intervention: undefined })
      const review = vi.fn()
      const view = await mount(review)
      const handled = vi.fn()
      const report = vi.fn()
      act(() => window.dispatchEvent(new CustomEvent('hsc-document-monitor-voice-action', { detail: { sessionId: 'session', action: 'inspect', resolve: handled, report } })))
      await advance(2_000)
      expect(view.getByText('云端识别的待核对公式')).toBeTruthy()
      expect(view.getByText(/云端已给出待核对文字/)).toBeTruthy()
      expect(view.queryByText(/没有识别到可靠文字/)).toBeNull()
      expect(review).not.toHaveBeenCalled()
      expect(intervention).not.toHaveBeenCalled()
      expect(handled).toHaveBeenCalledExactlyOnceWith(true)
      expect(report).toHaveBeenCalledWith(expect.objectContaining({
        page_status: 'text_available',
        response_text: expect.stringContaining('云端页内文字候选是：“云端识别的待核对公式”'),
      }))
    })

    it.each([['page_direction', '让题目和上下几行同时入镜'], ['line_isolation', '看不清完整的题目行'],
      ['line_readback', '请把题目移到亮处']])('explains the actual failed local region check %s', async (stage, message) => {
      vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue({
        ...artifact, details: { lines: [], engine: 'local', cloud_vision_fallback: {
          status: 'blocked', error_code: 'DOCUMENT_VISION_REGIONS_UNPROVEN', region_stage: stage,
        } },
      } as typeof artifact)
      const view = await mount()
      await advance(2_000)
      expect(view.getByText(new RegExp(message))).toHaveTextContent('这次未发送图片')
      expect(localApi.recordDocumentMonitorRevision).toHaveBeenCalledOnce()
    })

    it.each([
      ['DOCUMENT_VISION_NOT_CONFIGURED', '尚未配置云端页面解析'],
      ['DOCUMENT_VISION_BUDGET_EXCEEDED', '预算不足'],
      ['DOCUMENT_VISION_FACE_DETECTED', '画面包含人脸'],
      ['DOCUMENT_VISION_PII_DETECTED', '页面可能含个人信息'],
      ['DOCUMENT_VISION_PAGE_BOUNDARY_UNPROVEN', '无法确认安全的页面边界'],
      ['DOCUMENT_VISION_REGIONS_UNPROVEN', '还看不清完整的题目行'],
      ['DOCUMENT_VISION_PRIVACY_CHECK_UNAVAILABLE', '本地安全检查暂不可用'],
      ['DOCUMENT_VISION_CLOUD_NOT_ALLOWED', '未获授权'],
      ['DOCUMENT_VISION_RATE_LIMITED', '正在限流'],
      ['DOCUMENT_VISION_TIMEOUT', '响应超时'],
      ['DOCUMENT_VISION_HTTP_404', '视觉服务返回 404'],
      ['DOCUMENT_VISION_UPSTREAM_REJECTED', '服务商未处理这次复读'],
      ['DOCUMENT_VISION_MODEL_UNAVAILABLE', '请家长核对模型名称和调用权限'],
    ])('explains the cloud boundary %s without claiming success', async (code, message) => {
      vi.mocked(localApi.runDocumentMonitorOcr).mockResolvedValue({
        ...artifact, details: { lines: [], engine: 'local', cloud_vision_fallback: { status: 'blocked', error_code: code } },
      } as typeof artifact)
      const view = await mount()
      await advance(2_000)
      expect(view.getByText(new RegExp(message))).toBeTruthy()
      expect(view.queryByText(/云端已给出待核对文字|本次上传了页内二值文字图/)).toBeNull()
      expect(view.queryByText(code)).toBeNull()
    })

    it('discards cloud text returned after changing sessions', async () => {
      const ocr = deferred<typeof artifact>()
      vi.mocked(localApi.runDocumentMonitorOcr).mockReturnValueOnce(ocr.promise)
      const view = await mount()
      await advance(2_000)
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="next-session" active />) })
      await act(async () => { ocr.resolve({
        ...artifact, details: { lines: [], engine: 'local', cloud_vision_fallback: { status: 'needs_review', blocks: [{ text: '旧会话的云端文字' }] } },
      } as typeof artifact) })
      expect(view.queryByLabelText('云端页面解析')).toBeNull()
      expect(view.queryByText('旧会话的云端文字')).toBeNull()
      expect(localApi.recordDocumentMonitorRevision).not.toHaveBeenCalled()
    })

    it('does not restart the sampling clock when the parent supplies a new review callback', async () => {
      const view = await mount()
      for (let i = 0; i < 20; i += 1) {
        await advance(100)
        view.rerender(<ContinuousDocumentMonitor sessionId="session" active onReviewRevision={vi.fn()} />)
      }
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(1)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
    })

    it('releases and reconnects a stalled document stream when the system clock moves backwards', async () => {
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" active analysisActive={false} />) })
      const video = document.querySelector('video')!
      Object.defineProperty(video, 'getVideoPlaybackQuality', { configurable: true, value: () => ({ totalVideoFrames: 12, droppedVideoFrames: 0 }) })
      await advance(1_000)
      expect(queryCameraDevices('session', 'document_camera').devices[0].frame_confirmed).toBe(true)
      vi.setSystemTime(Date.now() - 3_600_000)
      await advance(5_000)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledExactlyOnceWith('lease-document', 'document_monitor_frame_timeout', expect.any(AbortSignal))
      expect(stop).toHaveBeenCalledTimes(1)
      await advance(2_000)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
    })

    it.each([true, false])('retires decoded-stalled frames while media time advances (analysis $0)', async (analysisActive) => {
      await act(async () => { render(<ContinuousDocumentMonitor sessionId="session" active analysisActive={analysisActive} />) })
      const video = document.querySelector('video')!
      let frames = 12
      Object.defineProperty(video, 'getVideoPlaybackQuality', { configurable: true, value: () => ({ totalVideoFrames: frames, droppedVideoFrames: 0 }) })
      // The original currentTime fixture keeps advancing; only decoded frames stop.
      await advance(1_000)
      expect(queryCameraDevices('session', 'document_camera').devices[0].frame_confirmed).toBe(true)
      await advance(5_000)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledExactlyOnceWith('lease-document', 'document_monitor_frame_timeout', expect.any(AbortSignal))
      expect(stop).toHaveBeenCalledTimes(1)
      const ocrCount = vi.mocked(localApi.runDocumentMonitorOcr).mock.calls.length
      await advance(1_999)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(localApi.runDocumentMonitorOcr).toHaveBeenCalledTimes(ocrCount)
      frames += 1
      await advance(1)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(1)
      if (!analysisActive) expect(localApi.runDocumentMonitorOcr).not.toHaveBeenCalled()
    })

    it('keeps advancing decoded frames healthy when media time is fixed', async () => {
      vi.mocked(Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'currentTime')!.get!).mockReturnValue(1)
      await mount()
      const video = document.querySelector('video')!
      Object.defineProperty(video, 'getVideoPlaybackQuality', { configurable: true, value: () => ({ totalVideoFrames: Date.now(), droppedVideoFrames: 0 }) })
      await advance(10_000)
      expect(localApi.releaseDeviceLease).not.toHaveBeenCalled()
      expect(stop).not.toHaveBeenCalled()
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(queryCameraDevices('session', 'document_camera').devices[0].frame_confirmed).toBe(true)
    })

    it('reconnects at the backoff boundary after the track ends', async () => {
      await mount()
      act(() => trackListeners.get('ended')?.())
      expect(stop).toHaveBeenCalledTimes(1)
      await advance(1_999)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      await advance(1)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
    })

    it.each(['muted','enabled'] as const)('retires live %s even with advancing frames and waits for original release ACK', async flag => {
      const released = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(released.promise)
      await mount()
      const video = document.querySelector('video')!
      Object.defineProperty(video, 'getVideoPlaybackQuality', { configurable: true, value: () => ({ totalVideoFrames: performance.now(), droppedVideoFrames: 0 }) })
      expect(queryCameraDevices('session','document_camera').devices[0].frame_confirmed).toBe(true)
      track[flag] = flag === 'muted'
      await advance(6100)
      expect(stop).toHaveBeenCalledTimes(1)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledExactlyOnceWith('lease-document','document_monitor_frame_timeout',expect.any(AbortSignal))
      await advance(2500)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      track.enabled = true; track.muted = false
      await act(async()=>{released.resolve({lease_id:'lease-document',status:'released'})})
      await advance(100)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
    })
    it('does not restart a document stream that recovers from a short mute', async () => {
      await mount()
      track.muted = true
      await advance(2000)
      expect(queryCameraDevices('session','document_camera').devices[0].frame_confirmed).toBe(false)
      track.muted = false
      await advance(4000)
      expect(queryCameraDevices('session','document_camera').devices[0].frame_confirmed).toBe(true)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(stop).not.toHaveBeenCalled()
    })

    it('waits for the old lease release acknowledgment before reconnecting a stalled feed', async () => {
      const released = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(released.promise)
      Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', { configurable: true,
        value: () => ({ totalVideoFrames: 1, droppedVideoFrames: 0 }) })
      const view = await mount()
      await advance(5_500)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledExactlyOnceWith('lease-document', 'document_monitor_frame_timeout', expect.any(AbortSignal))
      expect(stop).toHaveBeenCalledTimes(1)
      await advance(2_000)
      // The backend still owns the old lease even though browser tracks stopped.
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(localApi.startDocumentMonitor).toHaveBeenCalledTimes(1)
      expect(localApi.registerDevice).toHaveBeenCalledTimes(1)
      expect(view.queryByText(/持续本地监控已开启/)).toBeNull()
      await act(async () => { released.resolve({ lease_id: 'lease-document', status: 'released' }) })
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(localApi.startDocumentMonitor).toHaveBeenCalledTimes(2)
      expect(view.getByText(/持续本地监控已开启/)).toBeTruthy()
    })

    it('keeps failed lease releases blocked and retries them before opening hardware again', async () => {
      vi.mocked(localApi.releaseDeviceLease)
        .mockRejectedValueOnce(new Error('backend unavailable'))
        .mockResolvedValueOnce({ lease_id: 'lease-document', status: 'active' } as never)
        .mockResolvedValueOnce({ lease_id: 'lease-document', status: 'released' })
      const view = await mount()
      await act(async () => { trackListeners.get('ended')?.() })
      await advance(2_000)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(2)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(localApi.startDocumentMonitor).toHaveBeenCalledTimes(1)
      expect(view.getByText(/高拍仪还在关闭/)).toBeTruthy()
      await advance(3_999)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      await advance(1)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(3)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(view.getByText(/持续本地监控已开启/)).toBeTruthy()
    })

    it('does not reopen after privacy pause while release acknowledgment is pending', async () => {
      const released = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(released.promise)
      const view = await mount()
      await act(async () => { trackListeners.get('ended')?.() })
      await advance(2_000)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      await act(async () => { window.dispatchEvent(new Event('hsc-privacy-pause')) })
      await act(async () => { released.resolve({ lease_id: 'lease-document', status: 'released' }) })
      await advance(30_000)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(localApi.registerDevice).toHaveBeenCalledTimes(1)
      expect(view.getByTitle('继续书写监控')).toBeTruthy()
    })

    it('does not accept a released receipt belonging to another lease', async () => {
      vi.mocked(localApi.releaseDeviceLease).mockResolvedValueOnce({ lease_id: 'foreign-lease', status: 'released' })
        .mockResolvedValueOnce({ lease_id: 'foreign-lease', status: 'released' })
      const view = await mount()
      await act(async () => { trackListeners.get('ended')?.() })
      await advance(2_000)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(2)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(view.getByText(/高拍仪还在关闭/)).toBeTruthy()
    })

    it('opens only the new session after an old release wait is superseded', async () => {
      const released = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(released.promise)
      const view = await mount()
      await act(async () => { trackListeners.get('ended')?.() })
      await advance(2_000)
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="next-session" active />) })
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      await act(async () => { released.resolve({ lease_id: 'lease-document', status: 'released' }) })
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(localApi.startDocumentMonitor).toHaveBeenCalledTimes(2)
      expect(localApi.startDocumentMonitor).toHaveBeenLastCalledWith('next-session')
      expect(localApi.registerDevice).toHaveBeenLastCalledWith('next-session', 'document_camera', expect.any(String), expect.any(Object))
    })

    it('retains a failed late registration release until acknowledged before opening the new session', async () => {
      const registered = deferred<Awaited<ReturnType<typeof localApi.registerDevice>>>()
      const released = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
      vi.mocked(localApi.registerDevice).mockReturnValueOnce(registered.promise)
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(released.promise)
        .mockResolvedValueOnce({ lease_id: 'late-lease', status: 'released' })
      const view = await mount()
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="next-session" active />) })
      await act(async () => { registered.resolve({ lease_id: 'late-lease', status: 'active', expires_at: new Date().toISOString() }) })
      expect(localApi.releaseDeviceLease).toHaveBeenCalledExactlyOnceWith('late-lease', 'monitor_superseded', expect.any(AbortSignal))
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(stop).toHaveBeenCalledTimes(1)
      await act(async () => { released.reject(new Error('temporary release failure')) })
      expect(localApi.releaseDeviceLease).toHaveBeenNthCalledWith(2, 'late-lease', 'document_monitor_reconnect', expect.any(AbortSignal))
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(localApi.registerDevice).toHaveBeenLastCalledWith('next-session', 'document_camera', expect.any(String), expect.any(Object))
    })

    it('coalesces duplicate device-return notifications while waiting for release', async () => {
      const released = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(released.promise)
      await mount()
      await act(async () => { trackListeners.get('ended')?.() })
      const retry = mediaListeners.get('devicechange')!
      expect(retry).toEqual(expect.any(Function))
      await act(async () => { retry(); retry() })
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      await act(async () => { released.resolve({ lease_id: 'lease-document', status: 'released' }) })
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(1)
      expect(localApi.registerDevice).toHaveBeenCalledTimes(2)
    })

    it('retires a never-settling release and retries before reopening after bounded failure', async () => {
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(new Promise(() => undefined))
        .mockReturnValueOnce(new Promise(() => undefined))
      const view = await mount()
      await act(async () => { trackListeners.get('ended')?.() })
      await advance(4_999)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(1)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      await advance(1)
      expect(vi.mocked(localApi.releaseDeviceLease).mock.calls[0][2]?.aborted).toBe(true)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(2)
      await advance(5_000)
      expect(vi.mocked(localApi.releaseDeviceLease).mock.calls[1][2]?.aborted).toBe(true)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(view.getByText(/高拍仪还在关闭/)).toBeTruthy()
      await advance(3_999)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      await advance(1)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(3)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(view.getByText(/持续本地监控已开启/)).toBeTruthy()
    })

    it('does not accept a late timed-out release response in place of the current retry acknowledgment', async () => {
      const original = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
      const retry = deferred<Awaited<ReturnType<typeof localApi.releaseDeviceLease>>>()
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(original.promise).mockReturnValueOnce(retry.promise)
      await mount()
      await act(async () => { trackListeners.get('ended')?.() })
      await advance(5_000)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(2)
      await act(async () => { original.resolve({ lease_id: 'lease-document', status: 'released' }) })
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      await act(async () => { retry.resolve({ lease_id: 'lease-document', status: 'released' }) })
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
    })

    it('retries a hung old lease only for the current session after timeout', async () => {
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(new Promise(() => undefined))
      const view = await mount()
      await act(async () => { trackListeners.get('ended')?.() })
      await advance(2_000)
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="next-session" active />) })
      await advance(3_000)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(2)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      expect(localApi.startDocumentMonitor).toHaveBeenLastCalledWith('next-session')
      expect(localApi.registerDevice).toHaveBeenLastCalledWith('next-session', 'document_camera', expect.any(String), expect.any(Object))
    })

    it.each(['privacy', 'inactive'])('does not reopen after %s pause while the release transport remains hung', async (pause) => {
      vi.mocked(localApi.releaseDeviceLease).mockReturnValueOnce(new Promise(() => undefined))
      const view = await mount()
      await act(async () => { trackListeners.get('ended')?.() })
      await advance(2_000)
      await act(async () => {
        if (pause === 'privacy') window.dispatchEvent(new Event('hsc-privacy-pause'))
        else view.rerender(<ContinuousDocumentMonitor sessionId="session" active={false} />)
      })
      await advance(30_000)
      expect(vi.mocked(localApi.releaseDeviceLease).mock.calls[0][2]?.aborted).toBe(true)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(1)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(localApi.registerDevice).toHaveBeenCalledTimes(1)
      if (pause === 'inactive') {
        await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" active />) })
        expect(localApi.releaseDeviceLease).toHaveBeenCalledTimes(2)
        expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      }
    })

    it.each(['missing', 'frozen'])('reconnects a %s video feed without needing a child action', async (feed) => {
      if (feed === 'missing') vi.mocked(Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, 'videoWidth')!.get!).mockReturnValue(0)
      else Object.defineProperty(HTMLVideoElement.prototype, 'getVideoPlaybackQuality', { configurable: true,
        value: () => ({ totalVideoFrames: 1, droppedVideoFrames: 0 }) })
      await mount()
      await advance(feed === 'missing' ? 12_000 : 5_500)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledWith('lease-document', feed === 'missing' ? 'document_camera_first_frame_timeout' : 'document_monitor_frame_timeout', expect.any(AbortSignal))
      await advance(2_000)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
    })

    it('does not let a pending play promise prevent no-frame recovery or affect the next connection', async () => {
      const play = deferred<void>()
      vi.mocked(HTMLMediaElement.prototype.play).mockReturnValueOnce(play.promise)
      vi.mocked(Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, 'videoWidth')!.get!).mockReturnValue(0)
      const view = await mount()
      await advance(12_000)
      expect(localApi.releaseDeviceLease).toHaveBeenCalledWith('lease-document', 'document_camera_first_frame_timeout', expect.any(AbortSignal))
      vi.mocked(Object.getOwnPropertyDescriptor(HTMLVideoElement.prototype, 'videoWidth')!.get!).mockReturnValue(1280)
      await advance(2_000)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
      await act(async () => { play.reject(new Error('old playback failure')) })
      expect(stop).toHaveBeenCalledTimes(1)
      expect(view.getByText(/持续本地监控已开启/)).toBeTruthy()
    })

    it('keeps reconnect timers cancelled while paused and reopens automatically when activity resumes', async () => {
      const view = await mount()
      act(() => trackListeners.get('ended')?.())
      view.rerender(<ContinuousDocumentMonitor sessionId="session" active={false} />)
      await advance(30_000)
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="session" active />) })
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(2)
    })

    it('ignores an old lease renewal failure after switching sessions', async () => {
      const renewal = deferred<Awaited<ReturnType<typeof localApi.renewDeviceLease>>>()
      vi.mocked(localApi.renewDeviceLease).mockReturnValueOnce(renewal.promise)
      const view = await mount()
      await advance(60_000)
      expect(localApi.renewDeviceLease).toHaveBeenCalledTimes(1)
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="next-session" active />) })
      const stopped = stop.mock.calls.length
      await act(async () => { renewal.reject(new Error('old lease')) })
      expect(stop).toHaveBeenCalledTimes(stopped)
      expect(view.getByText(/持续本地监控已开启/)).toBeTruthy()
    })

    it('does not open hardware for a superseded start request and opens the new session once', async () => {
      const start = deferred<Awaited<ReturnType<typeof localApi.startDocumentMonitor>>>()
      vi.mocked(localApi.startDocumentMonitor).mockReturnValueOnce(start.promise)
      const view = await mount()
      await act(async () => { view.rerender(<ContinuousDocumentMonitor sessionId="next-session" active />) })
      expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
      await act(async () => { start.resolve({ session_id: 'session', status: 'active', latest_event: null, latest_revision: null }) })
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1)
      expect(localApi.registerDevice).toHaveBeenCalledExactlyOnceWith('next-session', 'document_camera', expect.any(String), expect.any(Object))
    })

    it('stops a late getUserMedia result without registering it after privacy pause', async () => {
      const media = deferred<MediaStream>()
      vi.mocked(navigator.mediaDevices.getUserMedia).mockReturnValueOnce(media.promise)
      await mount()
      act(() => window.dispatchEvent(new Event('hsc-privacy-pause')))
      await act(async () => { media.resolve(stream) })
      expect(stop).toHaveBeenCalledTimes(1)
      expect(localApi.registerDevice).not.toHaveBeenCalled()
    })

    it('releases an acquired stream during pending autofocus and never registers it later', async () => {
      const focus = deferred<Awaited<ReturnType<typeof configureDocumentCameraAutofocus>>>()
      vi.mocked(configureDocumentCameraAutofocus).mockReturnValueOnce(focus.promise)
      const view = await mount()
      view.rerender(<ContinuousDocumentMonitor sessionId="session" active={false} />)
      expect(stop).toHaveBeenCalledTimes(1)
      await act(async () => { focus.resolve({ exposed: false, applied: false, requested_mode: null, active_mode: null }) })
      expect(localApi.registerDevice).not.toHaveBeenCalled()
    })
  })
})
