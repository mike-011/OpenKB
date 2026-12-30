import { apiFetch } from "@/api/client"

/** An entry that cannot be used is removed by its id: its name can be damaged or missing (#977). */
export function removeSource(kb: string, entry: { name: string; entry_id?: string }) {
  const which = entry.entry_id ? { entry_id: entry.entry_id } : { name: entry.name }
  return apiFetch("/api/v1/connectors/remove", { method: "POST", body: { kb, ...which } })
}
