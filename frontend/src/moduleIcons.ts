import type { Component } from 'vue'
import {
  Armchair, Camera, CarFront, CloudDownload, Coffee, Droplets, Gavel, Gift, HandCoins, Layers,
  LayoutGrid, ListChecks, Mail, MapPinned, PawPrint, Store, Ticket, TrainFront, Truck, Volleyball, WandSparkles, Zap,
} from 'lucide-vue-next'
import type { components } from './generated/api'

type ModuleKind = components['schemas']['ModuleInstance']['kind']
type Tone = 'blue' | 'teal' | 'amber' | 'rose' | 'violet' | 'slate'
type ModuleIcon = { glyph: Component; tone: Tone }

const catalog = {
  cloud_check:      { glyph: CloudDownload, tone: 'blue' },
  mail:             { glyph: Mail,          tone: 'blue' },
  redeem:           { glyph: Ticket,        tone: 'amber' },
  stamina:          { glyph: Zap,           tone: 'amber' },
  coffee:           { glyph: Coffee,        tone: 'amber' },
  furniture:        { glyph: Armchair,      tone: 'violet' },
  courier:          { glyph: Truck,         tone: 'teal' },
  pearls:           { glyph: Gavel,         tone: 'amber' },
  auction:          { glyph: HandCoins,     tone: 'teal' },
  fountain:         { glyph: Droplets,      tone: 'blue' },
  gifts:            { glyph: Gift,          tone: 'rose' },
  activity_rewards: { glyph: ListChecks,    tone: 'teal' },
  city_vitality:    { glyph: Store,         tone: 'amber' },
  witch:            { glyph: WandSparkles,  tone: 'violet' },
  heist:            { glyph: PawPrint,      tone: 'rose' },
  overworld:        { glyph: MapPinned,     tone: 'teal' },
  overworld_v2:     { glyph: CarFront,      tone: 'blue' },
  bagel:            { glyph: Camera,        tone: 'rose' },
  volleyball:       { glyph: Volleyball,    tone: 'violet' },
  anomaly_chess:    { glyph: LayoutGrid,    tone: 'violet' },
  trackless_realm:  { glyph: TrainFront,    tone: 'teal' },
} satisfies Record<ModuleKind, ModuleIcon>

const icons = new Map<string, ModuleIcon>(Object.entries(catalog))
const fallback: ModuleIcon = { glyph: Layers, tone: 'slate' }

export function moduleIcon(kind: string): ModuleIcon {
  return icons.get(kind) ?? fallback
}
