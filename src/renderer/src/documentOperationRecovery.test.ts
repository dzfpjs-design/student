import { expect, it, vi } from 'vitest'
import { ApiError } from './api'
import { recoverDocumentOperations, type DocumentDeliveryReceipt } from './documentOperationRecovery'

const receipt: DocumentDeliveryReceipt = { session_id: 'session', client_action_id: 'original', operation: 'revision',
  status: 'saved', local_only: true, replay_allowed: false, artifact_id: 'page', revision_id: 'version' }
const unconfirmed: DocumentDeliveryReceipt = { session_id: 'session', client_action_id: 'pending', operation: 'ocr',
  status: 'unconfirmed', local_only: true, replay_allowed: false }

it('acknowledges saved delivery only and leaves an unconfirmed original request untouched', async () => {
  const read = vi.fn().mockResolvedValue([receipt, unconfirmed])
  const ack = vi.fn().mockResolvedValue(receipt)
  await expect(recoverDocumentOperations('session', read, ack, () => true)).resolves.toEqual({ saved: 1, unconfirmed: 1, historical: 0 })
  expect(ack).toHaveBeenCalledExactlyOnceWith('session', 'revision', 'original')
})

it.each([
  new ApiError('service offline', undefined, 'LOCAL_SERVICE_OFFLINE'), new ApiError('busy', 503),
  new ApiError('request timeout', 408), new DOMException('timeout', 'TimeoutError'),
])('keeps verified results saved when delivery confirmation is temporarily unavailable', async error => {
  const pending = new Map(Array.from({ length: 126 }, (_, index) => {
    const id = 'action-' + index
    return [id, { ...receipt, client_action_id: id }]
  }))
  const read = async () => [...pending.values(), unconfirmed,
    { ...unconfirmed, client_action_id: 'previous', previous_monitor_generation: true as const }]
  const ack = vi.fn().mockRejectedValue(error)
  await expect(recoverDocumentOperations('session', read, ack, () => true)).resolves.toEqual({
    saved: 126, unconfirmed: 1, historical: 1,
  })
  expect(ack).toHaveBeenCalledOnce()
  expect(pending.size).toBe(126)
  const healthyAck = async (_session: string, _operation: string, id: string) => {
    const delivered = pending.get(id)!
    pending.delete(id)
    return delivered
  }
  await recoverDocumentOperations('session', read, healthyAck, () => true)
  expect(pending.size).toBe(0)
})

it('leaves remaining verified notices for later when even successful acknowledgements are slow', async () => {
  const clock = vi.spyOn(performance, 'now').mockReturnValue(1000)
  try {
    const second = { ...receipt, client_action_id: 'other-action' }
    const ack = vi.fn(async () => {
      clock.mockReturnValue(5000)
      return receipt
    })
    await expect(recoverDocumentOperations('session', async () => [receipt, second], ack, () => true)).resolves.toEqual({
      saved: 2, unconfirmed: 0, historical: 0,
    })
    expect(ack).toHaveBeenCalledOnce()
  } finally { clock.mockRestore() }
})

it.each([new ApiError('forbidden', 403), new ApiError('mismatch', 409, 'DOCUMENT_RECEIPT_IDENTITY_CONFLICT'),
  new ApiError('changed', undefined, 'LOCAL_SERVICE_CHANGED'), new SyntaxError('invalid acknowledgement')])(
  'propagates authorization, scope and malformed-response errors', async error => {
    await expect(recoverDocumentOperations('session', async () => [receipt],
      async () => { throw error }, () => true)).rejects.toBe(error)
  })

it('does not defer a transient ACK after cancellation and does not dismiss an unreadable pending list', async () => {
  let current = true
  await expect(recoverDocumentOperations('session', async () => [receipt], async () => {
    current = false
    throw new ApiError('service offline', undefined, 'LOCAL_SERVICE_OFFLINE')
  }, () => current)).rejects.toMatchObject({ name: 'AbortError' })
  const offline = new ApiError('service offline', undefined, 'LOCAL_SERVICE_OFFLINE')
  await expect(recoverDocumentOperations('session', async () => { throw offline }, vi.fn(), () => true)).rejects.toBe(offline)
})

it('validates the entire list before cleanup including contradictory unconfirmed outcomes', async () => {
  const ack = vi.fn()
  await expect(recoverDocumentOperations('session', async () =>
    [receipt, { ...unconfirmed, artifact_id: 'unexpected' }], ack, () => true)).rejects.toThrow('SCOPE_MISMATCH')
  expect(ack).not.toHaveBeenCalled()
})

it.each([{ session_id: 'other-child-session' }, { replay_allowed: true }, { artifact_id: '' }])('rejects an invalid scoped receipt %j', async change => {
  const ack = vi.fn()
  await expect(recoverDocumentOperations('session', async () => [{ ...receipt, ...change }] as DocumentDeliveryReceipt[], ack, () => true)).rejects.toThrow()
  expect(ack).not.toHaveBeenCalled()
})

it('does not acknowledge results after the active session was superseded', async () => {
  const ack = vi.fn()
  await expect(recoverDocumentOperations('session', async () => [receipt], ack, () => false)).rejects.toMatchObject({ name: 'AbortError' })
  expect(ack).not.toHaveBeenCalled()
})

it('rejects a different source returned during acknowledgment', async () => {
  await expect(recoverDocumentOperations('session', async () => [receipt], async () => ({ ...receipt, revision_id: 'other-version' }), () => true))
    .rejects.toThrow('SOURCE_CHANGED')
})
