<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NAlert, NButton, NCheckbox, NInputNumber, NSelect } from 'naive-ui'
import { ShieldCheck, TrainFront } from 'lucide-vue-next'
import { api } from '../../api'
import RealmLaneEditor from './RealmLaneEditor.vue'
import { changeRoute, laneNames, lanes, namesAsOptions, newRealmSettings, openLanes, realmIssues, roles,
  updateRoster, type RealmPreview, type RealmSettings, type Supply } from './settings'

const config = defineModel<RealmSettings>({required:true})
const props = defineProps<{accountId?:string}>()
const count = ref<number>(0)
const preview = ref<RealmPreview>()
// Keep only the observation while editing. A pending request must not expose a stale assignment.
const observation = ref<Pick<RealmPreview,'source'|'snapshot'|'observed_at'>>()
const supplies = ref<Supply[]>([])
const characters = ref<string[]>([])
const error = ref('')
const pending = ref(false)
const limit = computed(() => config.value.route==='limited'?12:10)
const issues = computed(() => realmIssues(config.value))
const visible = computed(() => observation.value?.snapshot.lanes ?? openLanes(count.value || 2))
const names = computed(() => [...new Set([...characters.value,...config.value.team_pool.roster.map(m=>m.name)])])
const presets = computed(() => Array.from({length:6},(_,index)=>{
  const slot = index+1
  const members = observation.value?.snapshot.presets?.find(p => p.slot===slot)?.members
  return {value:slot, label:'第 '+slot+' 队'+(members?' · '+members.join(' / '):'')}
}))
const safety = computed(() => Object.values(config.value.policy).some(Boolean) || lanes.some(lane=>config.value.lanes[lane].buff.activate))
const previewChoices = [
  { label:'按上次读取（无记录时模拟两队）',value:0 },
  { label:'模拟单队',value:1 }, { label:'模拟上下两队',value:2 }, { label:'模拟上中下三队',value:3 },
]

const scope = computed(() => JSON.stringify([props.accountId, config.value.route, config.value.season, config.value.start, count.value]))
watch([config,scope,()=>props.accountId], (_, previous, onCleanup) => {
  if (typeof window === 'undefined') return
  let current = true
  if (previous[1] !== scope.value) observation.value = undefined
  if (previous[2] !== props.accountId) characters.value = []
  preview.value = undefined
  error.value = ''
  pending.value = !issues.value.length
  if (!pending.value && supplies.value.length) return
  const timer = setTimeout(async()=>{
    try {
      const result = await api<RealmPreview>('/routine/trackless-realm/preview','POST',{
        account_id: props.accountId, config: issues.value.length ? newRealmSettings() : config.value,
        lane_count:count.value || null,
      })
      if (!current) return
      characters.value = result.characters
      supplies.value = result.supply_ids
      if (!issues.value.length) {
        preview.value = result
        observation.value = {source:result.source, snapshot:result.snapshot, observed_at:result.observed_at}
      }
    } catch (problem) {
      if (current) error.value = (problem as Error).message
    } finally {
      if (current) pending.value = false
    }
  },280)
  onCleanup(()=>{ current=false; clearTimeout(timer) })
},{deep:true, immediate:true})

function changeStart(mode: 'station'|'first_incomplete') {
  config.value.start = { mode, station:mode==='station' ? config.value.start.station ?? 1 : null }
}
function clearPolicy() {
  config.value.policy = newRealmSettings().policy
  for (const lane of lanes) config.value.lanes[lane].buff.activate = false
}
</script>

