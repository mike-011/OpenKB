import { useTranslation } from 'react-i18next'
import CloudIdList from '@/components/CloudIdList'
import type { WatchEventItem } from '@/api/maintenance'

/** The cloud documents the folder watch could not delete. All recent events
 *  count, not only the ones shown: the ids are needed to delete them by hand. */
export default function WatchCloudFailed({ events }: { events: WatchEventItem[] | undefined }) {
  const { t } = useTranslation()
  const ids = [
    ...new Set(
      (events ?? []).flatMap((e) =>
        Array.isArray(e.data?.cloud_failed) ? (e.data.cloud_failed as string[]) : [],
      ),
    ),
  ]
  if (!ids.length) return null
  return (
    <div
      role="alert"
      className="mt-3 space-y-1 rounded-lg bg-amber-50 dark:bg-amber-500/10 border border-amber-200/70 dark:border-amber-500/25 px-3 py-2 text-[12px] text-amber-700 dark:text-amber-400"
    >
      <p className="font-medium">{t('common:cloudDelete.failed', { count: ids.length })}</p>
      <p>{t('common:cloudDelete.byHand')}</p>
      <CloudIdList ids={ids} />
    </div>
  )
}
