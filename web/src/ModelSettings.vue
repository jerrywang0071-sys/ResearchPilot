<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ChevronDown, Cpu, KeyRound, LoaderCircle, ShieldCheck, X } from 'lucide-vue-next'
import type { Client, ModelList, Provider } from './client'
import { message } from './labels'

const props = defineProps<{api:Client; providers:Provider[]; selected:string; reload:()=>Promise<void>; tuning?:boolean}>()
const emit = defineEmits<{close:[]; used:[model:string]; budgetSaved:[id:string,revision:string]}>()
const modal=ref<HTMLDialogElement>()
const selected=ref(props.selected)
const current=computed(()=>props.providers.find(v=>v.id===selected.value) ?? props.providers[0])
const model=ref(current.value.model)
const key=ref('')
const busy=ref(false)
const error=ref('')
const note=ref('')
const available=ref<string[]>([])
const options=computed(()=>available.value.length ? available.value : current.value.suggestions)
const keyText=computed(()=>key.value.trim())
const keyError=computed(()=>keyText.value && !/^[\x21-\x7e]{1,4096}$/.test(keyText.value) ? '请检查 API 密钥中是否有空格或无效字符。' : '')
const hasKey=computed(()=>!!(current.value.configured || current.value.source))
const ready=computed(()=>!busy.value && !keyError.value && !!(hasKey.value || keyText.value))
const contextText=ref('')
const outputText=ref('')
const idText=computed(()=>model.value.trim())
function looksLikeKey(value:string) {
  return /^(?:sk-|AIza)/.test(value) || /[a-f0-9]{32}\.[a-z0-9]{16}/i.test(value) ||
    (!!keyText.value && value.includes(keyText.value))
}
const misplacedKey='请将密钥填入 API 密钥一栏。'
function pasteModel(event:ClipboardEvent) {
  if(looksLikeKey(event.clipboardData?.getData('text')?.trim() ?? '')) {
    event.preventDefault()
    model.value=''
    error.value=misplacedKey
  }
}
const modelError=computed(()=>{
  if(props.tuning || current.value.limits_only || !idText.value) return ''
  if(looksLikeKey(idText.value)) return misplacedKey
  return /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,149}$/.test(idText.value) ? '' : '请填写模型 ID，省略网址、路径和空格。'
})
const limits=computed(()=>{
  const item=current.value
  const name=idText.value
  const dated=name.toLowerCase().replace(/-\d{4}-\d{2}-\d{2}$/, '')
  if (item.budgets && Object.hasOwn(item.budgets,name)) return item.budgets[name]
  if (item.budgets && Object.hasOwn(item.budgets,dated)) {
    return {...item.budgets[dated],context_window:null,max_tokens:null}
  }
  if(item.fallback && item.id==='gpt' && (/^(gpt-6|gpt-5(?:\.\d+)?-pro(?:-|$)|o[13]-pro)/.test(dated) || dated.includes('-codex'))) {
    return {...item.fallback,min_output:16}
  }
  return item.fallback
})
const fmt=(n:number)=>n.toLocaleString('en-US')
function tokens(text:string, fallback:number) {
  const value=text.trim()
  if(!value) return fallback
  const m=value.match(/^(\d+|\d{1,3}(?:,\d{3})+)([km]?)$/i)
  if(!m) return NaN
  const scale=m[2].toUpperCase()
  const n=Number(m[1].replaceAll(',','')) * (scale==='M'?1048576:scale==='K'?1024:1)
  return n<=2147483647 ? n : NaN
}
const windowSize=computed(()=>tokens(contextText.value,limits.value?.recommended_context??0))
const maxTokens=computed(()=>tokens(outputText.value,limits.value?.recommended_output??0))
const budgetError=computed(()=>{
  const spec=limits.value
  if(!spec) return ''
  if(!Number.isInteger(windowSize.value)||windowSize.value<2) return '请填写大于 1 的整数作为上下文窗口。'
  if(!Number.isInteger(maxTokens.value)) return '单次输出上限请填写整数。'
  if(maxTokens.value<spec.min_output) return '单次输出上限最低为 '+fmt(spec.min_output)+' tokens。'
  if(spec.max_output && maxTokens.value>spec.max_output) return '单次输出上限最高为 '+fmt(spec.max_output)+' tokens。'
  if(maxTokens.value>=windowSize.value) return '单次输出上限必须小于上下文窗口，请为输入留出空间。'
  return ''
})
const canSave=computed(()=>ready.value && !!idText.value && !modelError.value && !budgetError.value)
watch([()=>current.value.id, idText],()=>{
  contextText.value=String(limits.value?.context_window??'')
  outputText.value=String(limits.value?.max_tokens??'')
  error.value=''
},{immediate:true,flush:'sync'})
function budgetFields(){
  if(!limits.value) return {}
  return {
    context_window:contextText.value.trim()?windowSize.value:null,
    max_tokens:outputText.value.trim()?maxTokens.value:null
  }
}

