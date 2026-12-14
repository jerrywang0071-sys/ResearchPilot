<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { Check, Cpu, FlaskConical, UsersRound, X } from 'lucide-vue-next'
import type { Bootstrap, Model, TeamMemberChoice } from './client'
import { defaultEffort, demoTeam, effortLabel, teamScoring } from './labels'

const props=defineProps<{config:Bootstrap; selected:TeamMemberChoice[]; requestLimit?:number}>()
const emit=defineEmits<{close:[]; use:[team:TeamMemberChoice[],limit?:number]; configure:[model:string]}>()
const dialog=ref<HTMLDialogElement>()
const models=computed(()=>props.config.models.filter(m=>m.id!=='offline'))
const revision=(model:string)=>props.config.providers?.find(p=>p.id===model)?.revision
const key=(m:Model)=>m.team_identity || m.id
function localNotice(m:Model) {
  if(m.external) return ''
  if(m.local_delivery_retry) return '他评、自评、协商回应和交叉审查使用同一本机模型的结构化接口。交付格式不符时，同一本机模型通过结构化接口最多再生成一次。此次重试不调用云端，也不重读文件。'
  if(m.name!=='qwen3-0.6b · '+m.id) return ''
  switch(m.id.replace(/^custom-/,'')) {
    case 'openai': return '已启用结构化输出。该成员仅使用共享资料，不能主动读取项目文件。'
    case 'anthropic': return '该协议不强制输出格式。若交付内容格式不符，团队任务可能中断。'
    default: return ''
  }
}
const picks=ref<TeamMemberChoice[]>(props.selected.filter(p=>!demoTeam.includes(p.model)).map(p=>({...p})))
const count=computed(()=>picks.value.length)
const limit=ref(String(props.requestLimit??''))
const minimum=computed(()=>8*Math.max(2,count.value)+2)
const invalidLimit=computed(()=>limit.value!=='' && (
  !/^\d+$/.test(limit.value) || !Number.isSafeInteger(Number(limit.value)) || Number(limit.value)<minimum.value
))
const warning=ref('')
const rows=computed(()=>models.value.map(m=>{
  const chosen=picks.value.find(p=>p.model===m.id)
  const duplicate=!chosen && picks.value.some(p=>models.value.some(o=>o.id===p.model && key(o)===key(m)))
  return {m,chosen,duplicate,notice:chosen ? localNotice(m) : ''}
}))
function toggle(m:Model) {
  if(picks.value.some(p=>p.model===m.id)) {
    picks.value=picks.value.filter(p=>p.model!==m.id)
  } else if(count.value<5 && !rows.value.find(r=>r.m.id===m.id)?.duplicate) {
    picks.value.push({model:m.id,model_revision:revision(m.id)})
  }
}
function coordinate(person:TeamMemberChoice) {
  picks.value=[person,...picks.value.filter(p=>p.model!==person.model)]
}
// Retain this tab's explicit budget-only edit. Changes to credentials or
// model IDs elsewhere must still invalidate the existing selection.
function budgetSaved(id:string, nextRevision:string) {
  const member=picks.value.find(p=>p.model===id)
  if(member && member.model_revision===revision(id)) member.model_revision=nextRevision
}
defineExpose({budgetSaved})
function submit() {
  if(count.value<2 || count.value>5 || invalidLimit.value) return
  const team=picks.value.map(p=>({
    model:p.model,model_revision:p.model_revision,
    specialty:p.specialty?.trim() || undefined,reasoning_effort:p.reasoning_effort || undefined
  }))
  if(limit.value) emit('use',team,Number(limit.value))
  else emit('use',team)
}
watch(()=>props.config,()=>{
  const kept=picks.value.filter(p=>models.value.some(m=>m.id===p.model) && revision(p.model)===p.model_revision)
  if (kept.length!==count.value) warning.value='已取消选择配置发生变化的成员，请重新确认。'
  picks.value=kept
},{immediate:true})
onMounted(()=>dialog.value?.showModal())
</script>

