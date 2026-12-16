import type { InstallationSetupStatus } from '../types'

// Synthetic host for entry/recovery tests. App still evaluates the real
// installation and consent gates before it can start or resume a lesson.
export function installedTrial(childCount: number): InstallationSetupStatus {
  return {
    schema: 'hsc.installation-setup.v1', existing_family: true, complete: true,
    parent_pin_configured: true, smtp_configured: true, smtp_secret_check_required: true,
    active_child_count: childCount, children_missing_email_recipient: 0,
    children_missing_email_test: 0, next_step: 'complete'
  }
}

export const readyTrialConfig = {
  model: { configured: true },
  cloud_permissions: { cloud_model_text_allowed: true, cloud_audio_allowed: true },
  privacy_paused: false
}

export const trialDesktop = {
  getReportDeliverySecretStatus: async () => ({ smtpPasswordConfigured: true }),
  getQwenRealtimeSettings: async () => ({ configured: true, enabled: true }),
  getRuntimeConfig: async () => ({ status: 'ready', localApiUrl: 'http://127.0.0.1:19001', sessionToken: 'synthetic-entry' })
}
