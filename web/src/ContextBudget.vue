<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronRight, Layers, X } from 'lucide-vue-next'
import type { Bootstrap, Model, Run } from './client'

const props=defineProps<{config:Bootstrap; models:string[]; team:boolean; run?:Run; enabled:boolean}>()
const emit=defineEmits<{inspect:[id:string,index:number]}>()
const modal=ref<HTMLDialogElement>()
const selected=ref('')
const format=new Intl.NumberFormat('zh-CN')
const tokens=(n?:number|null)=>n==null?'—':format.format(n)

// A provider ID can be reused for a different model. Team snapshots carry
// the display name, so verify it against the recorded roster before matching.
function latest(model:Model) {
  const run=props.run
  if(!props.enabled || !run || props.team!==(run.mode==='team')) return
  if(props.team) {
    if(!run.team?.some(m=>m.model===model.id && m.name===model.name)) return
  } else if(run.model!==model.id || run.model_name!==model.name) return
  for(let i=run.snapshots.length-1;i>=0;i--) {
    const s=run.snapshots[i]
    if(s.role==='verifier') continue
    if(props.team ? s.member!==model.name : !!s.member) continue
    return {id:run.id,index:i,s}
  }
}
const rows=computed(()=>props.models.flatMap(id=>{
  const model=props.config.models.find(m=>m.id===id)
  if(!model) return []
  const provider=props.config.providers?.find(p=>p.id===id)
  const spec=provider?.budgets?.[provider.model]
  // Older catalogs may list only the undated preset. Its user overrides
  // belong to that exact ID, but published limits also apply to dated IDs.
  const preset=provider && !provider.limits_only
    ? provider.budgets?.[provider.model?.toLowerCase().replace(/-\d{4}-\d{2}-\d{2}$/, '')] : undefined
  const window=model.context_window ?? spec?.context_window ?? spec?.recommended_context ?? preset?.recommended_context
  const reserve=model.max_tokens ?? spec?.max_tokens ?? spec?.recommended_output ?? preset?.recommended_output
  if(!window || reserve==null) return []
  const limit=Math.min(window-reserve,model.max_input ?? spec?.max_input ?? preset?.max_input ?? window)
  const last=latest(model)
  const request=last && last.s.budget===window && last.s.reserved===reserve ? last : undefined
  const used=request?.s.input_tokens ?? request?.s.estimated_tokens
  const source=used==null?'输入':request?.s.input_tokens==null?'最近估算':'最近实测'
  const remaining=used==null ? null : Math.max(0,limit-used)
  return [{id,name:model.name,window,reserve,limit,used,source,remaining,request}]
}))
const current=computed(()=>rows.value.find(r=>r.id===selected.value))
function open(id:string) {
  selected.value=id
  modal.value?.showModal()
}
</script>

<template>
  <div v-if="rows.length" class="budgets" :class="{team}" role="group" aria-label="上下文额度（tokens）">
    <div v-if="team" class="caption">成员上下文 · tokens</div>
    <button v-for="r in rows" :key="r.id" class="context-budget" type="button" aria-haspopup="dialog"
      :title="r.name+' · 查看上下文额度（tokens）'" @click="open(r.id)">
      <span class="label truncate">
        <Layers v-if="r.used==null" aria-hidden="true"/>
        <span v-else class="ring" aria-hidden="true" :style="{'--used':(r.used/r.window*100)+'%'}"/>
        <span class="truncate">{{team?r.name:'上下文'}}<span v-if="!team" class="unit"> · tokens</span></span>
      </span>
      <span class="usage">{{r.source}} {{tokens(r.used)}} / {{tokens(r.window)}}</span>
      <span class="capacity">
        <span>{{r.remaining==null?'输入上限':'输入余量'}} {{tokens(r.remaining??r.limit)}}</span>
        <span>输出预留 {{tokens(r.reserve)}}</span>
      </span>
      <ChevronRight/>
    </button>
  </div>
  <dialog ref="modal" aria-labelledby="context-title" @keydown.stop>
    <header><Layers/><h2 id="context-title">上下文额度</h2>
      <button class="icon right" aria-label="关闭上下文额度" @click="modal?.close()"><X/></button>
    </header>
    <div v-if="current" class="management">
      <strong>{{current.name}}</strong>
      <dl>
        <dt>上下文窗口</dt><dd>{{tokens(current.window)}} tokens</dd>
        <dt>输出预留</dt><dd>{{tokens(current.reserve)}} tokens</dd>
        <dt>输入上限</dt><dd>{{tokens(current.limit)}} tokens</dd>
        <dt>最近请求的输入</dt><dd>{{current.used==null?'未记录':current.source+' '+tokens(current.used)+' tokens'}}</dd>
        <dt>输入余量</dt><dd>{{current.remaining==null?'未知':tokens(current.remaining)+' tokens'}}</dd>
      </dl>
      <p v-if="!enabled">上下文检查插件已停用，仅显示当前配置。</p>
      <p v-else-if="current.used==null">尚无与当前配置匹配的输入用量。发送时，系统提示、项目资料和工具也会占用输入额度。</p>
      <p v-else>余量按最近一次请求的输入计算，包含当时的系统提示和工具信息。未计入正在编辑的内容，下一次请求可能使用不同的上下文。</p>
      <p v-if="current.limit<current.window-current.reserve">服务商另设输入上限，实际可输入的数量低于窗口减去输出预留。</p>
      <button v-if="current.request" class="link" @click="modal?.close(); emit('inspect',current.request.id,current.request.index)">
        查看第 {{current.request.index+1}} 轮快照<ChevronRight/>
      </button>
    </div>
  </dialog>
</template>

<style scoped>
.budgets { margin-top:6px; font-size:12px; color:var(--text); font-variant-numeric:tabular-nums }
.team { max-height:26dvh; overflow:auto }
.caption { padding:2px 5px; color:var(--muted) }
.context-budget { display:grid; width:100%; grid-template-columns:minmax(0,1fr) auto auto 14px;
  gap:4px 14px; padding:6px 5px; line-height:1.4; background:var(--panel) }
.context-budget+.context-budget { margin-top:2px }
.context-budget:focus-visible { outline-offset:-2px }
.label { display:flex; align-items:center; gap:6px; font-weight:550; color:var(--accent-dark) }
.ring { flex:none; border-radius:50%; width:14px; height:14px;
  background:radial-gradient(closest-side,white 63%,transparent 67%),conic-gradient(var(--accent) var(--used),#cdd2e6 0) }
.context-budget>svg { width:14px; grid-column:-2; grid-row:1; color:var(--accent) }
.label svg { width:14px; height:14px }
.capacity { display:flex; gap:14px; justify-content:space-between }
dialog { width:min(94vw,430px); font-size:13px; overflow-wrap:anywhere }
dialog p { color:var(--text) }
@container (max-width:620px) {
  .context-budget { grid-template-columns:minmax(6em,1fr) minmax(0,max-content) 14px; gap:4px 6px }
  .usage { white-space:normal; word-break:keep-all; text-align:right }
  .capacity { grid-column:1/3; grid-row:2; gap:2px; flex-wrap:wrap }
}
@container (max-width:365px) {
  .budgets { font-size:11px }
  .context-budget { gap:3px; padding-inline:3px }
  .label { gap:3px }
  .ring,.label svg { width:11px; height:11px }
  .unit { display:none }
}
</style>
