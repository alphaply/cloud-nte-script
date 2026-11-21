<script setup lang="ts">
import { NConfigProvider, NMessageProvider, NDialogProvider, zhCN, dateZhCN, type GlobalThemeOverrides } from 'naive-ui'
import Dashboard from './Dashboard.vue'

const theme: GlobalThemeOverrides = {
  common: {
    primaryColor: '#2563eb',
    primaryColorHover: '#1d4ed8',
    primaryColorPressed: '#1e40af',
    primaryColorSuppl: '#3b82f6',
    infoColor: '#0284c7',
    successColor: '#059669',
    warningColor: '#d97706',
    errorColor: '#dc2626',
    textColorBase: '#0f172a',
    textColor1: '#0f172a',
    textColor2: '#334155',
    textColor3: '#64748b',
    borderColor: '#cbd5e1',
    dividerColor: '#e2e8f0',
    cardColor: '#ffffff',
    modalColor: '#ffffff',
    bodyColor: '#f1f5f9',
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
    border: '1px solid #cbd5e1',
    borderHover: '1px solid #94a3b8',
    colorSecondary: '#f1f5f9',
    colorSecondaryHover: '#e2e8f0',
  },
  Input: {
    borderRadius: '8px',
    border: '1px solid #cbd5e1',
    borderHover: '1px solid #94a3b8',
    borderFocus: '1px solid #2563eb',
    boxShadowFocus: '0 0 0 2px rgba(37, 99, 235, 0.14)',
  },
  Select: {
    peers: {
      InternalSelection: {
        borderRadius: '8px',
        border: '1px solid #cbd5e1',
        borderHover: '1px solid #94a3b8',
        borderActive: '1px solid #2563eb',
        borderFocus: '1px solid #2563eb',
        boxShadowActive: '0 0 0 2px rgba(37, 99, 235, 0.14)',
        boxShadowFocus: '0 0 0 2px rgba(37, 99, 235, 0.14)',
      },
    },
  },
  Card: {
    borderRadius: '12px',
    borderColor: '#e2e8f0',
    titleFontWeight: '600',
    titleTextColor: '#0f172a',
  },
  Modal: {
    borderRadius: '12px',
  },
  Tag: {
    borderRadius: '6px',
  },
  Switch: {
    railColorActive: '#2563eb',
  },
  Alert: {
    borderRadius: '8px',
  },
}
</script>
<template>
  <NConfigProvider :locale="zhCN" :date-locale="dateZhCN" :theme-overrides="theme">
    <NMessageProvider>
      <NDialogProvider>
        <Dashboard />
      </NDialogProvider>
    </NMessageProvider>
  </NConfigProvider>
</template>
