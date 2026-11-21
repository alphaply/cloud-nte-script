import { computed, ref } from 'vue'
import { darkTheme, type GlobalThemeOverrides } from 'naive-ui'

export type ThemeId = 'emerald' | 'amber' | 'obsidian' | 'everness' | 'ocean'

export interface ThemePreset {
  id: ThemeId
  name: string
  tagline: string
  dark: boolean
  swatch: string
  swatchSecondary: string
  vars: {
    '--bg': string
    '--surface': string
    '--surface-muted': string
    '--surface-hover': string
    '--border': string
    '--border-strong': string
    '--text': string
    '--text-secondary': string
    '--muted': string
    '--accent': string
    '--accent-hover': string
    '--accent-pressed': string
    '--accent-soft': string
    '--accent-border': string
    '--accent-focus-ring': string
    '--sidebar-bg': string
    '--sidebar-surface': string
    '--sidebar-border': string
    '--topbar-bg': string
    '--savebar-bg': string
    '--warning-surface': string
    '--warning-border': string
    '--warning-text': string
    '--code-bg': string
    '--shadow-soft': string
    '--shadow-card': string
  }
}

export const THEME_STORAGE_KEY = 'cloud-nte-theme'

export const TIMEZONE_OPTIONS = [
  { value: 'Asia/Shanghai', label: 'Asia/Shanghai（北京时间 UTC+8）' },
  { value: 'Asia/Singapore', label: 'Asia/Singapore（新加坡 UTC+8）' },
  { value: 'Asia/Tokyo', label: 'Asia/Tokyo（东京 UTC+9）' },
  { value: 'UTC', label: 'UTC（协调世界时）' },
  { value: 'America/Los_Angeles', label: 'America/Los_Angeles（美西）' },
  { value: 'Europe/London', label: 'Europe/London（伦敦）' },
]

