<script setup lang="ts">
import { computed } from 'vue'
import { NTag } from 'naive-ui'
import { apiPath, statusLabels, type RunEvent } from './api'
import { collectCombatReports, durationLabel, runtimeMetrics } from './runPresentation'
const props=withDefaults(defineProps<{runId:string;result:Record<string,any>;events?:RunEvent[]}>(),{events:()=>[]})
const stamina=computed(()=>props.result.steps?.find((item:any)=>item.step==='stamina')?.details||(props.result.details?.plan?props.result.details:props.result))
const claimReports=computed(()=>{
  const reports=(props.result.steps||[]).filter((step:any)=>step.details?.claims?.length).map((step:any)=>({name:step.name,...step.details}))
  const partial=props.result.details?.claims?.length?props.result.details:props.result.claims?.length?props.result:null
  if(partial)reports.push({name:'本次执行已确认的领奖',...partial})
  return reports
})
const cityReport=computed(()=>props.result.details?.city_rounds?props.result.details:props.result.steps?.find((item:any)=>item.details?.city_rounds)?.details)
const patrolReports=computed(()=>{
  const steps=(props.result.steps || []).filter((step:any)=>step.step==='overworld' && step.details?.route)
  const reports = steps.length ? steps : props.result.details?.route==='废弃演训场'
    ? [{details:props.result.details,message:props.result.message,elapsed_seconds:props.result.details.elapsed_seconds}] : []
  return reports.map((step:any) => {
    const d=step.details
    const selected = [...new Set<string>([...(d.material_filter || []), ...Object.keys(d.material_targets || {})])]
    const names = selected.length ? selected : Object.keys(d.materials || {})
    return {...step, displayMaterials:names.map(name=>({name, quantity:d.materials?.[name] ?? 0}))}
  })
})
const patrolReasons:Record<string,string>={route:'巡完全部点位',targets:'达到本轮材料目标',time_limit:'达到时限',already_done:'本游戏日已完成',phone_locked:'电话亭未激活',bike_missing:'第一格缺少可用摩托车'}
const safeReports=computed(()=>{
  const reports=(props.result.steps||[]).filter((s:any)=>s.step==='weekly_safes' && s.details?.boxes).map((s:any)=>s.details)
  if (!reports.length && props.result.details?.boxes) reports.push(props.result.details)
  if (!reports.length) {
    const checkpoints=new Map<string,any>()
    for (const event of props.events) {
      const phase=event.details.task_phase as any
      if (phase?.phase==='safe_progress' && phase.report?.boxes) checkpoints.set(phase.module_id,phase.report)
    }
    reports.push(...checkpoints.values())
  }
  return reports
})
const boxStates:Record<string,string>={remaining:'待前往',opening:'交互结果待核对',confirmed:'已确认'}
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
const metrics=computed(()=>runtimeMetrics(props.result,props.events))
function metricValue(key:string,kind='mean') {const value=metrics.value?.summary?.[key]?.[kind]??metrics.value?.latest?.[key];return typeof value==='number'?Math.round(value*10)/10:'—'}
const categories:Record<string,string>={character_exp:'角色经验',arc_exp:'弧盘经验',coins:'甲硬币',ability:'异能升级材料',arc:'弧盘突破材料',console:'空幕',weekly:'异象巡礼',hunter:'异象追猎'}
const evidence=computed(()=>({...props.result.input_evidence,...props.result.evidence}))
const stages:Record<string,string>={before:'输入前',menu:'菜单展开',restored:'菜单收起',moved:'移动后',camera:'视角输入后',coffee_report:'收菜结果',mail_reward:'邮件奖励',activity_rewards:'活跃度奖励',battle_pass_tasks:'环期任务',battle_pass_free:'免费环期奖励',weekly_allowance:'本周领奖次数',cultivation_plan:'培养计划',game_task_failed:'停止时的游戏画面',furniture_empty:'家具领取次数',furniture_reward:'家具奖励'}
function evidenceLabel(stage:string|number){const key=String(stage);return stages[key]||(key.startsWith('domain_reward_')?'副本领奖 '+key.slice(14):key.startsWith('weekly_reward_')?'周本领奖 '+key.slice(14):key)}
function artifact(file:string, runId=props.runId){return apiPath(`/runs/${encodeURIComponent(runId)}/artifact?name=${encodeURIComponent(file)}`)}
</script>
<template>
  <section v-if="result.steps?.length" class="step-report">
    <h3>各项执行结果</h3>
    <div v-for="step in result.steps" :key="step.module_id||step.step" class="step-outcome">
      <div><b>{{step.name}}</b><NTag size="small" :type="step.status==='failed'?'error':step.status==='partial'?'warning':step.verified?'success':'default'">{{statusLabels[step.status]||step.status}}</NTag></div>
      <p>{{step.message}}</p><small><span v-if="step.elapsed_seconds!=null">耗时 {{durationLabel(step.elapsed_seconds)}} · </span>{{step.verified?'已核对游戏状态':step.details?.reward_verified?'奖励已确认，收尾未完成':'尚未确认完成'}}<span v-if="step.code"> · {{step.code}}</span></small>
      <section v-if="step.step==='heist' && step.details?.rounds?.length" class="report-table" aria-label="粉爪撤离结算">
        <table>
          <thead><tr><th>轮次</th><th>方斯收益</th><th>爪爪币</th><th>藏品价值</th></tr></thead>
          <tbody><tr v-for="round in step.details.rounds" :key="round.round">
            <td>{{round.round}}</td>
            <td>{{round.reward_source==='settlement' ? round.heist_cash?.toLocaleString('zh-CN') ?? '—' : '—'}}</td>
            <td>{{round.heist_coins?.toLocaleString('zh-CN') ?? '—'}}</td>
            <td>{{round.heist_loot_value?.toLocaleString('zh-CN') ?? '—'}}</td>
          </tr></tbody>
        </table>
      </section>
    </div>
  </section>
  <section v-for="(report,index) in safeReports" :key="'safes-'+index" class="plan-report">
    <h3>每周保险箱 · {{report.game_week}} 当周</h3>
    <p>本周已确认 <b>{{report.confirmed_boxes}} / {{report.total_boxes}}</b> 箱 · 本次新增 <b>{{report.new_boxes}}</b> 箱</p>
    <p>本次已核实方斯 <b>{{report.run_fons.toLocaleString('zh-CN')}}</b> · 本周已核实方斯 {{report.week_fons.toLocaleString('zh-CN')}}
      <span v-if="report.unknown_amounts?.length"> · {{report.unknown_amounts.length}} 箱金额待核对</span></p>
    <div class="report-table"><table>
      <thead><tr><th>箱点</th><th>本周状态</th><th>方斯</th><th>画面</th></tr></thead>
      <tbody><tr v-for="box in report.boxes" :key="box.id">
        <td>{{box.name}}</td><td>{{boxStates[box.status]||box.status}}</td>
        <td>{{box.amount?.toLocaleString('zh-CN') ?? (box.status==='confirmed'?'待核对':'—')}}</td>
        <td><span v-if="box.evidence && box.run_id === 'inspection'">本机诊断截图</span><a v-else-if="box.evidence" :href="artifact(box.evidence,box.run_id)" target="_blank" rel="noopener">查看截图</a><span v-else>—</span></td>
      </tr></tbody>
    </table></div>
    <p v-for="entry in report.blocked||[]" :key="entry.id">{{entry.name}} · {{entry.reason}}
      <a v-if="entry.evidence" :href="artifact(entry.evidence)" target="_blank" rel="noopener">查看现场</a></p>
  </section>
  <section v-for="(step,index) in patrolReports" :key="'patrol-'+index" class="plan-report">
    <h3>废弃演训场 · {{step.details.game_day}}</h3>
    <p>{{patrolReasons[step.details.stop_reason] || step.message}} · 本次确认 {{step.details.run_battles ?? step.details.battles}} 场战斗<span v-if="step.elapsed_seconds != null"> · 本次用时 {{durationLabel(step.elapsed_seconds)}}</span></p>
    <p v-if="step.details.run_visited?.length">本次到访　{{step.details.run_visited.join(' → ')}}</p>
    <div v-for="(round,roundIndex) in step.details.rounds" :key="Number(roundIndex)">
      <b>第 {{Number(roundIndex)+1}} 圈 · 已巡 {{round.visited.length}} / {{round.total_points ?? step.details.total_points}} 点</b>
      <p v-if="round.visited.length">{{round.visited.join(' → ')}}</p>
      <p v-if="round.minimap_fixes || round.world_map_fixes">场内定位　小地图 {{round.minimap_fixes}} 次 · 大地图 {{round.world_map_fixes}} 次</p>
      <p v-if="round.point_battles"><span v-for="(count,point) in round.point_battles" :key="point">{{point}} {{encounterCount(round,String(point),Number(count))}}　</span></p>
      <p v-if="round.unread?.length">数量待核对　{{round.unread.join('、')}}</p>
      <details v-if="round.receipts?.length"><summary>逐条拾取记录（{{round.receipts.length}}）</summary>
        <p v-for="(pickup,i) in round.receipts" :key="i">{{pickup.point}}　{{pickup.name}} × {{pickup.quantity}}
          <a v-if="pickup.evidence && pickup.run_id && pickup.run_id!=='inspection'" :href="apiPath('/runs/'+encodeURIComponent(pickup.run_id)+'/artifact?name='+encodeURIComponent(pickup.evidence))" target="_blank" rel="noopener">提示画面</a>
        </p>
      </details>
      <p v-for="(target,name) in step.details.material_targets" :key="name">{{name}} 本轮 {{round.materials[name]??0}} / {{target}}</p>
    </div>
    <div v-if="step.displayMaterials.length" class="report-table"><table>
      <thead><tr><th>材料</th><th>本次实收</th><th>本游戏日累计</th></tr></thead>
      <tbody><tr v-for="item in step.displayMaterials" :key="item.name"><td>{{item.name}}</td><td>{{step.details.run_materials?.[item.name]??0}}</td><td>{{item.quantity}}</td></tr></tbody>
    </table></div>
    <p v-else>尚无已确认数量的材料。</p>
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
  <details v-if="metrics" class="raw-result"><summary>运行资源与识别耗时</summary><p class="helper">{{metrics.legacy?'历史记录：显示最近保留的样本。':'本轮累计采样汇总，失败或中断后仍保留。'}}此处仅记录运行性能，不代表奖励已领取。</p><div class="report-table"><table><thead><tr><th>进程 CPU {{metrics.legacy?'最近值':'均值'}}</th><th>内存峰值</th><th>取帧{{metrics.legacy?'最近值':'均值'}}</th><th>OCR {{metrics.legacy?'最近值':'均值'}}</th></tr></thead><tbody><tr><td>{{metricValue('tree_cpu_percent')}}%</td><td>{{metricValue('tree_rss_mb','max')}} MB</td><td>{{metricValue('screenshot_ms')}} ms</td><td>{{metricValue('ocr_ms')}} ms</td></tr></tbody></table></div><small>CPU 100% 约为一个逻辑核；没有采样的项目显示 —。</small></details>
  <div v-if="Object.keys(evidence).length" class="evidence-grid"><a v-for="(file,stage) in evidence" :key="stage" :href="artifact(file)" target="_blank" rel="noopener"><span>{{evidenceLabel(stage)}}</span><img :src="artifact(file)" alt="游戏任务结果画面" loading="lazy"/></a></div>
  <a v-if="result.artifact" :href="artifact(result.artifact)" target="_blank" rel="noopener">查看失败时的游戏画面 →</a>
  <details v-if="Object.keys(result).length" class="raw-result"><summary>完整结果数据</summary><pre>{{JSON.stringify(result,null,2)}}</pre></details>
</template>
<style scoped>
.step-report,.plan-report{margin-top:20px}.step-outcome{padding:14px 0;border-bottom:1px solid #e1e4e9}.step-outcome>div{display:flex;justify-content:space-between;gap:14px}.step-outcome p{margin:7px 0}.step-outcome small,.plan-report small{color:#6a7079}.evidence-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin:20px 0}.evidence-grid a{color:#485464;text-decoration:none}.evidence-grid img{display:block;width:100%;border-radius:8px;margin-top:7px}.report-table{overflow:auto;margin:12px 0}.report-table table{width:100%;border-collapse:collapse}.report-table th,.report-table td{text-align:left;padding:10px;border-bottom:1px solid #e1e4e9}.raw-result{margin-top:20px}.raw-result summary{cursor:pointer;color:#656b74}.raw-result pre{max-height:400px;overflow:auto;font-size:12px;background:#f4f5f7;padding:14px;border-radius:8px}
@media(max-width:600px){.evidence-grid{grid-template-columns:1fr}}
</style>
