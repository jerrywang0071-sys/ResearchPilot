<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Check, FileText, LoaderCircle, Plus, RefreshCw, Search, X } from 'lucide-vue-next'
import type { Bootstrap, Client, Entity, Project, Memory, Report, Skill, State } from './client'
import { message, panels, pretty, type Panel } from './labels'

const props=defineProps<{
  api:Client; config:Bootstrap; panel:Panel; project?:Project; session?:Entity; reload:()=>Promise<void>
}>()
const skills=defineModel<string[]>('skills',{required:true})
const emit=defineEmits<{close:[]; example:[text:string]}>()
const examples:Record<string,string>={
  local_docs:'查询 MCP 工作区说明',
  public_docs:'联网读取 https://docs.python.org/3/library/asyncio.html'
}
const modal=ref<HTMLDialogElement>()
const pending=ref(false)
const error=ref('')
const result=ref('')
const records=ref<Memory[]>([])
const available=ref<Skill[]>([])
const stats=ref<Record<string,number|null>>()
const state=ref<State>()
const preview=ref<{path:string;content:string;truncated:boolean}>()
function openFile(path:string) {
  void act(async()=>{
    preview.value=undefined
    const data=await api.get<{content:string;truncated:boolean}>(base+'/preview?'+new URLSearchParams({path}))
    preview.value={path,...data}
  })
}
const report=ref<Report>()
const query=ref('')
const edit=ref({scope:'project',kind:'semantic',content:'',id:''})
const learning={disabled:'关闭',suggest:'仅建议',supervised:'人工审批',auto:'自动启用',advanced:'高级优化'}
const scopes:Record<string,string>={global:'全局',project:'项目',session:'会话'}
const kinds:Record<string,string>={working:'工作',episodic:'情景',semantic:'语义',procedural:'程序'}
const labels={runs:'总运行数',completed:'完成',verified:'验证通过',input_tokens:'输入 tokens',output_tokens:'输出 tokens',duration_ms:'耗时 (ms)',tool_calls:'工具调用'}
const base='/projects/'+props.project?.id
const sid=props.session?.id ?? ''
const api=props.api