<template>
  <div class="realm">
    <section class="controls">
      <div class="fields">
        <label>路线
          <NSelect :value="config.route" aria-label="路线" :options="[
            {label:'常驻路线',value:'permanent'}, {label:'限时路线',value:'limited'}]"
                   @update:value="route=>changeRoute(config,route)"/>
        </label>
        <label>起点
          <NSelect :value="config.start.mode" aria-label="起点" :options="[
            {label:'最低未满星',value:'first_incomplete'}, {label:'指定站',value:'station'}]"
                   @update:value="changeStart"/>
        </label>
        <label v-if="config.start.mode==='station'">站号
          <NInputNumber v-model:value="config.start.station" :min="1" :max="limit" :precision="0" aria-label="起始站号"/>
        </label>
      </div>
      <div class="fields">
        <label>停止点
          <NSelect v-model:value="config.stop_after" aria-label="停止点" :options="[
            {label:'仅预演核对',value:'preview'}, {label:'打完一站安全停',value:'station'}, {label:'路线结束或达上限',value:'route'}]"/>
        </label>
        <label>连打上限（站）
          <NInputNumber v-model:value="config.max_stations" :disabled="config.stop_after!=='route'"
                        :min="1" :max="limit" :precision="0" aria-label="连打上限"/>
        </label>
        <label>时长上限（分钟）
          <NInputNumber v-model:value="config.max_minutes" :min="1" :max="240" :precision="0" aria-label="时长上限"/>
        </label>
      </div>
      <p class="safety-note" v-if="config.stop_after==='preview'">
        <ShieldCheck :size="17" aria-hidden="true"/>预演在改动前停止。请单独运行，后续模块也会暂停。
      </p>
      <NAlert v-else type="warning" :show-icon="false">将套用已核对的满员预设并开战。当前仅执行无旧成绩的普通站，终点会暂停核对。</NAlert>
    </section>

    <details class="pool">
      <summary>候选预设与账号角色池 · {{ config.team_pool.presets.length }} 队 / {{ config.team_pool.roster.length }} 人</summary>
      <div class="fields">
        <label>允许自动选用的预设
          <NSelect v-model:value="config.team_pool.presets" multiple :options="presets" :max-tag-count="2" aria-label="候选预设"/>
        </label>
        <label>全局排除
          <NSelect v-model:value="config.team_pool.exclude" multiple tag filterable :options="namesAsOptions(names)" placeholder="可搜索或输入角色名"/>
        </label>
      </div>
      <p>名单留空时只用实测队员。可手动输入已拥有的角色名，最多 40 人，补充练度和定位。出招档案只提供建议。</p>
      <NSelect :value="config.team_pool.roster.map(m=>m.name)" multiple filterable tag :max-tag-count="5"
               :options="namesAsOptions(names)" aria-label="账号角色池" placeholder="添加已拥有的角色"
               @update:value="values=>updateRoster(config,values)"/>
      <div v-for="member in config.team_pool.roster" :key="member.name" class="roster">
        <span>{{ member.name }}</span>
        <NInputNumber v-model:value="member.level" clearable :min="1" :max="100" :precision="0" placeholder="等级"
                     :aria-label="member.name+'等级'"/>
        <NSelect v-model:value="member.element" clearable :options="namesAsOptions([... '光灵咒暗魂相'])"
                 :aria-label="member.name+'属性'" placeholder="属性"/>
        <NSelect v-model:value="member.role" clearable :options="roles" :aria-label="member.name+'定位'" placeholder="定位"/>
        <NCheckbox v-model:checked="member.available">可出战</NCheckbox>
      </div>
    </details>

    <div class="lane-heading">
      <h3><TrainFront :size="17" aria-hidden="true"/>分路配置</h3>
      <NSelect v-model:value="count" aria-label="预览行数" :options="previewChoices"/>
    </div>
    <p>实际开放行以准备页为准。自动配队可锁定任意槽位，空槽由系统补齐。路线自带的异境共鸣只读。</p>
    <p v-if="observation?.source==='observed'" class="station">
      {{ observation.snapshot.season }} · 第 {{ observation.snapshot.station }} 站 · {{ observation.snapshot.stars }}/3 印鉴
      <span v-if="observation.observed_at"> · 读取于 {{ new Date(observation.observed_at*1000).toLocaleString('zh-CN') }}</span>
      <span v-if="observation.snapshot.expires_at"> · 最早于 {{ new Date(observation.snapshot.expires_at*1000).toLocaleString('zh-CN') }} 结束</span>
      <span v-if="observation.snapshot.feathers!=null"> · 幽翎羽 {{ observation.snapshot.feathers }}</span>
    </p>
    <RealmLaneEditor v-for="lane in lanes" :key="lane" v-model="config.lanes[lane]"
                     :lane="lane" :active="visible.includes(lane)" :snapshot="observation?.snapshot" :supplies="supplies"
                     :characters="names" :preset-options="presets"/>

    <section class="plan" aria-live="polite" :aria-busy="pending">
      <h3>跨路预览 <span>{{ pending ? '正在核对…' : preview?.source==='observed'?'上次实测':'模拟试排' }}</span></h3>
      <NAlert v-if="error" type="error" :show-icon="false">预览未完成，{{ error }}</NAlert>
      <NAlert v-if="issues.length || preview?.conflicts.length" type="warning" :show-icon="false">
        <div v-for="message in [...issues,...(preview?.conflicts??[])]" :key="message">{{ message }}</div>
      </NAlert>
      <template v-if="preview">
        <p v-for="message in preview.warnings" :key="message">{{ message }}</p>
        <p v-if="preview.snapshot.supply_station">本次试排合计预留 {{ preview.supplies.reserved_feathers }} / {{ config.policy.feather_budget }} 幽翎羽，未实际兑换。</p>
        <div v-for="lane in visible" :key="lane" class="choice">
          <b>{{ laneNames[lane] }}</b>
          <div>
            <template v-if="preview.parties.teams?.[lane]">
              <strong>{{ preview.parties.teams[lane].members.join(' · ') }}</strong>
              <p>{{ preview.parties.teams[lane].unchanged ? '保留原队' : preview.parties.teams[lane].preset ?
                '第 '+preview.parties.teams[lane].preset+' 队' : '需先手动编队' }} · 适配分 {{ preview.parties.teams[lane].score }}</p>
              <p v-if="preview.source==='observed' && !preview.parties.teams[lane].unchanged && preview.parties.teams[lane].preset">
                {{ preview.snapshot.confirmed_presets?.includes(preview.parties.teams[lane].preset) ?
                  '已核对四槽头像，运行时将复核。' : '四槽头像尚未核对，实战前会暂停确认。' }}
              </p>
              <details>
                <summary>出招轴与评分依据</summary>
                <p v-for="line in preview.parties.teams[lane].rotation.summary_lines" :key="line">{{ line }}</p>
                <p>{{ Object.entries(preview.parties.teams[lane].breakdown).map(([k,v])=>k+' '+v).join(' · ') }}</p>
              </details>
            </template>
            <template v-if="preview.supplies.picks?.[lane]">
              <p>补给 · {{ preview.supplies.picks[lane].selected ?? '保留现状' }}</p>
              <p v-if="preview.source==='observed'">{{ preview.supplies.picks[lane].reasons?.join('。') }}</p>
              <p v-else>库存待游戏内核对</p>
            </template>
          </div>
        </div>
      </template>
    </section>

    <details class="danger">
      <summary>消费与成绩授权 · {{ safety ? '存在已开启的授权' : '全部关闭' }}</summary>
      <p>各项独立保存。当前版本只预览补给和预算，不执行兑换、换装、覆盖或领奖。</p>
      <label>幽翎羽总预算（0–600）
        <NInputNumber v-model:value="config.policy.feather_budget" :min="0" :max="600" :precision="0" aria-label="幽翎羽预算"/>
      </label>
      <div class="switches">
        <NCheckbox v-model:checked="config.policy.exchange">允许消耗幽翎羽兑换</NCheckbox>
        <NCheckbox v-model:checked="config.policy.allow_replace">允许更换现有补给</NCheckbox>
        <NCheckbox v-model:checked="config.policy.allow_record_overwrite">允许覆盖旧成绩</NCheckbox>
        <NCheckbox v-model:checked="config.policy.claim">满星后允许领奖</NCheckbox>
      </div>
      <NButton v-if="safety" size="small" @click="clearPolicy">清零预算并关闭授权</NButton>
    </details>
  </div>
