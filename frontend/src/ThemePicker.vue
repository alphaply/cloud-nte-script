<script setup lang="ts">
import { ref } from 'vue'
import { NButton, NPopover } from 'naive-ui'
import { THEME_PRESETS, currentTheme, currentThemeId, setTheme, type ThemeId } from './theme'

const open = ref(false)

function pick(id: ThemeId) {
  setTheme(id)
  open.value = false
}
</script>

<template>
  <NPopover
    v-model:show="open"
    trigger="click"
    placement="bottom-end"
    :show-arrow="false"
    style="padding: 8px; width: 244px;"
  >
    <template #trigger>
      <NButton
        size="small"
        quaternary
        class="theme-trigger"
        aria-label="切换界面主题"
        :title="`当前主题：${currentTheme.name}（点击切换）`"
      >
        <span class="theme-trigger-inner">
          <svg
            class="theme-palette-icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M12 21a9 9 0 1 1 9-9c0 2.5-1.5 3.5-3.2 3.5h-1.6a1.7 1.7 0 0 0-1.7 1.7c0 .5.2.9.5 1.3.4.5.5 1.1.2 1.7-.4.5-1.3.8-3.2.8Z" />
            <circle cx="7.5" cy="10.5" r="1" fill="currentColor" stroke="none" />
            <circle cx="12" cy="7.5" r="1" fill="currentColor" stroke="none" />
            <circle cx="16.5" cy="10.5" r="1" fill="currentColor" stroke="none" />
            <circle cx="8.5" cy="15" r="1" fill="currentColor" stroke="none" />
          </svg>
          <span
            class="theme-trigger-dot"
            :style="{ background: currentTheme.swatch }"
            aria-hidden="true"
          ></span>
        </span>
      </NButton>
    </template>

    <div class="theme-menu" role="menu" aria-label="选择界面主题">
      <div class="theme-menu-head">界面外观</div>
      <button
        v-for="preset in THEME_PRESETS"
        :key="preset.id"
        type="button"
        role="menuitemradio"
        class="theme-option"
        :aria-checked="currentThemeId === preset.id"
        @click="pick(preset.id)"
      >
        <span class="theme-dual-swatch" aria-hidden="true">
          <span :style="{ background: preset.swatchSecondary }"></span>
          <span :style="{ background: preset.swatch }"></span>
        </span>
        <span class="theme-option-text">
          <strong>{{ preset.name }}</strong>
          <small>{{ preset.tagline }}</small>
        </span>
        <span v-if="currentThemeId === preset.id" class="theme-check" aria-hidden="true">✓</span>
      </button>
    </div>
  </NPopover>
</template>

<style scoped>
.theme-trigger {
  padding: 0 9px;
  border-radius: 999px;
}

.theme-trigger-inner {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.theme-palette-icon {
  width: 16px;
  height: 16px;
  display: block;
}

.theme-trigger-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.22);
}

.theme-menu {
  display: grid;
  gap: 3px;
}

.theme-menu-head {
  padding: 4px 8px 6px;
  font-size: 11px;
  font-weight: 600;
  color: var(--muted);
  letter-spacing: 0.4px;
}

.theme-option {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  text-align: left;
  transition: background-color 0.12s ease, border-color 0.12s ease;
}

.theme-option:hover {
  background: var(--surface-muted);
}

.theme-option[aria-checked='true'] {
  background: var(--accent-soft);
  border-color: var(--accent-border);
}

.theme-dual-swatch {
  width: 22px;
  height: 22px;
  border-radius: 6px;
  overflow: hidden;
  display: grid;
  grid-template-columns: 1fr 1fr;
  flex-shrink: 0;
  border: 1px solid var(--border-strong);
}

.theme-option-text {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 1px;
}

.theme-option-text strong {
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.3;
}

.theme-option-text small {
  font-size: 11px;
  color: var(--muted);
  line-height: 1.35;
}

.theme-check {
  color: var(--accent);
  font-size: 13px;
  font-weight: 700;
}
</style>