async function act(fn:()=>Promise<void>) {
  if (pending.value) return
  pending.value=true
  error.value=''
  result.value=''
  try { await fn() } catch(e) {error.value=message(e)}
  finally {pending.value=false}
}
async function load() {
  switch(props.panel) {
    case 'state': preview.value=undefined; state.value=await api.get(base+'/state'); break
    case 'memory': {
      const params=new URLSearchParams({q:query.value})
      if (sid) params.set('session_id',sid)
      records.value=await api.get(base+'/memory?'+params)
      break
    }
    case 'eval': report.value=await api.get('/eval'); break
    case 'skills': available.value=await api.get(base+'/skills'); break
    case 'stats': stats.value=await api.get('/stats'); break
    default: await props.reload()
  }
}
function update(path:string, data:unknown) {
  void act(async ()=>{
    await api.post(path,data)
    await props.reload()
    if (props.panel==='memory') {
      clearEdit()
      await load()
    }
  })
}
function clearEdit() {
  edit.value={scope:'project',kind:'semantic',content:'',id:''}
}
function save() {
  void act(async ()=>{
    const {id,scope,kind,content}=edit.value
    await api.post(base+'/memory',{scope,kind,content:content.trim(),session_id:sid,...(id?{id}:{})})
    clearEdit()
    query.value=''
    await load()
  })
}
function remove(m:Memory) {
  if (!window.confirm('确定删除这条'+scopes[m.scope]+'记忆？删除后无法恢复。')) return
  void act(async ()=>{
    await api.remove(base+'/memory/'+encodeURIComponent(m.id)+'?session_id='+encodeURIComponent(sid))
    if (edit.value.id===m.id) clearEdit()
    await load()
  })
}
function handle(s:Skill,action:string) {
  void act(async ()=>{
    const response=await api.post(base+'/skills/'+encodeURIComponent(s.id),{action})
    result.value=action==='evaluate' ? pretty(response) : ''
    await load()
    if (action==='disable' || action==='rollback') skills.value=skills.value.filter(id=>id!==s.id)
  })
}
function runEval() {
  void act(async ()=>{report.value=await api.post('/eval')})
}
onMounted(()=>{
  modal.value?.showModal()
  void act(load)
})
</script>
<template>
  <dialog ref="modal" @cancel.prevent="!pending && emit('close')">
    <header>
      <component :is="panels[panel].icon"/><h2>{{panels[panel].title}}</h2>
      <LoaderCircle v-if="pending" class="spinner"/>
      <button class="icon right" :disabled="pending" aria-label="关闭" @click="emit('close')"><X/></button>
    </header>
    <div class="management">
      <p v-if="error" role="alert" class="error">{{error}}</p>
      <template v-if="panel==='state' && state">
        <h3>{{project?.name}}<button class="icon right" aria-label="刷新" @click="act(load)"><RefreshCw/></button></h3>
        <p class="muted" v-if="project?.root">{{project.local?'已连接本机':'项目目录'}} · {{project.root}}</p>
        <pre>{{state.summary}}</pre>
        <div v-if="state.pending_effects?.length" class="error">请先核验结果未知的操作，避免重复执行。{{state.pending_effects.join('、')}}</div>
        <p v-for="warning in state.warnings" :key="warning" class="error">{{warning}}</p>
        <h3>变更记录</h3>
        <pre>{{state.changes.join('\n') || '暂无变更'}}</pre>
        <h3>工作区文件</h3>
        <div v-if="state.files.length" class="file-browser">
          <button v-for="file in state.files" :key="file" :disabled="pending" :aria-label="'预览 '+file"
            :class="{chosen:preview?.path===file}" @click="openFile(file)"><FileText/>{{file}}</button>
        </div>
        <p v-else class="muted">暂无可预览的 UTF-8 文本文件</p>
        <section v-if="preview" class="preview">
          <h3>{{preview.path}}<small class="right">本地只读预览</small></h3>
          <pre>{{preview.content || '空文件'}}</pre>
          <small v-if="preview.truncated">仅显示前 64,000 个字符。</small>
        </section>
        <details v-if="state.git"><summary>Git 状态</summary><pre>{{pretty(state.git)}}</pre></details>
          <details v-if="state.test_evidence && Object.keys(state.test_evidence).length"><summary>测试证据</summary><pre>{{pretty(state.test_evidence)}}</pre></details>
      </template>
      <template v-else-if="panel==='memory'">
        <div class="row">
          <strong>记忆功能{{config.memory_enabled?'已开启':'已关闭'}}</strong>
          <button class="secondary right" :disabled="pending" @click="update('/memory',{enabled:!config.memory_enabled})">{{config.memory_enabled?'停用':'开启'}}</button>
        </div>
        <form v-if="config.memory_enabled" class="record" @submit.prevent="save">
          <textarea v-model="edit.content" rows="3" maxlength="4000" aria-label="记忆内容" placeholder="记录要保留的信息…" required/>
          <div class="row wrap">
            <select v-model="edit.scope" :disabled="!!edit.id" aria-label="记忆范围">
              <option v-for="(label,k) in scopes" :key="k" :value="k" :disabled="k==='session' && !sid">{{label}}</option>
            </select>
            <select v-model="edit.kind" aria-label="记忆类型">
              <option v-for="(label,k) in kinds" :key="k" :value="k">{{label}}</option>
            </select>
            <button type="button" v-if="edit.id" @click="clearEdit">取消编辑</button>
            <button class="primary right" :disabled="pending||!edit.content.trim()">
              <Plus v-if="!edit.id"/>{{edit.id?'保存修改':'添加记忆'}}
            </button>
          </div>
        </form>
        <form class="row" @submit.prevent="act(load)">
          <input type="search" aria-label="搜索记忆" placeholder="搜索记忆" v-model="query">
          <button class="secondary" :disabled="pending"><Search/>搜索</button>
        </form>
        <div v-for="m in records" :key="m.id" class="record">
          <small>{{scopes[m.scope]}} · {{kinds[m.kind]}} · {{m.source}}</small>
          <p class="answer">{{m.content}}</p>
          <div class="row">
            <button class="secondary" :disabled="pending" @click="edit={...m}">编辑</button>
            <button class="danger" :disabled="pending" @click="remove(m)">删除</button>
          </div>
        </div>
        <p v-if="!records.length && !pending" class="muted">没有匹配的记忆</p>
      </template>
      <template v-else-if="panel==='skills'">
        <label class="row">学习模式
          <select :key="String(pending)" class="right" aria-label="学习模式" :disabled="pending" :value="config.learning"
            @change="update('/learning',{mode:($event.target as HTMLSelectElement).value})">
            <option v-for="(name,id) in learning" :key="id" :value="id">{{name}}</option>
          </select>
        </label>
        <p class="muted">勾选已启用的技能，将其用于下一条任务。</p>
        <pre v-if="result">{{result}}</pre>
        <div v-for="s in available" :key="s.id" class="record">
          <label class="row"><input type="checkbox" :value="s.id" v-model="skills" :disabled="pending||!s.enabled">
            <strong>{{s.name}}</strong><small>v{{s.version}} · {{scopes[s.scope] ?? s.scope}}</small>
          </label>
          <p>{{s.description}}</p><small>来源 · {{s.source}}</small>
          <details v-if="s.evaluation"><summary>评测记录</summary><pre>{{pretty(s.evaluation)}}</pre></details>
          <div class="row wrap">
            <button v-if="['builtin:report','learned:report'].includes(s.id)" class="secondary" :disabled="pending" @click="handle(s,'evaluate')">评测</button>
            <button v-if="s.id==='learned:report'" class="secondary" :disabled="pending" @click="handle(s,'rollback')">回滚</button>
            <button class="primary right" :disabled="pending" @click="handle(s,s.enabled?'disable':'enable')">{{s.enabled?'停用':'启用'}}</button>
          </div>
        </div>
        <p class="muted" v-if="!available.length && !pending">未发现技能</p>
      </template>
      <template v-else-if="panel==='plugins'">
        <div v-for="p in config.plugins" :key="p.id" class="record">
          <div class="row"><strong>{{p.name}}</strong>
            <button class="secondary right" :disabled="pending" @click="update('/plugins/'+encodeURIComponent(p.id),{enabled:!p.enabled})">
              <Check v-if="p.enabled"/>{{p.enabled?'停用':'启用'}}
            </button>
          </div>
          <p>{{p.description}}</p>
        </div>
        <p v-if="!config.plugins.length">未发现插件</p>
      </template>
      <template v-else-if="panel==='mcp'">
        <p class="muted">启用后，下一次任务可按权限调用服务。实际请求结果见运行轨迹。</p>
        <div v-for="s in config.mcp" :key="s.id" class="record">
          <div class="row"><strong>{{s.name}}</strong>
            <button class="secondary right" :disabled="pending" @click="update('/mcp/'+encodeURIComponent(s.id),{enabled:!s.enabled})">
              {{s.enabled?'停用':'启用'}}
            </button>
          </div>
          <dl>
            <dt>工具</dt><dd>{{s.tools.join('、') || '无'}}</dd>
            <dt>资源</dt><dd>{{s.resources.join('、') || '无'}}</dd>
            <dt>提示词</dt><dd>{{s.prompts.join('、') || '无'}}</dd>
          </dl>
          <button v-if="s.enabled && examples[s.id]" class="link" :disabled="pending" @click="emit('example',examples[s.id])">填入示例</button>
        </div>
        <p v-if="!config.mcp.length">未配置服务</p>
      </template>
      <template v-else-if="panel==='eval'">
        <button class="primary" :disabled="pending" @click="runEval">{{pending?'处理中…':'运行评测'}}</button>
        <template v-if="report">
          <p class="muted">{{report.notes}}</p>
          <div class="table-wrap" v-if="report.rows.length">
            <table>
              <thead><tr><th>配置</th><th>通过</th><th>成功率</th><th>耗时 (ms)</th><th>调用</th><th>Tokens</th></tr></thead>
              <tbody>
                <tr v-for="r in report.rows" :key="r.name">
                  <td>{{r.name}}</td><td>{{r.passed}} / {{r.total}}</td>
                  <td>{{r.success_rate==null?'未知':Number((r.success_rate*100).toFixed(2))+'%'}}</td>
                  <td>{{r.latency_ms ?? '未知'}}</td><td>{{r.tool_calls ?? '未知'}}</td><td>{{r.tokens ?? '未知'}}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else>尚无报告</p>
        </template>
      </template>
      <template v-else-if="panel==='stats' && stats">
        <p>全部项目与会话</p>
        <dl>
          <template v-for="(name,key) in labels" :key="key"><dt>{{name}}</dt><dd>{{stats[key] ?? '未知'}}</dd></template>
        </dl>
      </template>
    </div>
  </dialog>
</template>
<style scoped>
.file-browser {max-height:24dvh; overflow:auto; padding:4px; border:1px solid var(--line); border-radius:10px}
.file-browser button {padding:9px; width:100%; white-space:normal; overflow-wrap:anywhere}
.file-browser svg {color:var(--muted)}
.preview h3 {overflow-wrap:anywhere}
.preview small {flex-shrink:0}
.preview pre {max-height:32dvh; margin-top:10px}
</style>
