<script setup lang="ts">
import { NConfigProvider, NMessageProvider, NDialogProvider, zhCN, dateZhCN } from 'naive-ui'
import Dashboard from './Dashboard.vue'
import { naiveBaseTheme, naiveThemeOverrides } from './theme'
</script>
<template>
  <NConfigProvider :locale="zhCN" :date-locale="dateZhCN" :theme="naiveBaseTheme" :theme-overrides="naiveThemeOverrides">
    <NMessageProvider>
      <NDialogProvider>
        <Dashboard />
      </NDialogProvider>
    </NMessageProvider>
  </NConfigProvider>
</template>
