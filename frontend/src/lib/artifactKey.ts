import type { Artifact } from "@/components/ArtifactCard"

/** Stable identity for a viewable artifact (graph is one-per-kb; deck by name). */
export function artifactKey(a: Artifact): string {
  if (a.type === "graph") return `graph:${a.kb}`
  if (a.type === "file") return `file:${a.kb}/${a.path}`
  return `${a.type}:${a.kb}/${a.name}`
}