export const THEME_PRESETS: ThemePreset[] = [
  {
    id: 'emerald',
    name: '松石青翠',
    tagline: '克制沉稳的青绿灰控制台',
    dark: false,
    swatch: '#0d9488',
    swatchSecondary: '#eef4f2',
    vars: {
      '--bg': '#eef4f2',
      '--surface': '#ffffff',
      '--surface-muted': '#f6faf8',
      '--surface-hover': '#e7f2ef',
      '--border': '#d7e4e0',
      '--border-strong': '#b8ccc6',
      '--text': '#0f2421',
      '--text-secondary': '#3b5550',
      '--muted': '#5e7a74',
      '--accent': '#0d9488',
      '--accent-hover': '#0f766e',
      '--accent-pressed': '#115e59',
      '--accent-soft': '#e6f7f4',
      '--accent-border': '#6ee7d8',
      '--accent-focus-ring': 'rgba(13, 148, 136, 0.16)',
      '--sidebar-bg': '#0c1c19',
      '--sidebar-surface': '#132a26',
      '--sidebar-border': '#1e3d37',
      '--topbar-bg': 'rgba(255, 255, 255, 0.90)',
      '--savebar-bg': 'rgba(255, 255, 255, 0.96)',
      '--warning-surface': '#fef9ec',
      '--warning-border': '#f3d999',
      '--warning-text': '#85580a',
      '--code-bg': '#f2f6f5',
      '--shadow-soft': '0 6px 20px rgba(15, 36, 33, 0.09)',
      '--shadow-card': '0 1px 3px rgba(15, 36, 33, 0.05)',
    },
  },
  {
    id: 'amber',
    name: '暖砂琥珀',
    tagline: '纸感暖白护眼配色',
    dark: false,
    swatch: '#d97706',
    swatchSecondary: '#f4efe6',
    vars: {
      '--bg': '#f4efe6',
      '--surface': '#fffdf9',
      '--surface-muted': '#faf6ee',
      '--surface-hover': '#f2ebde',
      '--border': '#e6decb',
      '--border-strong': '#d1c5ad',
      '--text': '#231d16',
      '--text-secondary': '#574c3f',
      '--muted': '#7a6d5c',
      '--accent': '#d97706',
      '--accent-hover': '#b45309',
      '--accent-pressed': '#92400e',
      '--accent-soft': '#fef3c7',
      '--accent-border': '#f6c453',
      '--accent-focus-ring': 'rgba(217, 119, 6, 0.16)',
      '--sidebar-bg': '#1c1814',
      '--sidebar-surface': '#29231d',
      '--sidebar-border': '#3d342b',
      '--topbar-bg': 'rgba(255, 253, 249, 0.90)',
      '--savebar-bg': 'rgba(255, 253, 249, 0.96)',
      '--warning-surface': '#fff6e5',
      '--warning-border': '#f1cf88',
      '--warning-text': '#8a4b08',
      '--code-bg': '#f5efe4',
      '--shadow-soft': '0 6px 20px rgba(35, 29, 22, 0.10)',
      '--shadow-card': '0 1px 3px rgba(35, 29, 22, 0.05)',
    },
  },
  {
    id: 'obsidian',
    name: '曜石暗夜',
    tagline: '沉浸式深色云游戏主控台',
    dark: true,
    swatch: '#0ea5e9',
    swatchSecondary: '#0b0f17',
    vars: {
      '--bg': '#0b0f17',
      '--surface': '#111827',
      '--surface-muted': '#182234',
      '--surface-hover': '#1e293b',
      '--border': '#1f2d42',
      '--border-strong': '#334155',
      '--text': '#f1f5f9',
      '--text-secondary': '#cbd5e1',
      '--muted': '#8b9bb4',
      '--accent': '#0284c7',
      '--accent-hover': '#0ea5e9',
      '--accent-pressed': '#0369a1',
      '--accent-soft': 'rgba(14, 165, 233, 0.16)',
      '--accent-border': 'rgba(56, 189, 248, 0.42)',
      '--accent-focus-ring': 'rgba(14, 165, 233, 0.24)',
      '--sidebar-bg': '#070a10',
      '--sidebar-surface': '#0f1623',
      '--sidebar-border': '#1e293b',
      '--topbar-bg': 'rgba(17, 24, 39, 0.88)',
      '--savebar-bg': 'rgba(24, 34, 52, 0.96)',
      '--warning-surface': 'rgba(245, 158, 11, 0.14)',
      '--warning-border': 'rgba(251, 191, 36, 0.35)',
      '--warning-text': '#fbbf24',
      '--code-bg': '#090d16',
      '--shadow-soft': '0 10px 28px rgba(0, 0, 0, 0.45)',
      '--shadow-card': '0 2px 6px rgba(0, 0, 0, 0.28)',
    },
  },
  {
    id: 'everness',
    name: '异环霓虹',
    tagline: '都市超自然紫青机能风',
    dark: true,
    swatch: '#7c3aed',
    swatchSecondary: '#0d0b14',
    vars: {
      '--bg': '#0d0b14',
      '--surface': '#161324',
      '--surface-muted': '#1f1b33',
      '--surface-hover': '#282342',
      '--border': '#2c2647',
      '--border-strong': '#413866',
      '--text': '#f3f0ff',
      '--text-secondary': '#cfc8eb',
      '--muted': '#968db8',
      '--accent': '#7c3aed',
      '--accent-hover': '#8b5cf6',
      '--accent-pressed': '#6d28d9',
      '--accent-soft': 'rgba(124, 58, 237, 0.18)',
      '--accent-border': 'rgba(167, 139, 250, 0.45)',
      '--accent-focus-ring': 'rgba(139, 92, 246, 0.26)',
      '--sidebar-bg': '#08060d',
      '--sidebar-surface': '#131020',
      '--sidebar-border': '#251f3d',
      '--topbar-bg': 'rgba(22, 19, 36, 0.88)',
      '--savebar-bg': 'rgba(31, 27, 51, 0.96)',
      '--warning-surface': 'rgba(245, 158, 11, 0.14)',
      '--warning-border': 'rgba(251, 191, 36, 0.35)',
      '--warning-text': '#fbbf24',
      '--code-bg': '#0f0c1a',
      '--shadow-soft': '0 10px 28px rgba(0, 0, 0, 0.48)',
      '--shadow-card': '0 2px 6px rgba(0, 0, 0, 0.32)',
    },
  },
  {
    id: 'ocean',
    name: '晴空蓝白',
    tagline: '经典高对比石板蓝白',
    dark: false,
    swatch: '#2563eb',
    swatchSecondary: '#f1f5f9',
    vars: {
      '--bg': '#f1f5f9',
      '--surface': '#ffffff',
      '--surface-muted': '#f8fafc',
      '--surface-hover': '#eff6ff',
      '--border': '#e2e8f0',
      '--border-strong': '#cbd5e1',
      '--text': '#0f172a',
      '--text-secondary': '#334155',
      '--muted': '#64748b',
      '--accent': '#2563eb',
      '--accent-hover': '#1d4ed8',
      '--accent-pressed': '#1e40af',
      '--accent-soft': '#eff6ff',
      '--accent-border': '#93c5fd',
      '--accent-focus-ring': 'rgba(37, 99, 235, 0.16)',
      '--sidebar-bg': '#0f172a',
      '--sidebar-surface': '#1e293b',
      '--sidebar-border': '#334155',
      '--topbar-bg': 'rgba(255, 255, 255, 0.92)',
      '--savebar-bg': 'rgba(255, 255, 255, 0.96)',
      '--warning-surface': '#fff8ec',
      '--warning-border': '#f1d49b',
      '--warning-text': '#8b5605',
      '--code-bg': '#f4f6f9',
      '--shadow-soft': '0 6px 20px rgba(30, 54, 82, 0.10)',
      '--shadow-card': '0 1px 3px rgba(15, 23, 42, 0.05)',
    },
  },
]

