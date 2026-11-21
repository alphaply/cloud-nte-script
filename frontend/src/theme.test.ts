import { describe, expect, it } from 'vitest'
import {
  THEME_PRESETS,
  TIMEZONE_OPTIONS,
  buildThemeOverrides,
  currentThemeId,
  naiveBaseTheme,
  setTheme,
} from './theme'

describe('UI theme presets and button contrast', () => {
  it('provides five distinct light, warm, and dark palettes', () => {
    expect(THEME_PRESETS.map(p => p.id)).toEqual([
      'emerald',
      'amber',
      'obsidian',
      'everness',
      'ocean',
    ])
    expect(new Set(THEME_PRESETS.map(p => p.swatch)).size).toBe(5)
    expect(THEME_PRESETS.filter(p => p.dark)).toHaveLength(2)
    expect(TIMEZONE_OPTIONS.some(z => z.value === 'Asia/Shanghai')).toBe(true)
  })

  it('guarantees readable white text on every primary button to prevent dark-on-dark contrast bugs', () => {
    for (const preset of THEME_PRESETS) {
      const overrides = buildThemeOverrides(preset)
      expect(overrides.common?.textColorBase).toBe('#ffffff')
      expect(overrides.Button?.textColorPrimary).toBe('#ffffff')
      expect(overrides.Button?.textColorHoverPrimary).toBe('#ffffff')
      expect(overrides.Button?.textColorPressedPrimary).toBe('#ffffff')
      expect(overrides.Button?.textColorFocusPrimary).toBe('#ffffff')
      expect(overrides.Button?.colorPrimary).toBe(preset.vars['--accent'])
      expect(overrides.Radio?.buttonTextColorActive).toBe('#ffffff')
    }
  })

  it('switches between light and dark Naive base themes and restores cleanly', () => {
    setTheme('obsidian')
    expect(currentThemeId.value).toBe('obsidian')
    expect(naiveBaseTheme.value).not.toBeNull()

    setTheme('amber')
    expect(currentThemeId.value).toBe('amber')
    expect(naiveBaseTheme.value).toBeNull()

    setTheme('emerald')
    expect(currentThemeId.value).toBe('emerald')
    expect(naiveBaseTheme.value).toBeNull()
  })
})
