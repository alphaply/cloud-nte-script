<script setup lang="ts">
import { NConfigProvider, NMessageProvider, NDialogProvider, zhCN, dateZhCN } from 'naive-ui'
import Dashboard from './Dashboard.vue'
const theme = { common: { primaryColor: '#2563eb', primaryColorHover: '#3b82f6', primaryColorPressed: '#1d4ed8', borderRadius: '8px', fontFamily: 'Inter, "Segoe UI", "Microsoft YaHei", sans-serif' } }
</script>
<template><NConfigProvider :locale="zhCN" :date-locale="dateZhCN" :theme-overrides="theme"><NMessageProvider><NDialogProvider><Dashboard /></NDialogProvider></NMessageProvider></NConfigProvider></template>
