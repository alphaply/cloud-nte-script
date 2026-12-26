<script setup lang="ts">
import { computed } from 'vue'
import { NTag } from 'naive-ui'
import { apiPath, statusLabels, timeLabel, type RunEvent } from './api'
import { collectCombatReports, durationLabel, giftReceipts } from './runPresentation'
import ReportDetails from './ReportDetails.vue'
import RealmRunReceipt from './modules/trackless_realm/RealmRunReceipt.vue'
const props=withDefaults(defineProps<{runId:string;result:Record<string,any>;events?:RunEvent[]}>(),{events:()=>[]})
const stamina=computed(()=>props.result.steps?.find((item:any)=>item.step==='stamina')?.details||(props.result.details?.plan?props.result.details:props.result))
const claimReports=computed(()=>{
  const reports=(props.result.steps||[]).filter((step:any)=>step.details?.claims?.length).map((step:any)=>({name:step.name,...step.details}))
  const partial=props.result.details?.claims?.length?props.result.details:props.result.claims?.length?props.result:null
  if(partial)reports.push({name:'本次执行已确认的领奖',...partial})
  return reports
})
const cityReport=computed(()=>props.result.details?.city_rounds?props.result.details:props.result.steps?.find((item:any)=>item.details?.city_rounds)?.details)
// Saved reports can predate the wanted-banner filter in the pickup reader.
function unreadMaterials(names: string[] = []) {
  return [...new Set(names.filter(name => !/通缉教学|查看通|按下查看|通缉状态|部分行为被限制/.test(name.replace(/\s/g, ''))))]
}
const patrolReports=computed(()=>{
  const steps=(props.result.steps || []).filter((step:any)=>['overworld','overworld_v2'].includes(step.step) && step.details?.route)
  const reports = steps.length ? steps : ['废弃演训场','废弃演训场（警车版 v2）'].includes(props.result.details?.route)
    ? [{details:props.result.details,message:props.result.message,elapsed_seconds:props.result.details.elapsed_seconds}] : []
  return reports.map((step:any) => {
    const d=step.details
    const selected = [...new Set<string>([...(d.material_filter || []), ...Object.keys(d.material_targets || {})])]
    const names = selected.length ? selected : Object.keys({...d.materials, ...d.run_materials})
    const police = step.step==='overworld_v2' || d.total_legs!=null
    const rounds = (d.rounds || []).map((round:any, index:number) => {
      const visited = round.visited || round.visited_legs || []
      const total = round.total_points ?? round.total_legs ?? d.total_points ?? d.total_legs
      return {...round, visited, number:index+1, unread:unreadMaterials(round.unread),
        title:`第 ${index+1} 圈 · 已巡 ${visited.length} / ${total} ${police?'段':'点'}`}
    }).reverse()
    const latest = d.stop_reason==='already_done' ? null : rounds[0]
    const received = Object.entries(d.run_materials || {}).map(([name,count])=>`${name} × ${count}`)
    const pending = latest?.unread || []
    const completed = rounds.filter((round:any)=>round.finished).length
    return {...step, police, latest,
      dayLabel:police ? `游戏日记录 · 已完成 ${completed} 圈` : undefined,
      roundGroups:police ? [rounds] : [rounds.slice(0,1), rounds.slice(1)].filter(group=>group.length),
      received:received.length>3 ? `${received.length} 种材料` : received.join('、'),
      pending:pending.length>3 ? `${pending.length} 种` : pending.join('、'),
      displayMaterials:names.map(name=>({name, quantity:d.materials?.[name] ?? 0}))}
  })
})
const patrolReasons:Record<string,string>={route:'巡完全部点位',targets:'达到本轮材料目标',time_limit:'达到时限',already_done:'本游戏日已完成',phone_locked:'电话亭未激活',bike_missing:'第一格缺少可用摩托车'}
function encounterCount(round:any, point:string, count:number) {
  const pending = (round.unconfirmed_encounters || []).some((item:any)=>item.point===point) || round.pending_encounter?.point===point
  return count ? count+' 场'+(pending?'，另有待核对遭遇':'') : pending?'遭遇待核对':'本次未遇敌'
}
const availabilityReports=computed(()=>{
  const reports=(props.result.steps||[]).filter((step:any)=>step.details?.unavailable_targets?.length||step.details?.fallbacks?.length).map((step:any)=>({name:step.name,...step.details}))
  const hasPlanChange=(value:any)=>value?.unavailable_targets?.length||value?.fallbacks?.length
  const partial=hasPlanChange(props.result.details)?props.result.details:hasPlanChange(props.result)?props.result:null
  if(partial)reports.push({name:'本次目标处理',...partial})
  return reports
})
const planLabels:Record<string,string>={cultivation:'游戏内培养计划',cultivation_console:'培养推荐空幕',weekday:'星期安排',default:'默认副本',weekly:'日常周本优先'}
const combatReports=computed(()=>collectCombatReports(props.result,props.events))
const categories:Record<string,string>={character_exp:'角色经验',arc_exp:'弧盘经验',coins:'甲硬币',ability:'异能升级材料',arc:'弧盘突破材料',console:'空幕',weekly:'异象巡礼',hunter:'异象追猎'}
const evidenceGroups=computed(()=>{
  const shown=new Set((props.result.steps || []).flatMap((step:any)=>
    (step.details?.reward_trace || []).map((shot:any)=>shot.file)))
  const general:Record<string,string> = {}
  const police:Record<string,string> = {}
  for (const [stage,file] of Object.entries({...props.result.input_evidence,...props.result.evidence} as Record<string,string>)) {
    if (shown.has(file)) continue
    const group = /^(police_|overworld_v2_|camp_circuit_blocked_)/.test(stage) ? police : general
    group[stage] = file
  }
  return [general,police].filter(files=>Object.keys(files).length).map(files=>({
    files, label:files===police ? `警车现场截图（${Object.keys(files).length} 张）` : undefined,
  }))
})
const stages:Record<string,string>={before:'输入前',menu:'菜单展开',restored:'菜单收起',moved:'移动后',camera:'视角输入后',coffee_report:'收菜结果',mail_reward:'邮件奖励',activity_rewards:'活跃度奖励',battle_pass_tasks:'环期任务',battle_pass_free:'免费环期奖励',weekly_allowance:'本周领奖次数',cultivation_plan:'培养计划',game_task_failed:'停止时的游戏画面',last_game_frame:'停止时的最后画面',furniture_empty:'家具领取次数',furniture_reward:'家具奖励',
  police_parking:'取车地点',police_one_star:'触发通缉',police_lock:'锁定警车',police_boarded:'进入驾驶位',police_moving:'起步',
  police_doorstep:'演训场门口',police_doorstep_map:'门口定位',police_patrol_end:'中央停车位',police_patrol_end_map:'终点定位',
  police_final_hold:'终点停留',police_zero_star:'消星返回',police_drive_failure:'驾驶中断',police_failure:'失败现场',
  mammon_record:'玛门本期夺金记录',mammon_payment:'玛门方斯奖励',mammon_spawn:'贪世宝库入口',
  mammon_arena:'玛门战斗',mammon_cleared:'玛门挑战结果',gifts_result:'赠礼剩余次数',gift_rare_prompt:'稀有礼物确认框'}
