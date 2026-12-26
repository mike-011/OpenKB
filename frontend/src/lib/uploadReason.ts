import type { TFunction } from 'i18next'

/** The numbers of a document over the agreed context length, in tokens. */
export type ReasonDetails = { size: number; limit: number; context_length: number }

/** Why a file was not added, in the language of the interface. The server's
 *  `reason_code` picks the text; without a known code its `message` is shown. */
export function uploadReason(
  t: TFunction,
  file: { reason_code?: string | null; reason_details?: ReasonDetails | null; message?: string },
) {
  const message = file.message ?? ''
  if (!file.reason_code) return message
  if (file.reason_code === 'document_too_long' && file.reason_details) {
    return t('kb:upload.overContextLength', { ...file.reason_details })
  }
  return t(`kb:upload.failReason.${file.reason_code}`, { defaultValue: message })
}