</template>

<style scoped>
.realm{display:grid;gap:12px;container:realm / inline-size;color:var(--text-secondary);font-size:13px;min-width:0}
.realm :deep(label:not(.n-checkbox)){display:grid;min-width:0;gap:5px;color:var(--text-secondary);font-size:12px}
.realm :deep(.n-select),.realm :deep(.n-input-number){min-width:0;width:100%}
.realm p{font-size:12px;line-height:1.65;color:var(--muted);margin:0;overflow-wrap:anywhere}
.realm h3{font-size:14px;display:flex;align-items:center;gap:7px;margin:0;color:var(--text)}
.fields,.switches{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(150px,100%),1fr));gap:12px}
.controls,.plan,.choice>div{display:grid;gap:10px;min-width:0}
.realm .safety-note{display:flex;gap:6px;align-items:center;color:var(--accent)}
.safety-note svg{flex:none}
.realm summary{cursor:pointer;font-weight:500}
.realm details[open]>summary{margin-bottom:10px}
.pool,.danger{border:1px solid var(--border);border-radius:10px;padding:12px 14px}
.pool p,.danger p{margin:10px 0}
.roster{display:grid;grid-template-columns:1fr 1.3fr 1fr 1.2fr auto;align-items:center;gap:8px;margin-top:8px}
.roster span{overflow-wrap:anywhere}
.lane-heading{display:flex;align-items:center;gap:10px;justify-content:space-between;flex-wrap:wrap;margin-top:6px}
.realm .lane-heading .n-select{width:min(100%,285px)}
.realm .station{color:var(--accent)}
.plan{padding:14px;background:var(--accent-soft);border-radius:10px;border:1px solid var(--accent-border)}
.plan h3 span{margin-left:auto;font-size:12px;font-weight:400;color:var(--accent)}
.choice{border-top:1px solid var(--accent-border);display:grid;grid-template-columns:36px minmax(0,1fr);gap:10px;padding-top:10px}
.choice>div{gap:4px;overflow-wrap:anywhere}
.choice b{color:var(--accent)}
.choice summary{font-size:12px;color:var(--accent)}
.switches{margin:12px 0 0;grid-template-columns:repeat(auto-fit,minmax(min(205px,100%),1fr))}
.danger .n-button{margin-top:12px}
@container realm (max-width:540px){.roster{grid-template-columns:repeat(2,minmax(0,1fr))}.roster span{grid-column:1 / -1}.fields{grid-template-columns:1fr 1fr}}
@container realm (max-width:370px){.fields{grid-template-columns:1fr}}
</style>