const stepNames:Record<string,string>={mail:'邮件',coffee:'咖啡与收菜',furniture:'家具收益',courier:'物流派遣',pearls:'珍珠贝',auction:'即刻落槌竞价',fountain:'许愿池',gifts:'好感赠礼',activity_rewards:'活跃度奖励',bagel:'呗果日常',stamina:'清体力',weekly:'异象巡礼',witch:'魔女之家',heist:'粉爪大劫案',overworld:'废弃演训场',overworld_v2:'锄大地 v2（警车版）',city_vitality:'店长特供',trackless_realm:'轨外之境'}
function evidenceLabel(stage:string|number){
  const key=String(stage)
  if(stages[key])return stages[key]
  if(key.startsWith('camp_circuit_blocked_'))return key.endsWith('_map') ? '受阻停车地图' : '受阻现场'
  if(key.startsWith('police_')){
    const phase = key.replace(/_\d{10,}/, '')
    return stages[phase] || (phase.startsWith('police_drive_row_') ? '驾驶提示' : '巡场画面')
  }
  if(key.startsWith('domain_reward_'))return '副本领奖 '+key.slice(14)
  if(key.startsWith('weekly_reward_'))return '周本领奖 '+key.slice(14)
  const recoveryMatch=key.match(/^([a-z0-9_]+)_recovery_failed(?:_(\d+))?$/)
  if(recoveryMatch)return `${stepNames[recoveryMatch[1]!]||recoveryMatch[1]} 恢复主界面失败${recoveryMatch[2]?' #'+recoveryMatch[2]:''}`
  const failMatch=key.match(/^([a-z0-9_]+)_failed(?:_(\d+))?$/)
  if(failMatch)return `${stepNames[failMatch[1]!]||failMatch[1]} 失败现场${failMatch[2]?' #'+failMatch[2]:''}`
  return key
}
function artifact(file:string, runId=props.runId){return apiPath(`/runs/${encodeURIComponent(runId)}/artifact?name=${encodeURIComponent(file)}`)}
function outcomeMessage(step:any) {
  const d=step.details
  if(step.step!=='overworld_v2' || !d?.route || !d.run_visited_legs) return step.message
  const progress=`已巡 ${d.run_visited_legs.length}/${d.total_legs}，`
  return step.message?.startsWith(progress) ? step.message.slice(progress.length) : step.message
}
const rewardStages: Record<string,string> = {start:'开始寻找', search:'转镜寻找', target:'发现目标', before_f:'交互前', after_f:'按 F 后', adjusted:'微调后', last:'失败现场'}
</script>
<template>
  <section v-if="result.stamina_summary" class="settlement">
    <div>消耗体力<b>{{result.stamina_summary.spent ?? '未确认'}}</b></div>
    <div>结算余额<b>{{result.stamina_summary.value!=null ? result.stamina_summary.value+' / '+result.stamina_summary.capacity : '待读取'}}</b></div>
    <div>预计回满时间<b>{{result.stamina_summary.full_at ? (result.stamina_summary.recovery_seconds ? new Date(result.stamina_summary.full_at).toLocaleString() : '已回满') : '待读取'}}</b></div>
  </section>
  <section v-if="result.steps?.length" class="step-report">
    <h3>各项执行结果</h3>
    <div v-for="step in result.steps" :key="step.module_id||step.step" class="step-outcome">
      <div><b>{{step.name}}</b><NTag size="small" :type="step.status==='failed'?'error':step.status==='partial'?'warning':step.verified?'success':'default'">{{statusLabels[step.status]||step.status}}</NTag></div>
      <p>{{outcomeMessage(step)}}</p>
      <RealmRunReceipt v-if="step.step==='trackless_realm' && step.details" :details="step.details"/>
      <ul v-if="step.details?.gifts_sent?.length" class="gift-receipts" aria-label="已确认赠礼">
        <li v-for="gift in giftReceipts(step.details.gifts_sent)" :key="gift.character">
          {{gift.character}} · {{gift.count}} 份
        </li>
      </ul>
      <small class="step-meta">
        <span v-if="step.finished_at">结束于 {{timeLabel(step.finished_at)}}</span>
        <span v-if="step.elapsed_seconds!=null">用时 {{durationLabel(step.elapsed_seconds)}}</span>
        <span v-if="step.details?.reward_verified && !step.verified">奖励已确认，收尾未完成</span>
        <span v-else-if="step.verified">{{step.status==='skipped'?'已核对跳过条件':'已核对游戏状态'}}</span>
        <span v-else-if="step.status==='partial'">部分结果未核实</span>
        <span v-if="step.code">{{step.code}}</span>
      </small>
      <details v-if="step.details?.reward_trace?.length"><summary>查看领奖失败过程（{{step.details.reward_trace.length}} 张）</summary>
        <div class="evidence-grid"><a v-for="shot in step.details.reward_trace" :key="shot.file" :href="artifact(shot.file)" target="_blank" rel="noopener">
          <span>{{ rewardStages[shot.phase] ?? shot.phase }}</span><img :src="artifact(shot.file)" loading="lazy" alt="领奖过程画面"/>
        </a></div>
      </details>
      <div v-if="step.details?.screenshot || step.details?.recovery_screenshot" class="step-shot-links">
        <template v-if="step.details?.screenshot">
          <a :href="artifact(step.details.screenshot)" target="_blank" rel="noopener">查看报错截图</a>
          <a :href="artifact(step.details.screenshot)" :download="step.details.screenshot">下载截图</a>
        </template>
        <template v-if="step.details?.recovery_screenshot">
          <a :href="artifact(step.details.recovery_screenshot)" target="_blank" rel="noopener">查看恢复失败截图</a>
          <a :href="artifact(step.details.recovery_screenshot)" :download="step.details.recovery_screenshot">下载恢复截图</a>
        </template>
      </div>
      <div v-else-if="step.step==='overworld_v2' && step.details?.map_evidence" class="step-shot-links">
        <a v-if="step.details.evidence" :href="artifact(step.details.evidence)" target="_blank" rel="noopener">查看受阻现场</a>
        <a :href="artifact(step.details.map_evidence)" target="_blank" rel="noopener">查看停车地图</a>
      </div>
    </div>
  </section>
  <p v-else-if="result.status==='failed' && result.message">{{ result.message }}</p>
  <section v-for="(step,index) in patrolReports" :key="runId+'-patrol-'+index" class="plan-report">
    <template v-if="step.police">
      <template v-if="!step.step">
        <h3>{{step.details.route}} · {{step.details.game_day}}</h3>
        <p v-if="result.status!=='failed'">{{step.message || patrolReasons[step.details.stop_reason]}}</p>
        <small v-if="step.elapsed_seconds!=null">用时 {{durationLabel(step.elapsed_seconds)}}</small>
      </template>
      <div v-if="step.details.stop_reason!=='already_done'" class="patrol-summary">
        <b v-if="step.latest">警车巡场 · 第 {{step.latest.number}} 圈</b>
        <span v-if="step.details.run_visited_legs">本次已巡 {{step.details.run_visited_legs.length}} / {{step.details.total_legs}} 段</span>
        <span v-else-if="step.latest">已巡 {{step.latest.visited.length}} / {{step.details.total_legs}} 段</span>
        <span v-if="step.received">本次实收 {{step.received}}</span>
        <span v-else-if="step.details.run_materials">无新增拾取记录</span>
        <span v-if="step.pending">本圈数量待核对 {{step.pending}}</span>
      </div>
      <ReportDetails v-if="step.details.run_visited_legs?.length || step.details.party_selection" label="本次巡场详情" class="patrol-rounds">
        <p v-if="step.details.party_selection">
          第 {{step.details.party_selection.team_slot}} 队 · 操控 {{step.details.party_selection.slot}} 号{{step.details.party_selection.name}}
          <template v-if="step.details.party_selection.canhong_slot !== step.details.party_selection.slot">
            · {{step.details.party_selection.canhong_slot ? '残虹在 '+step.details.party_selection.canhong_slot+' 号位' : step.details.party_selection.roster_complete ? '队内无残虹' : '未读到残虹'}}
          </template>
          · {{step.details.party_selection.stealth ? '隐身取车' : '直接取车'}}
        </p>
        <ol v-if="step.details.run_visited_legs?.length" class="patrol-route">
          <li v-for="(leg,i) in step.details.run_visited_legs" :key="i">{{leg.replace('->',' → ')}}</li>
        </ol>
      </ReportDetails>
    </template>
    <template v-else>
      <h3>{{step.details.route}} · {{step.details.game_day}}</h3>
      <p>{{patrolReasons[step.details.stop_reason] || step.message}} · 本次确认 {{step.details.run_battles ?? step.details.battles}} 场战斗<span v-if="step.elapsed_seconds != null"> · 本次用时 {{durationLabel(step.elapsed_seconds)}}</span></p>
      <p v-if="step.details.run_visited?.length">本次到访　{{step.details.run_visited.join(' → ')}}</p>
    </template>
    <ReportDetails v-if="!step.police || step.details.rounds?.length || step.displayMaterials.length" :label="step.dayLabel" class="patrol-day">
      <p v-if="step.police">{{step.details.route}} · {{step.details.game_day}}</p>
      <ReportDetails v-for="(group, groupIndex) in step.roundGroups" :key="groupIndex" class="patrol-rounds"
                     :label="groupIndex ? '本游戏日此前 '+group.length+' 圈' : undefined">
        <ReportDetails v-for="round in group" :key="round.number" class="patrol-round"
                       :label="step.police ? round.title + (round.finished ? ' · 已完成' : ' · 未完成') : undefined">
          <b v-if="!step.police">{{round.title}}</b>
          <ol v-if="step.police && round.visited.length" class="patrol-route">
            <li v-for="(leg,i) in round.visited" :key="i">{{leg.replace('->',' → ')}}</li>
          </ol>
          <p v-else-if="round.visited.length">{{round.visited.join(' → ')}}</p>
          <p v-if="round.minimap_fixes || round.world_map_fixes">场内定位　小地图 {{round.minimap_fixes}} 次 · 大地图 {{round.world_map_fixes}} 次</p>
          <p v-if="round.point_battles"><span v-for="(count,point) in round.point_battles" :key="point">{{point}} {{encounterCount(round,String(point),Number(count))}}　</span></p>
          <p v-if="round.unread.length">数量待核对　{{round.unread.join('、')}}</p>
          <ReportDetails v-if="round.receipts?.length" :label="'逐条拾取记录（'+round.receipts.length+'）'">
            <p v-for="(pickup,i) in round.receipts" :key="i">{{pickup.point || (pickup.completed_legs!=null ? '完成 '+pickup.completed_legs+' 段后' : '')}}　{{pickup.name}} × {{pickup.quantity}}
              <a v-if="pickup.evidence && pickup.run_id && pickup.run_id!=='inspection'" :href="artifact(pickup.evidence,pickup.run_id)" target="_blank" rel="noopener">提示画面</a>
            </p>
          </ReportDetails>
          <p v-for="(target,name) in step.details.material_targets" :key="name">{{name}} 本轮 {{round.materials?.[name]??0}} / {{target}}</p>
        </ReportDetails>
      </ReportDetails>
      <div v-if="step.displayMaterials.length" class="report-table"><table>
        <thead><tr><th>材料</th><th>本次实收</th><th>本游戏日累计</th></tr></thead>
        <tbody><tr v-for="item in step.displayMaterials" :key="item.name"><td>{{item.name}}</td><td>{{step.details.run_materials?.[item.name]??0}}</td><td>{{item.quantity}}</td></tr></tbody>
      </table></div>
      <p v-else-if="!step.police">尚无已确认数量的材料。</p>
    </ReportDetails>
  </section>
  <section v-if="stamina.plan" class="plan-report">
    <h3>本次体力安排</h3><p>{{stamina.plan.explanation}}</p>
    <small>来源：{{planLabels[stamina.plan.source]||stamina.plan.source}} · 游戏日期 {{stamina.plan.game_date}}</small>
    <div v-if="stamina.plan.targets?.length" class="report-table"><table><thead><tr><th>目标</th><th>类型</th><th>执行范围</th></tr></thead><tbody><tr v-for="(item,index) in stamina.plan.targets" :key="index"><td>{{item.target_name||`列表第 ${item.stage} 项`}}</td><td>{{categories[item.category]||item.category}}</td><td>{{stamina.plan.source==='cultivation'?'随培养需求与体力预算':stamina.plan.automatic_runs?(item.category==='weekly'?'按周本剩余次数与体力预算':'按剩余体力与保留量自动循环'):`最多 ${item.runs} 次`}}</td></tr></tbody></table></div>
    <p v-for="item in stamina.weekly_skipped||[]" :key="item.target_name">{{item.target_name}}：{{item.reason}}</p>
    <p v-if="stamina.weekly_remaining!=null">本次读取的周本剩余领奖次数：{{stamina.weekly_remaining}} / 3</p>
    <p v-for="item in stamina.recommended_consoles||[]" :key="item.set_name">推荐空幕：{{item.set_name}} · 副本：{{item.target.target_name}}</p>
    <div v-if="stamina.materials?.length" class="report-table"><p class="helper">最近一次选择副本时读取的材料数量；后续领取可能已改变库存。</p><table><thead><tr><th>培养材料</th><th>已有 / 需要</th><th>获取目标</th></tr></thead><tbody><tr v-for="item in stamina.materials" :key="item.name"><td>{{item.name}}</td><td>{{item.owned}} / {{item.needed}}</td><td>{{item.source?.target_name||'获取途径待适配'}}</td></tr></tbody></table></div>
  </section>
  <section v-for="(report,index) in claimReports" :key="index" class="plan-report">
    <h3>{{report.name}} · 领奖记录</h3><p><b>已确认消耗 {{report.stamina_spent}} 体力</b></p>
    <div class="report-table"><table><thead><tr><th>已领奖副本</th><th>消耗</th><th>结果</th></tr></thead><tbody><tr v-for="(claim,itemIndex) in report.claims" :key="itemIndex"><td>{{claim.target_name}}</td><td>{{claim.cost}}</td><td>已确认领奖</td></tr></tbody></table></div>
  </section>
  <section v-for="(report,index) in availabilityReports" :key="'availability-'+index" class="plan-report">
    <h3>{{report.name}} · 跳过与回退</h3>
    <p v-for="(item,itemIndex) in report.unavailable_targets||[]" :key="itemIndex"><b>{{item.target_name}}</b>：{{item.reason}} <small>本次不再重复尝试</small></p>
    <p v-for="(item,itemIndex) in report.fallbacks||[]" :key="'fallback-'+itemIndex">{{planLabels[item.from]||item.from}} → {{planLabels[item.to]||item.to}}：{{item.reason}}</p>
  </section>
  <section v-if="cityReport?.city_rounds?.length" class="plan-report">
    <p v-if="cityReport.estimate_700">700 都市活力预计 {{cityReport.estimate_700.minutes}} 分钟、{{cityReport.estimate_700.rounds}} 轮。{{cityReport.estimate_700.basis}}</p>
    <h3>店长特供 · 结算记录</h3><p><b>已核对消耗 {{cityReport.vitality_spent}} 都市活力</b></p>
    <div class="report-table"><table><thead><tr><th>关卡</th><th>活力消耗</th><th>星级</th><th>营业 / 完整循环</th><th>营业额</th><th>结果确认</th></tr></thead><tbody><tr v-for="(round,index) in cityReport.city_rounds" :key="index"><td>{{round.stage_name}}</td><td>{{round.cost}}</td><td>{{round.stars?`${round.stars} 星`:'历史未记录'}}</td><td>{{round.elapsed_seconds??'—'}} / {{round.cycle_seconds??'—'}} 秒</td><td>{{round.revenue??'达标'}}<span v-if="round.target_revenue"> / {{round.target_revenue}}</span></td><td>{{round.zero_vitality_probe?'零活力流程测试':round.reward_verified?'奖励与扣减已确认':'扣减已确认，奖励待核对'}}</td></tr></tbody></table></div>
  </section>
  <section v-for="(report,index) in combatReports" :key="'combat-'+index" class="plan-report">
    <h3>{{report.name}} · 战斗反馈</h3>
    <p><b>战斗用时 {{durationLabel(report.combat.elapsed_seconds)}}</b><span v-if="report.combat.progress?.remaining!=null"> · 剩余敌人 {{report.combat.progress.remaining}}</span></p>
    <p v-for="(entry,entryIndex) in report.combat.entries||[]" :key="entryIndex">{{entry.mode==='matchmaking'?'匹配挑战':'单人挑战'}}<span v-if="entry.wait_seconds!=null"> · 等待 {{entry.wait_seconds}} 秒</span></p>
    <p>普攻 {{report.combat.attack_clicks??0}} 次 · 技能输入 {{report.combat.skill_inputs??0}} 次 · 技能状态变化 {{report.combat.cooldown_transitions??0}} 次 · 确认换人 {{report.combat.switches_confirmed??0}} 次 · 闪避 {{report.combat.dodges??0}} 次</p>
    <p v-if="report.combat.reaction_switches||report.combat.special_entries">环合换人 {{report.combat.reaction_switches??0}} 次 · 独立反应反馈 {{report.combat.reactions_confirmed??0}} 次 · 特殊技能进入 / 确认退出 {{report.combat.special_entries??0}} / {{report.combat.special_exits??0}}</p>
    <details class="raw-result"><summary>战斗性能与角色策略</summary>
    <div class="report-table"><table><thead><tr><th>画面更新</th><th>取帧 P95</th><th>画面到输入 P95</th><th>OCR 次数</th><th>进程 CPU 均值</th></tr></thead><tbody><tr>
      <td>{{report.combat.performance.hud_hz}} 次/秒</td><td>{{report.combat.performance.capture_ms?.p95??'—'}} ms</td><td>{{report.combat.performance.hud_to_input_ms?.p95??'—'}} ms</td><td>{{report.combat.performance.ocr_calls}}</td><td>{{report.combat.performance.process_tree_cpu_percent}}%</td>
    </tr></tbody></table></div>
    <p v-if="report.combat.performance.recognition_ms">局部识别 P95：{{report.combat.performance.recognition_ms.p95}} ms · 普攻间隔 P95：{{report.combat.performance.attack_interval_ms?.p95??'—'}} ms · 换人确认后接技能 P95：{{report.combat.performance.switch_confirmed_to_skill_ms?.p95??'—'}} ms</p>
    <small>技能输入与观察到的冷却变化分别记录。延迟指本地画面采样到按键发送；CPU 100% 约为一个逻辑核。</small>
    <div v-if="report.combat.profiles" class="report-table"><p class="helper">策略资源 {{report.combat.profiles.builtin_version}} · 账号档案 {{report.combat.profiles.account_version}}</p><table><thead><tr><th>位置</th><th>角色</th><th>策略来源</th></tr></thead><tbody><tr v-for="profile in report.combat.profiles.resolved_profiles||[]" :key="profile.slot"><td>{{profile.slot}}</td><td>{{profile.character}}</td><td>{{({account:'账号配置',builtin:'内置档案',generic:'通用策略，特殊机制未适配'} as Record<string,string>)[profile.source]||profile.source}}</td></tr></tbody></table></div>
    </details>
    <p v-if="report.combat.hud_artifact"><a :href="artifact(report.combat.hud_artifact)" target="_blank" rel="noopener">查看停止时的战斗区域</a></p>
  </section>
  <ReportDetails v-for="group in evidenceGroups" :key="runId+(group.label || 'images')" :label="group.label" class="report-images">
    <div class="evidence-grid">
      <a v-for="(file,stage) in group.files" :key="stage" :href="artifact(file)" :title="file" target="_blank" rel="noopener">
        <span>{{evidenceLabel(stage)}}</span><img :src="artifact(file)" alt="游戏任务结果画面" loading="lazy"/>
      </a>
    </div>
  </ReportDetails>
  <a v-if="result.artifact" :href="artifact(result.artifact)" target="_blank" rel="noopener">查看失败时的游戏画面 →</a>
  <ReportDetails v-if="Object.keys(result).length" :key="runId" class="raw-result" label="完整结果数据"><pre>{{JSON.stringify(result,null,2)}}</pre></ReportDetails>
