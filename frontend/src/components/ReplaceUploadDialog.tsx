import { useTranslation } from 'react-i18next'
import type { OnConflict } from '@/api/maintenance'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'

/** Asks what to do with chosen files that are named like documents of the KB.
 *  Open while `names` is not empty; closing it uploads nothing. */
export default function ReplaceUploadDialog({
  names,
  onChoose,
  onCancel,
}: {
  names: string[]
  onChoose: (choice: OnConflict) => void
  onCancel: () => void
}) {
  const { t } = useTranslation(['kb', 'common'])
  return (
    <AlertDialog open={names.length > 0} onOpenChange={(open) => !open && onCancel()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t('kb:uploadConflict.title')}</AlertDialogTitle>
          <AlertDialogDescription>{t('kb:uploadConflict.description')}</AlertDialogDescription>
        </AlertDialogHeader>
        <ul className="max-h-40 overflow-y-auto text-[13px] text-foreground">
          {names.map((name) => (
            <li key={name} className="break-all">{name}</li>
          ))}
        </ul>
        <AlertDialogFooter>
          <AlertDialogCancel>{t('common:actions.cancel')}</AlertDialogCancel>
          <AlertDialogAction onClick={() => onChoose('replace')}>{t('kb:uploadConflict.replace')}</AlertDialogAction>
          <AlertDialogAction onClick={() => onChoose('keep_both')}>{t('kb:uploadConflict.keepBoth')}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