function resetCheck() {
  note.value=''
  error.value=''
  available.value=[]
}
function choose(item:Provider) {
  if (item.id===current.value.id) return
  selected.value=item.id
  model.value=item.model
  key.value=''
  resetCheck()
}
async function submit(action:'save'|'clear'|'check') {
  if (busy.value || (action==='save' && !canSave.value) || (action==='check' && !ready.value)) return
  busy.value=true
  error.value=''
  note.value=''
  const id=current.value.id
  const base='/models/'+id
  const credentials=keyText.value?{api_key:keyText.value}:{}
  try {
    if (action==='check') {
      const result=await props.api.post<ModelList>(base+'/check',credentials)
      available.value=result.models
      note.value=result.models.length ? '已连接，服务商返回 '+result.models.length+' 个模型。请选用支持对话和工具调用的模型。':'已连接，未获取到模型列表，可手动填写模型 ID。'
      return
    }
    if (action==='clear') await props.api.post(base+'/clear')
    else if(props.tuning){
      const result=await props.api.post<{revision:string}>(base+'/limits',{...budgetFields(),model_revision:current.value.revision})
      emit('budgetSaved',id,result.revision)
    }
    else if(current.value.limits_only) await props.api.post(base+'/limits',budgetFields())
    else await props.api.post(base,{...credentials,model:model.value.trim(),...budgetFields()})
    key.value=''
    await props.reload()
    if (action==='save') emit('used',id)
    else {
      resetCheck()
      note.value=current.value.configured?'已移除临时密钥，恢复使用环境变量。':'已移除临时密钥。'
    }
  } catch(e) { error.value=message(e) }
  finally { busy.value=false }
}
onMounted(()=>modal.value?.showModal())
</script>
<template>
  <dialog aria-labelledby="cloud-title" ref="modal" @cancel.prevent="!busy && emit('close')">
    <header><Cpu/><h2 id="cloud-title">{{tuning?'调整成员用量':'模型设置'}}</h2>
      <button class="icon right" :disabled="busy" aria-label="关闭" @click="emit('close')"><X/></button>
    </header>
    <form class="management" autocomplete="off" @submit.prevent="submit('save')">
      <div v-if="!tuning" class="providers" role="group" aria-label="云端服务商">
        <button v-for="item in providers" :key="item.id" type="button" :disabled="busy"
          :aria-pressed="item.id===current.id" @click="choose(item)">
          <strong>{{item.name}}</strong>
          <small :class="{ready:item.configured && !item.invalid_budget}">{{item.invalid_budget?'需调整用量':!item.model?'需选择模型':item.configured?'已配置':'未配置'}}</small>
        </button>
      </div>
      <div class="host" id="provider-origin"><ShieldCheck/><span>{{current.origin}}</span></div>
      <div v-if="!tuning && !current.limits_only">
        <label for="api-key" class="row"><KeyRound/>API 密钥</label>
        <div class="row">
          <input id="api-key" type="password" v-model="key" :disabled="busy" maxlength="4096"
            aria-label="API 密钥" aria-describedby="provider-origin" :aria-invalid="!!keyError"
            autocomplete="new-password" spellcheck="false" @input="resetCheck"
            :placeholder="hasKey?'已配置，留空沿用现有密钥':'粘贴服务商提供的 API 密钥'">
          <button type="button" class="secondary" :disabled="!ready" @click="submit('check')">检测连接</button>
        </div>
        <p v-if="keyError" class="error" role="alert">{{keyError}}</p>
        <p class="muted">{{current.source==='environment'?'当前密钥来自服务端环境变量。':''}}请使用上方域名对应的 API 密钥。输入的密钥只保留到本地服务关闭。连接遵循系统代理设置，检测仅获取模型列表。</p>
        <p v-if="note" class="notice" role="status">{{note}}</p>
      </div>
      <div>
        <label for="model-id">模型 ID</label>
        <p class="error" v-if="!current.model && !idText">原模型 ID 无效，请重新选择或填写。</p>
        <div class="row wrap">
          <input id="model-id" aria-label="模型 ID" v-model="model" maxlength="150" :aria-invalid="!!modelError" @paste="pasteModel"
            autocomplete="off" spellcheck="false" required :disabled="busy||current.limits_only||tuning" placeholder="输入模型 ID">
          <label v-if="!tuning && !current.limits_only" class="switch-model select row">
            {{idText?'切换模型':'选择模型'}}<ChevronDown :size="15"/>
            <select aria-label="选择模型 ID" :value="options.includes(idText)?idText:''" :disabled="busy"
              @change="model=($event.target as HTMLSelectElement).value">
              <option disabled value="">{{idText?'手动填写':available.length?'账号模型':'常用模型'}}</option>
              <option v-for="name in options" :key="name" :value="name">{{name}}</option>
            </select>
          </label>
        </div>
        <p v-if="modelError" class="error" role="alert">{{modelError}}</p>
        <p v-if="error" role="alert" class="error">{{error}}</p>
      </div>
      <section v-if="limits" class="budgets" aria-label="模型用量设置">
        <div class="row">
          <strong>Token 设置</strong>
          <button type="button" class="link right" :disabled="busy"
            @click="contextText='';outputText=''">恢复推荐值</button>
        </div>
        <div class="budget-fields">
          <div>
            <label for="context-window">上下文窗口</label>
            <input id="context-window" v-model="contextText" aria-label="上下文窗口" inputmode="numeric"
              :disabled="busy" maxlength="18" :placeholder="fmt(limits.recommended_context)">
            <small>推荐 {{fmt(limits.recommended_context)}}</small>
            <small v-if="limits.max_input">输入最高 {{fmt(limits.max_input)}}</small>
          </div>
          <div>
            <label for="max-tokens">单次输出上限</label>
            <input id="max-tokens" v-model="outputText" aria-label="单次输出上限" inputmode="numeric"
              :disabled="busy" maxlength="18" :placeholder="fmt(limits.recommended_output)">
            <small>推荐 {{fmt(limits.recommended_output)}}</small>
            <small v-if="limits.max_output">最低 {{fmt(limits.min_output)}} · 最高 {{fmt(limits.max_output)}}</small>
            <small v-else>最低 {{fmt(limits.min_output)}} · 服务商上限未知</small>
          </div>
        </div>
        <p v-if="budgetError" class="error" role="alert">{{budgetError}}</p>
        <p v-else class="muted">本次设置可用输入约 {{fmt(Math.min(windowSize-maxTokens,limits.max_input??windowSize))}} tokens。留空使用推荐值，支持 1M、32K。推理可能占用输出预算。</p>
        <p v-if="limits.max_output && windowSize>limits.recommended_context" class="warning">已超过推荐窗口，请确认服务商支持此长度。</p>
      </section>
      <p class="privacy" v-if="tuning">保存到这个模型的设置，对之后的单人和团队任务都生效。增加输出上限可能增加费用和等待时间。</p>
      <p class="privacy" v-else>使用云端模型时，会话上下文、项目摘要、记忆和工具读取的内容可能发送给所选服务商，并按其规则计费。</p>
      <div class="row wrap actions">
        <button v-if="!tuning && current.source==='session'" type="button" class="forget" :disabled="busy" @click="submit('clear')">移除临时密钥</button>
        <button type="button" class="secondary right" :disabled="busy" @click="emit('close')">取消</button>
        <button class="primary" :disabled="!canSave"><LoaderCircle class="spinner" v-if="busy"/>保存并使用</button>
      </div>
    </form>
  </dialog>
