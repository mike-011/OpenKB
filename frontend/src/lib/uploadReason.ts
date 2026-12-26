import type { TFunction } from 'i18next'

/** Why a file was not added, in the language of the interface. The server's
 *  `reason_code` picks the text; without a known code its `message` is shown. */
export function uploadReason(t: TFunction, file: { reason_code?: string | null; message?: string }) {
  const message = file.message ?? ''
  if (!file.reason_code) return message
  return t(`kb:upload.failReason.${file.reason_code}`, { defaultValue: message })
}
