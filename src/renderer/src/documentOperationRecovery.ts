import type { ApiError } from './api'

export type DocumentDeliveryReceipt = {
  session_id: string; client_action_id: string; operation: 'ocr' | 'revision'
  status: 'saved' | 'unconfirmed'; local_only: true; replay_allowed: false
  previous_monitor_generation?: true
  artifact_id?: string; revision_id?: string | null
}

function validate(value: DocumentDeliveryReceipt, sessionId: string): void {
  if (!value || value.session_id !== sessionId || typeof value.client_action_id !== 'string' || !value.client_action_id
    || value.client_action_id.length > 200
    || !['ocr', 'revision'].includes(value.operation) || !['saved', 'unconfirmed'].includes(value.status)
    || value.local_only !== true || value.replay_allowed !== false
    || (value.previous_monitor_generation !== undefined && (value.previous_monitor_generation !== true || value.status !== 'unconfirmed'))
    || (value.status === 'unconfirmed' && (value.artifact_id !== undefined || value.revision_id !== undefined))
    || (value.status === 'saved' && (typeof value.artifact_id !== 'string' || !value.artifact_id
      || (value.operation === 'revision' ? typeof value.revision_id !== 'string' || !value.revision_id : value.revision_id !== null)))) {
    throw new Error('DOCUMENT_RECOVERY_SCOPE_MISMATCH')
  }
}

export function validateDocumentReceiptList(pending: DocumentDeliveryReceipt[], sessionId: string): void {
  if (!Array.isArray(pending) || pending.length > 128) throw new Error('DOCUMENT_RECOVERY_INVALID')
  for (const value of pending) validate(value, sessionId)
  if (new Set(pending.map(value => value.client_action_id)).size !== pending.length) throw new Error('DOCUMENT_RECOVERY_DUPLICATE')
}

function temporaryAckFailure(error: unknown): boolean {
  if (error instanceof DOMException && error.name === 'TimeoutError') return true
  if (!(error instanceof Error) || !('status' in error) || !('code' in error)) return false
  const { status, code } = error as ApiError
  return status === undefined ? code === 'LOCAL_SERVICE_OFFLINE' :
    status === 408 || (status >= 500 && status < 600)
}

// Query/acknowledge delivery only; never replay OCR, a page review, or teaching.
export async function recoverDocumentOperations(sessionId: string,
  read: (session: string) => Promise<DocumentDeliveryReceipt[]>,
  acknowledge: (session: string, operation: 'ocr' | 'revision', actionId: string) => Promise<DocumentDeliveryReceipt>,
  current: () => boolean): Promise<{ saved: number; unconfirmed: number; historical: number }> {
  const pending = await read(sessionId)
  validateDocumentReceiptList(pending, sessionId)
  if (!current()) throw new DOMException('Recovery cancelled', 'AbortError')
  const saved = pending.filter(value => value.status === 'saved')
  const historical = pending.filter(value => value.previous_monitor_generation).length
  // The validated GET proves persistence. ACK only clears a notification. Leave
  // slow deliveries in SQLite for the next recovery instead of holding the camera.
  const ackDeadline = performance.now() + 2_500
  for (const value of saved) {
    if (!current()) throw new DOMException('Recovery cancelled', 'AbortError')
    if (performance.now() >= ackDeadline) break
    let receipt: DocumentDeliveryReceipt
    try {
      receipt = await acknowledge(sessionId, value.operation, value.client_action_id)
    } catch (error) {
      if (!current()) throw new DOMException('Recovery cancelled', 'AbortError')
      if (temporaryAckFailure(error)) break
      throw error
    }
    if (!current()) throw new DOMException('Recovery cancelled', 'AbortError')
    validate(receipt, sessionId)
    if (receipt.status !== 'saved' || receipt.client_action_id !== value.client_action_id || receipt.operation !== value.operation
      || receipt.artifact_id !== value.artifact_id || receipt.revision_id !== value.revision_id) throw new Error('DOCUMENT_RECOVERY_SOURCE_CHANGED')
  }
  return { saved: saved.length, unconfirmed: pending.length - saved.length - historical, historical }
}
