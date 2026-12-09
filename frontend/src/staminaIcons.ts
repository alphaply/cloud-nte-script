import { WIKI_ITEM_ICONS } from './wikiItemIcons'

export interface CatalogMaterial {
  id: string
  name: string
  icon: string
  common?: boolean
}

export interface CatalogEntry {
  id: string
  category: string
  name: string
  aliases: string[]
  materials: CatalogMaterial[]
  icon: string
  entrance: string
  stamina_cost: number
  supports_double: boolean
  runnable: boolean
  status_note: string
}

export function staminaIconUrl(icon?: string | null): string {
  const clean = (icon || '').trim()
  if (!clean) return '/stamina-icons/material.png'
  if (clean.startsWith('/')) return clean
  return '/stamina-icons/' + (clean.includes('.') ? clean : `${clean}.png`)
}

export function fallbackStaminaIcon(event: Event): void {
  const img = event.target as HTMLImageElement | null
  if (img && !img.src.endsWith('/stamina-icons/material.png')) {
    img.src = '/stamina-icons/material.png'
  }
}

export function buildMaterialIndex(
  targetInfo?: Record<string, Record<string, CatalogEntry>> | null,
): Map<string, { material: CatalogMaterial; entry: CatalogEntry }> {
  const map = new Map<string, { material: CatalogMaterial; entry: CatalogEntry }>()
  if (!targetInfo) return map
  for (const group of Object.values(targetInfo)) {
    for (const entry of Object.values(group)) {
      for (const material of entry.materials || []) {
        if (!map.has(material.name)) {
          map.set(material.name, { material, entry })
        }
      }
    }
  }
  return map
}

export function lookupItemIcon(
  name: string,
  materialIndex?: Map<string, { material: CatalogMaterial; entry: CatalogEntry }>,
): string | null {
  const clean = name.trim()
  if (!clean) return null
  const fromCatalog = materialIndex?.get(clean)?.material.icon
  if (fromCatalog) return fromCatalog
  return WIKI_ITEM_ICONS[clean] ?? null
}
