import type { TFunction } from 'i18next'
import { toast } from 'sonner'
import CloudIdList from '@/components/CloudIdList'

/** Name the cloud documents the server could not delete. The toast stays until
 *  it is closed: the ids are needed to delete them by hand. */
export function toastCloudFailed(t: TFunction, ids: string[] | undefined) {
  if (!ids?.length) return
  toast.warning(t('common:cloudDelete.failed', { count: ids.length }), {
    description: (
      <div className="space-y-1">
        <p>{t('common:cloudDelete.byHand')}</p>
        <CloudIdList ids={ids} />
      </div>
    ),
    duration: Infinity,
    closeButton: true,
  })
}