<template>
  <dialog ref="dialog" aria-labelledby="team-title" @cancel.prevent="emit('close')">
    <header><UsersRound/><h2 id="team-title">团队协作</h2>
      <button class="icon right" aria-label="关闭团队设置" @click="emit('close')"><X/></button>
    </header>
    <form @submit.prevent="submit">
      <div class="management">
        <p>选择 2 至 5 个不同模型。第一位成员负责拆解目标和汇总。每人独立评价其余成员，打分时看不到他人的评分。之后再自评、协商分工，并行执行后互审成果。</p>
        <p>{{teamScoring}}</p>
        <section class="simulation row wrap">
          <div><strong>先试试搭建学习系统</strong><p>3 个模拟角色，使用固定示例，不调用外部 API。</p></div>
          <button type="button" class="secondary" @click="emit('use',demoTeam.map(model=>({model})))">
            <FlaskConical/>离线团队演示
          </button>
        </section>
        <div class="row wrap">
          <h3>参与模型 <small>{{count}} / 5</small></h3>
          <button v-if="config.providers?.length" class="link right" type="button" @click="emit('configure','')">
            <Cpu/>配置云端模型
          </button>
        </div>
        <p v-if="warning" role="status" class="muted">{{warning}}</p>
        <div class="models">
          <div v-for="{m,chosen,duplicate,notice} in rows" :key="m.id" class="person" :class="{picked:chosen}">
            <div class="row wrap">
              <label class="row">
                <input type="checkbox" :aria-label="'选择 '+m.name" :checked="!!chosen"
                  :disabled="!!duplicate||(!chosen && count>=5)" @change="toggle(m)">
                <strong>{{m.name}}</strong>
              </label>
              <small v-if="duplicate">同一模型已入组</small>
              <small v-else-if="chosen && picks[0]?.model===m.id" class="leader">协调者</small>
              <button v-else-if="chosen" class="link" type="button" :aria-label="'设 '+m.name+' 为协调者'" @click="coordinate(chosen)">设为协调者</button>
              <small v-else>{{m.external?'外接 API':'本地端点'}}</small>
            </div>
            <div class="traits" v-if="chosen">
              <label>专长提示 · 可选
                <input v-model="chosen.specialty" :aria-label="m.name+' 专长'" maxlength="120" placeholder="留空由所选成员协商分工">
              </label>
              <label>推理强度
                <select :value="chosen.reasoning_effort??''" :disabled="!m.reasoning_efforts?.length"
                  :aria-label="m.name+' 推理强度'" @change="chosen.reasoning_effort=($event.target as HTMLSelectElement).value">
                  <option value="">{{m.reasoning_efforts?.length?defaultEffort(m.id,m.reasoning_off_by_default):'不可调'}}</option>
                  <option v-for="level in m.reasoning_efforts" :key="level" :value="level">{{effortLabel(level)}}</option>
                </select>
              </label>
            </div>
            <div v-if="chosen && m.context_window && m.max_tokens" class="row wrap budget">
              <small>窗口 {{m.context_window.toLocaleString('en-US')}} · 单次输出上限 {{m.max_tokens.toLocaleString('en-US')}} tokens</small>
              <button v-if="revision(m.id)" class="link right" type="button"
                :aria-label="'调整 '+m.name+' 的 Token 设置'" @click="emit('configure',m.id)">调整</button>
            </div>
            <small v-if="chosen && m.reasoning_unverified">兼容档位的支持情况以服务商为准。</small>
            <small v-if="notice">{{notice}}</small>
          </div>
        </div>
        <section class="request-limit">
          <label class="row wrap">团队请求上限 · 每次任务
            <input v-model.trim="limit" inputmode="numeric" placeholder="留空不限次数" aria-label="团队请求上限"
              :aria-invalid="invalidLimit" aria-describedby="limit-help">
          </label>
          <p id="limit-help">
            <template v-if="count>=2">{{count}} 位成员通常约 {{7*count+2}} 次请求，其中他评占 {{count}} 次。设置上限时至少需 {{minimum}} 次，含每人一次修订的预留次数。</template>
            默认不限次数。持续读取项目文件可能增加费用，读取无进展时转入交付。
          </p>
          <p v-if="invalidLimit" role="alert">请填写 {{minimum}} 至 {{Number.MAX_SAFE_INTEGER}} 之间的整数，或留空。</p>
        </section>
        <p class="muted notes">本地端点需已启动。成员可接收目标、最近 3 轮已完成的对话摘要、项目摘要与记忆、讨论及草稿。本会话上次团队任务失败后，单独发送“继续”会把原目标发给本次所选成员。支持工具的成员还可按权限读取项目文件。外接 API 可能分别计费。每个新文件写入前均需确认，只读模式仅保留草稿。</p>
      </div>
      <footer class="row">
        <small v-if="count<2">还需选择 {{2-count}} 位成员</small>
        <button type="button" class="secondary right" @click="emit('close')">取消</button>
        <button class="primary" aria-label="使用团队" :disabled="count<2 || invalidLimit"><Check/>使用团队</button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog { width:min(94vw,610px) }
.management { padding-block:16px }
.management>*+* { margin-top:13px }
p { font-size:13px; color:var(--text) }
.simulation { background:#f2f3ff; border-radius:12px; padding:13px; justify-content:space-between; color:var(--accent-dark) }
.simulation p { font-size:12px; margin-top:3px }
.simulation .secondary { background:white; font-size:13px; padding:8px 10px; color:var(--accent-dark); border-color:#dadcf8 }
.link { margin-top:0 }
.models { display:grid; gap:8px; margin-top:8px }
.person { border:1px solid var(--line); border-radius:11px; padding:11px 13px; overflow-wrap:anywhere }
.person.picked { border-color:#b6b9f7; background:#fafaff }
.person label.row { flex:1; min-width:min(170px,100%); cursor:pointer }
.person input[type=checkbox] { margin:0; flex:none }
.person strong { min-width:0; font-weight:550 }
.leader { color:var(--accent-dark); background:var(--tint); padding:3px 7px; border-radius:6px }
.traits { display:grid; grid-template-columns:minmax(0,1fr) 125px; gap:10px; margin-top:12px }
.traits label { font-size:12px; color:var(--text) }
.traits input,.traits select { display:block; width:100%; height:38px; margin-top:5px; font-size:13px; padding:7px 9px }
.notes { font-size:12px }
.request-limit { font-size:13px; border-top:1px solid var(--line); padding-top:12px }
.request-limit input { max-width:180px; margin-left:auto }
.request-limit p { margin-top:6px; font-size:12px }
.request-limit [role=alert] { color:#b54433 }
.budget {margin-top:8px}
footer { position:sticky; bottom:0; background:white; border-top:1px solid var(--line); padding:14px 22px }
@media(max-width:450px){
  .request-limit input { max-width:none }
  .traits {grid-template-columns:1fr}
  footer {padding:12px}
  footer button {padding-inline:10px}
  header {padding-inline:15px}
}
</style>
