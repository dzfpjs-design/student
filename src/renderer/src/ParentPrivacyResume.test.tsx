import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, afterEach, expect, test, vi } from 'vitest'
import { localApi, resetRuntimeCache } from './api'
import { privacyStopKey } from './deviceCommandReceipt'
import { ParentPrivacyResume } from './ParentPrivacyResume'

const target = { sessionId: 'test-session', childId: 'test-child' }
const key = privacyStopKey(target.sessionId)
const paused = {
  session_id: target.sessionId, child_id: target.childId, observation_revision: 4,
  observation_generation: 'b'.repeat(64), state: 'homework_capture', status: 'active',
  observation_status: 'paused', full_privacy_paused: true,
}
const ready = { ...paused, observation_revision: 6, observation_status: 'enabled', full_privacy_paused: false }
const reply = (body: unknown) => new Response(JSON.stringify(body), { status: 200 })
const fetcher = vi.fn()
const released = vi.fn()
const panel = () => render(<ParentPrivacyResume target={target} name="小宁" onReleased={released} />)
const submit = async () => fireEvent.click(await screen.findByRole('button', { name: '解除本次隐私暂停' }))
const receipt = (init: RequestInit) => reply({
  ...ready, observation_control: {
    ...JSON.parse(init.body as string), operation: 'enabled', requested_scope: 'all',
    result_revision: 6, effect: 'applied', applied: true, fresh: true
  }
})
beforeEach(async () => {
  resetRuntimeCache()
  fetcher.mockReset()
  released.mockClear()
  localStorage.setItem(key, 'stopped')
  Object.defineProperty(window, 'desktop', { value: undefined, configurable: true })
  vi.stubGlobal('fetch', fetcher)
  fetcher.mockResolvedValueOnce(reply({ parent_token: 'test-only-parent' }))
  await localApi.parentUnlock('1234', false)
})
afterEach(() => { cleanup(); localStorage.removeItem(key); resetRuntimeCache(); vi.unstubAllGlobals() })

test('global voice pause specifies all devices and PIN release checks the persisted session before clearing local protection', async () => {
  fetcher.mockResolvedValueOnce(reply(paused))
  await localApi.pauseObservation(target.sessionId, 'all')
  expect(JSON.parse(fetcher.mock.calls[1][1].body)).toMatchObject({ scope: 'all' })
  fetcher.mockResolvedValueOnce(reply({ session: paused }))
    .mockImplementationOnce(async (_url, init) => receipt(init))
    .mockResolvedValueOnce(reply({ session: ready }))
  panel()
  await submit()
  await screen.findByText(/全局暂停已解除/)
  const init = fetcher.mock.calls[3][1]
  expect(new Headers(init.headers).get('X-HSC-Parent')).toBe('test-only-parent')
  expect(JSON.parse(init.body)).toMatchObject({ expected_revision: 4, expected_generation: 'b'.repeat(64), scope: 'all' })
  expect(localStorage.getItem(key)).toBeNull()
  expect(released).toHaveBeenCalledOnce()
})

test.each(['other-child', 'new-stop', 'offline'])('a successful receipt alone cannot remove local protection for %s', async reason => {
  fetcher.mockResolvedValueOnce(reply({ session: paused }))
    .mockImplementationOnce(async (_url, init) => receipt(init))
    .mockImplementationOnce(async () => reason === 'offline' ? Promise.reject(Error()) : reply({ session:
      reason === 'other-child' ? { ...ready, child_id: 'different-child' } : { ...paused, observation_revision: 7 } }))
  panel()
  await submit()
  await screen.findByRole('alert')
  expect(localStorage.getItem(key)).toBe('stopped')
  expect(released).not.toHaveBeenCalled()
})

test('a later stop invalidates even a parent release waiting for the original receipt', async () => {
  let done!: () => void
  fetcher.mockResolvedValueOnce(reply({ session: paused }))
    .mockImplementationOnce((_url, init) => new Promise(resolve => { done = () => resolve(receipt(init)) }))
  panel()
  await submit()
  await vi.waitFor(() => expect(done).toBeTypeOf('function'))
  await act(async () => {
    window.dispatchEvent(new CustomEvent('hsc-privacy-pause'))
    done()
  })
  await screen.findByRole('alert')
  expect(localStorage.getItem(key)).toBe('stopped')
  expect(released).not.toHaveBeenCalled()
})