</template>
<style scoped>
.patrol-summary { display:flex; flex-wrap:wrap; gap:4px 16px; align-items:baseline; margin-bottom:8px; overflow-wrap:anywhere; }
.patrol-summary b { color:var(--text); }
.patrol-summary span,.patrol-rounds,.patrol-day,details.report-images { color:var(--text-secondary); font-size:14px; }
.patrol-rounds,.patrol-day,details.report-images { line-height:1.9; overflow-wrap:anywhere; }
.patrol-round { margin:6px 0; }
details.patrol-round { padding-left:14px; }
.patrol-route { padding-left:2em; margin:6px 0; }
.patrol-route li::marker { color:var(--muted); }
.gift-receipts,.step-meta { display:flex; gap:5px 12px; flex-wrap:wrap; line-height:1.65; overflow-wrap:anywhere; }
.gift-receipts { list-style:none; padding:0; margin:0 0 10px; gap:6px; }
.gift-receipts li { background:var(--surface-muted); border:1px solid var(--border); padding:2px 8px; border-radius:6px; font-size:12px; }
.step-outcome p { line-height:1.7; overflow-wrap:anywhere; }
.step-report,.plan-report{margin-top:20px}.step-outcome{padding:14px 0;border-bottom:1px solid var(--border)}.step-outcome>div:first-child{display:flex;justify-content:space-between;gap:14px}.step-outcome p{margin:7px 0}.step-outcome small,.plan-report small{color:var(--muted)}.step-shot-links{display:flex;flex-wrap:wrap;gap:12px;margin-top:6px;font-size:12.5px}.step-shot-links a{color:var(--accent);text-decoration:none}.step-shot-links a:hover{text-decoration:underline}.evidence-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin:20px 0}.evidence-grid a{color:var(--text-secondary);text-decoration:none}.evidence-grid img{display:block;width:100%;border-radius:8px;margin-top:7px}.report-table{overflow:auto;margin:12px 0}.report-table table{width:100%;border-collapse:collapse}.report-table th,.report-table td{text-align:left;padding:10px;border-bottom:1px solid var(--border)}.raw-result{margin-top:20px}.raw-result :deep(summary){cursor:pointer;color:var(--muted)}.raw-result pre{max-height:400px;overflow:auto;font-size:12px;background:var(--code-bg);color:var(--text-secondary);border:1px solid var(--border);padding:14px;border-radius:8px}
@media(max-width:600px){.evidence-grid{grid-template-columns:1fr}}
</style>

<style scoped>
.settlement{display:flex;gap:16px;flex-wrap:wrap;background:var(--accent-soft);border-radius:12px;padding:16px;color:var(--text-secondary)}
.settlement div{flex:1;min-width:115px}.settlement b{display:block;margin-top:6px;color:var(--accent);font-size:16px}
</style>
