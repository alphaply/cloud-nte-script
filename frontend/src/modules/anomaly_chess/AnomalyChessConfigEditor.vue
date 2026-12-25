<script setup lang="ts">
import { computed } from 'vue'
import { NCheckbox, NInputNumber, NSelect } from 'naive-ui'
import { fixedRuns } from './settings'

const config = defineModel<Record<string, any>>({ required: true })
const fixed = computed(() => fixedRuns(config.value))
function selectMode(value: string) {
  config.value = { ...config.value, run_mode: value, claim_rewards: value === 'clear_shop' }
}
</script>

<template>
  <div class="field-grid">
    <label>运行模式
      <NSelect :value="fixed ? 'fixed_runs' : 'clear_shop'" :options="[
        {label:'拿满奖励并自动搬空商店（默认）',value:'clear_shop'},
        {label:'固定刷指定局数',value:'fixed_runs'},
      ]" @update:value="selectMode"/>
    </label>
    <label v-if="fixed">对局数（1–20 局）
      <NInputNumber v-model:value="config.max_matches" :min="1" :max="20" :precision="0" :clearable="false"/>
    </label>
    <label>常规赛单局八胜后
      <NSelect v-model:value="config.mode" :options="[
        {label:'结算离开',value:'regular'},
        {label:'进入挑战赛',value:'challenge'},
        {label:'有挑战赛时自动进入',value:'auto'},
      ]"/>
    </label>
    <label>构筑流派<NSelect v-model:value="config.archetype" :options="[{label:'分解者 · 最强之盾（默认）',value:'decomposer'},{label:'棉绒绒 · 最强之矛',value:'cotton_fluff'}]"/></label>
    <label>选择角色<NSelect v-model:value="config.character" :options="[{label:'按流派自动选择',value:'auto'},{label:'分解者',value:'分解者'},{label:'棉绒绒',value:'棉绒绒'}]"/></label>
  </div>
  <p class="helper">
    {{ fixed ? '即使卡牌已满也会完成指定局数，不兑换任何商品。' : '累计获得 4,200 张炫光卡牌后停止对局，只用活动卡牌兑换竞逐商店剩余商品。' }}
    挑战赛首胜解锁「头号猎人」称号，继续取胜可增加称号计数。
  </p>
  <details class="secondary-options">
    <summary>高级控制与经济参数</summary>
    <div class="field-grid">
      <label>道具旋转方式<NSelect v-model:value="config.rotate_mode" :options="[{label:'拖拽中右键旋转（默认）',value:'right_click_mid_drag'},{label:'识别旋转按钮后点击',value:'click_rotate_button'}]"/></label>
      <label>活动入口方式<NSelect v-model:value="config.entry_hotkey" :options="[{label:'F4 快捷键（失败回退手机）',value:'F4'},{label:'F3 快捷键（失败回退手机）',value:'F3'},{label:'手机菜单打开',value:'phone'}]"/></label>
      <label>刷新保留金币<NInputNumber v-model:value="config.refresh_reserve_gold" :min="0" :max="50" :precision="0"/></label>
      <label>单场战斗等待上限（秒）<NInputNumber v-model:value="config.battle_timeout_seconds" :min="30" :max="600" :precision="0"/></label>
    </div>
    <NCheckbox v-model:checked="config.allow_paid_refresh">允许使用局内金币刷新备战商店</NCheckbox>
  </details>
</template>
