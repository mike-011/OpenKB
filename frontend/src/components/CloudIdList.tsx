import { useTranslation } from 'react-i18next'

/** PageIndex Cloud document ids, to be read and copied; scrolls when long. */
export default function CloudIdList({ ids }: { ids: string[] }) {
  const { t } = useTranslation('common')
  return (
    <ul
      tabIndex={0}
      aria-label={t('cloudDelete.listLabel')}
      className="max-h-32 overflow-y-auto select-text rounded-md border border-[hsl(var(--glass-border))] px-2 py-1 text-[11.5px] font-mono2 break-all"
    >
      {ids.map((id) => (
        <li key={id}>{id}</li>
      ))}
    </ul>
  )
}