</template>
<style scoped>
dialog {width:min(94vw,620px);max-height:94dvh}
.management {padding:16px 22px 0}
.management>*+* {margin-top:14px}
.management .actions {position:sticky;bottom:0;background:white;padding:12px 0;z-index:1;border-top:1px solid var(--line)}
.switch-model.select {display:flex;gap:6px;padding:10px 12px;color:var(--accent-dark);background:var(--tint);font-weight:500;margin:0;font-size:13px}
.switch-model:focus-within {outline:2px solid var(--accent)}
.budgets {border:1px solid var(--line);border-radius:12px;padding:13px 14px;font-size:13px}
.budgets .link {margin-top:0}
.budget-fields {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:13px;margin-top:12px}
.budget-fields input {width:100%;font-variant-numeric:tabular-nums}
.budget-fields label {margin-bottom:6px}
.budget-fields small {display:block;font-size:12px;color:var(--text);margin-top:4px}
.budgets .warning {color:#955200}
@media(max-width:460px){.budget-fields {grid-template-columns:1fr}}
.providers {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px}
.providers button {flex-direction:column;align-items:start;padding:13px;gap:5px;border:1px solid var(--line);border-radius:11px;white-space:normal}
.providers [aria-pressed=true] {border-color:var(--accent);color:var(--accent-dark);background:#f4f5ff}
.host {display:flex;align-items:center;gap:6px;font-size:12px;color:var(--text);margin-top:12px;overflow-wrap:anywhere}
.ready,.notice {color:#007456}
label {display:block;margin:0 0 9px;font-weight:550}
label svg {width:15px}
input {flex:1}
p {font-size:13px;line-height:1.6}
p.muted {margin-top:7px;font-size:12px}
.privacy {background:var(--panel);padding:11px 14px;border-radius:9px;color:var(--text)}
.forget {font-size:12px;color:var(--text)}
@media(max-width:530px) {
  .providers {grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}
  .providers button {padding:8px;font-size:12px;justify-content:space-between;gap:3px}
  .providers strong {overflow-wrap:anywhere}
  .management {padding:14px 14px 0}
  .actions button {padding-inline:8px}
}
</style>
