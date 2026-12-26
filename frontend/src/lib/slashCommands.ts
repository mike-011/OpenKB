import { Presentation, Sparkles, Waypoints, type LucideIcon } from "lucide-react"

export interface SlashCommand {
  id: string
  cmd: string
  icon: LucideIcon
}

/**
 * Slash commands for generators. Plain text (no command) is a grounded chat turn
 * that answers questions from the wiki — asking IS the default, so there is no
 * separate `/ask` command. `/html` is intentionally absent. KB-lifecycle actions
 * (recompile / add documents) deliberately live on the KB's own surface (the
 * settings gear + Documents pane), NOT here — chat is for Q&A and generation.
 *
 * `id`/`cmd`/`icon` are code; user-facing `label`/`desc` are looked up at render
 * time via `t(\`commands.${id}.label|desc\`)` (i18n `chat` namespace).
 */
export const slashCommands: SlashCommand[] = [
  { id: "deck", cmd: "/deck", icon: Presentation },
  { id: "skill", cmd: "/skill", icon: Sparkles },
  { id: "visualize", cmd: "/visualize", icon: Waypoints },
]
