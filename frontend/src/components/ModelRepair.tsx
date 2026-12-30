import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Loader2 } from 'lucide-react'

/** Set a new model while the stored one cannot be used (a 409, #968).
 *
 *  The other settings cannot be shown until then, so this is the only field.
 *  `onSave` reports its own errors. */
export default function ModelRepair({ onSave }: { onSave: (model: string) => Promise<void> }) {
  const { t } = useTranslation(['common', 'settings'])
  const [model, setModel] = useState('')
  const [saving, setSaving] = useState(false)

  return (
    <form
      className="mt-2 flex items-end gap-2"
      onSubmit={async (e) => {
        e.preventDefault()
        setSaving(true)
        try {
          await onSave(model.trim())
        } finally {
          setSaving(false)
        }
      }}
    >
      <label className="flex-1 text-[12px] font-medium text-foreground">
        {t('common:fields.model')}
        <input
          value={model}
          disabled={saving}
          onChange={(e) => setModel(e.target.value)}
          placeholder="gpt-5.4"
          className="mt-1 w-full h-9 rounded-md border border-input bg-background px-3 text-[13px] font-mono2 outline-none focus-visible:ring-2 focus-visible:ring-ring"
        />
      </label>
      <button
        type="submit"
        disabled={saving || model.trim() === ''}
        className="inline-flex items-center gap-1.5 h-9 px-4 rounded-xl bg-accent-brand text-white text-[13px] font-medium hover:bg-accent-brand/90 transition-colors disabled:opacity-50"
      >
        {saving && <Loader2 className="w-4 h-4 animate-spin" />}
        {t('settings:saveChanges')}
      </button>
    </form>
  )
}
