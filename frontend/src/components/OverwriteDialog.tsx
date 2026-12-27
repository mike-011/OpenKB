import { useTranslation } from "react-i18next"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"

export interface OverwriteQuestion {
  kind: "deck" | "skill"
  name: string
  answer: (yes: boolean) => void
}

/** Asks before a new deck or skill takes the place of one with the same name. */
export default function OverwriteDialog({ question }: { question: OverwriteQuestion | null }) {
  const { t } = useTranslation(["chat", "common"])
  if (!question) return null
  return (
    <AlertDialog open onOpenChange={(open) => !open && question.answer(false)}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle className="break-words">
            {t(question.kind === "deck" ? "chat:overwrite.deck" : "chat:overwrite.skill", { name: question.name })}
          </AlertDialogTitle>
          <AlertDialogDescription>{t("chat:overwrite.description")}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{t("common:actions.cancel")}</AlertDialogCancel>
          <AlertDialogAction onClick={() => question.answer(true)}>{t("chat:overwrite.replace")}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