const PRESET_MAP: Record<ThemeId, ThemePreset> = Object.fromEntries(
  THEME_PRESETS.map(item => [item.id, item]),
) as Record<ThemeId, ThemePreset>

export function isThemeId(value: string | null | undefined): value is ThemeId {
  return !!value && value in PRESET_MAP
}

export function readSavedThemeId(): ThemeId {
  try {
    if (typeof localStorage !== 'undefined') {
      const saved = localStorage.getItem(THEME_STORAGE_KEY)
      if (isThemeId(saved)) return saved
    }
  } catch {
    // Ignore storage quota / sandbox restrictions
  }
  return 'emerald'
}

export function applyThemeToDom(preset: ThemePreset): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  root.dataset.theme = preset.id
  root.style.colorScheme = preset.dark ? 'dark' : 'light'
  for (const [key, value] of Object.entries(preset.vars)) {
    root.style.setProperty(key, value)
  }
}

export function buildThemeOverrides(preset: ThemePreset): GlobalThemeOverrides {
  const v = preset.vars
  const infoColor = preset.dark ? '#38bdf8' : v['--accent']
  const successColor = preset.dark ? '#34d399' : '#059669'
  const warningColor = preset.dark ? '#fbbf24' : '#d97706'
  const errorColor = preset.dark ? '#f87171' : '#dc2626'

  return {
    common: {
      primaryColor: v['--accent'],
      primaryColorHover: v['--accent-hover'],
      primaryColorPressed: v['--accent-pressed'],
      primaryColorSuppl: v['--accent-hover'],
      infoColor,
      successColor,
      warningColor,
      errorColor,
      // textColorBase is used by Naive UI as foreground on solid primary/status buttons & tags.
      textColorBase: '#ffffff',
      textColor1: v['--text'],
      textColor2: v['--text-secondary'],
      textColor3: v['--muted'],
      borderColor: v['--border-strong'],
      dividerColor: v['--border'],
      cardColor: v['--surface'],
      modalColor: v['--surface'],
      popoverColor: v['--surface'],
      tableColor: v['--surface'],
      inputColor: v['--surface'],
      actionColor: v['--surface-muted'],
      hoverColor: v['--surface-hover'],
      bodyColor: v['--bg'],
      borderRadius: '8px',
      borderRadiusSmall: '6px',
      fontFamily: '"Inter", "PingFang SC", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif',
      fontSize: '13px',
    },
    Button: {
      borderRadiusMedium: '8px',
      borderRadiusSmall: '6px',
      borderRadiusTiny: '5px',
      fontWeight: '500',
      heightMedium: '34px',
      heightSmall: '28px',
      colorPrimary: v['--accent'],
      colorHoverPrimary: v['--accent-hover'],
      colorPressedPrimary: v['--accent-pressed'],
      colorFocusPrimary: v['--accent-hover'],
      colorDisabledPrimary: v['--accent'],
      textColorPrimary: '#ffffff',
      textColorHoverPrimary: '#ffffff',
      textColorPressedPrimary: '#ffffff',
      textColorFocusPrimary: '#ffffff',
      textColorDisabledPrimary: '#ffffff',
      borderPrimary: `1px solid ${v['--accent']}`,
      borderHoverPrimary: `1px solid ${v['--accent-hover']}`,
      borderPressedPrimary: `1px solid ${v['--accent-pressed']}`,
      borderFocusPrimary: `1px solid ${v['--accent-hover']}`,
      borderDisabledPrimary: `1px solid ${v['--accent']}`,
      colorSecondary: v['--surface-muted'],
      colorSecondaryHover: v['--surface-hover'],
    },
    Input: {
      borderRadius: '8px',
      color: v['--surface'],
      colorFocus: v['--surface'],
      border: `1px solid ${v['--border-strong']}`,
      borderHover: `1px solid ${v['--muted']}`,
      borderFocus: `1px solid ${v['--accent']}`,
      boxShadowFocus: `0 0 0 2px ${v['--accent-focus-ring']}`,
    },
    Select: {
      peers: {
        InternalSelection: {
          borderRadius: '8px',
          color: v['--surface'],
          border: `1px solid ${v['--border-strong']}`,
          borderHover: `1px solid ${v['--muted']}`,
          borderActive: `1px solid ${v['--accent']}`,
          borderFocus: `1px solid ${v['--accent']}`,
          boxShadowActive: `0 0 0 2px ${v['--accent-focus-ring']}`,
          boxShadowFocus: `0 0 0 2px ${v['--accent-focus-ring']}`,
        },
      },
    },
    Radio: {
      buttonColor: v['--surface'],
      buttonColorActive: v['--accent'],
      buttonTextColor: v['--text-secondary'],
      buttonTextColorHover: v['--accent'],
      buttonTextColorActive: '#ffffff',
      buttonBorderColor: v['--border-strong'],
      buttonBorderColorActive: v['--accent'],
      dotColorActive: v['--accent'],
    },
    Card: {
      borderRadius: '12px',
      color: v['--surface'],
      borderColor: v['--border'],
      titleFontWeight: '600',
      titleTextColor: v['--text'],
    },
    Modal: {
      borderRadius: '12px',
      color: v['--surface'],
    },
    Drawer: {
      color: v['--surface'],
    },
    Tag: {
      borderRadius: '6px',
    },
    Switch: {
      railColorActive: v['--accent'],
    },
    Alert: {
      borderRadius: '8px',
    },
  }
}

export const currentThemeId = ref<ThemeId>(readSavedThemeId())
export const currentTheme = computed<ThemePreset>(() => PRESET_MAP[currentThemeId.value])
export const naiveBaseTheme = computed(() => (currentTheme.value.dark ? darkTheme : null))
export const naiveThemeOverrides = computed<GlobalThemeOverrides>(() =>
  buildThemeOverrides(currentTheme.value),
)

export function setTheme(id: ThemeId): ThemePreset {
  const preset = PRESET_MAP[id] ?? PRESET_MAP.emerald
  currentThemeId.value = preset.id
  applyThemeToDom(preset)
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(THEME_STORAGE_KEY, preset.id)
    }
  } catch {
    // Ignore storage restrictions
  }
  return preset
}

applyThemeToDom(currentTheme.value)
