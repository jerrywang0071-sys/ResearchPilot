<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import {
  ArrowUp, ArrowUpRight, Bot, Calculator, Check, ChevronDown, ChevronRight, ChevronsUpDown,
  CircleAlert, Cpu, Files, FileSpreadsheet, Folder, FolderPlus, FolderOpen, Gauge, LoaderCircle, Menu,
  MessageSquare, PanelLeftClose, PanelRight, Plus, RefreshCw, ShieldCheck, Sparkles, Square, UsersRound, X
} from 'lucide-vue-next'
import { active, Client, type Bootstrap, type Entity, type Project, type Run, type State, type TeamChoice } from './client'
import { defaultEffort, demoGoal, demoTeam, effortLabel, message, modes, modeHelp, panels, permissions, pretty, statuses, teamScoring, type Panel } from './labels'
import Inspector from './Inspector.vue'
import ContextBudget from './ContextBudget.vue'
import Management from './Management.vue'
import LocalProject from './LocalProject.vue'
import ModelSettings from './ModelSettings.vue'
import TeamSetup from './TeamSetup.vue'
import TeamRun from './TeamRun.vue'

const api = new Client()
const config = ref<Bootstrap>()
const project = ref<Project>()
const importing = ref(false)
const settings = ref<string>()
const sessions = ref<Entity[]>([])
const session = ref<Entity>()
const runs = ref<Run[]>([])
const state = ref<State>()
const selected = ref('')
const inspected = computed(() => runs.value.find(r=>r.id===selected.value) ?? runs.value.at(-1))
const current = computed(() => runs.value.find(active))
const busy = ref(false)
const error = ref('')
const offline = ref(false)
let stream = new AbortController()
const mode = ref('agent')
const editingTeam = ref(false)
const teamSetup=ref<InstanceType<typeof TeamSetup>>()
function budgetSaved(id:string, revision:string){
  teamSetup.value?.budgetSaved(id,revision)
}
const teamChoice = ref<TeamChoice>({team:[]})
const members = computed(()=>teamChoice.value.team)
const isTeam = computed(()=>mode.value==='team')
const demo = computed(()=>isTeam.value && members.value[0]?.model===demoTeam[0])
const roster = computed(()=>members.value.map(p=>config.value?.models.find(m=>m.id===p.model)?.name??p.model))
const teamIssue = computed(()=>{
  if(!isTeam.value) return ''
  if(demo.value) return goal.value.includes('学习系统')?'':'演示仅支持学习系统'
  if(members.value.length<2 || members.value.some(p=>
    !config.value?.models.some(m=>m.id===p.model) ||
    p.model_revision!==config.value?.providers?.find(m=>m.id===p.model)?.revision
  )) return '成员配置已变更，请重新选择'
  return ''
})
const availablePermissions=computed(()=>Object.fromEntries(
  Object.entries(permissions).filter(([id])=>!isTeam.value || id!=='full_access')
))
const model = ref('offline')
const effort = ref('')
const permission = ref('standard')
const goal = ref('')
const skills = ref<string[]>([])
const panel = ref<Panel>()
const input = ref<HTMLTextAreaElement>()
const conversation = ref<HTMLElement>()
const createDialog = ref<HTMLDialogElement>()
const creating = ref<'project'|'session'>('session')
const newName = ref('')
const nav = ref(window.innerWidth>800)
const detail = ref(window.innerWidth>1100)
const inspector = ref<InstanceType<typeof Inspector>>()
const trace = ref(false)
const inspectorEnabled = computed(() => config.value?.plugins.find(p=>p.id==='inspector')?.enabled !== false)
const modelName = computed(() => inspected.value?.model_name ?? config.value?.models.find(m=>m.id===(inspected.value?.model ?? model.value))?.name)
const cloud = computed(()=>config.value?.providers?.find(p=>p.id===model.value))
const chosenModel = computed(()=>config.value?.models.find(m=>m.id===model.value))
const effortOptions = computed(()=>chosenModel.value?.reasoning_efforts ?? [])
const effortDefault = computed(()=>defaultEffort(model.value,chosenModel.value?.reasoning_off_by_default))
const effortText = computed(()=>{
  if (!effortOptions.value.length) return '不可调'
  return effort.value ? effortLabel(effort.value) : effortDefault.value
})
const effortHelp = computed(()=>{
  if (!effortOptions.value.length) return '当前模型不支持调整推理强度'
  const note=chosenModel.value?.reasoning_unverified?'（兼容档位，支持情况以服务商为准）':''
  return '推理强度 · '+effortText.value+note
})
watch([model, ()=>cloud.value?.revision, ()=>chosenModel.value?.name, ()=>effortOptions.value.join(',')],()=>{
  effort.value=''
})
const inspectedEffort = computed(()=>{
  const run=inspected.value
  if (!run) return effortText.value
  if (run.reasoning_effort) return effortLabel(run.reasoning_effort)
  if (run.reasoning_effort===undefined) return '未记录'
  const info=config.value?.models.find(m=>m.id===run.model)
  if (info && (!run.model_name || run.model_name===info.name)) {
    return info.reasoning_efforts?.length ? defaultEffort(info.id,info.reasoning_off_by_default) : '不可调'
  }
  return defaultEffort(run.model)
})
const shortcuts = computed(()=>[
  ...(state.value?.files.includes('sales.csv')?[{icon:FileSpreadsheet,title:'分析数据',text:'分析 sales.csv 并生成报告'}]:
      [{icon:FolderOpen,title:'项目状态',text:'/context'}]),
  {icon:Files,title:'浏览文件',text:'列出工作区文件'},
  {icon:Calculator,title:'快速计算',text:'计算 2 + 3'}
])
const navigation:Panel[] = ['memory','skills','plugins','mcp','eval']

function narrow() {
  if (window.innerWidth<=800) nav.value=false
  if (window.innerWidth<=1100) detail.value=false
}
function show(page:Panel) {
  narrow()
  panel.value=page
}
function inspect(id:string) {
  selected.value=id
  trace.value=true
  detail.value=true
}
async function inspectRequest(id:string, index:number) {
  selected.value=id
  trace.value=false
  detail.value=true
  await nextTick()
  inspector.value?.showRequest(index)
}
function scrollDown() {
  void nextTick(() => {
    const el=conversation.value
    if (el) el.scrollTop=el.scrollHeight
  })
}
async function guarded(fn:()=>Promise<void>) {
  if (busy.value) return
  busy.value=true
  error.value=''
  try { await fn() } catch (e) { error.value=message(e) }
  finally { busy.value=false }
}
async function bootstrap() {
  const data=await api.get<Bootstrap>('/bootstrap')
  if(data.custom_providers?.length) data.providers=[...(data.providers??[]),...data.custom_providers]
  api.token=data.token
  config.value=data
  if (!data.models.some(m=>m.id===model.value)) model.value=data.models[0]?.id ?? ''
}
async function refreshState() {
  const p=project.value
  if (!p) return
  const result=await api.get<State>('/projects/'+p.id+'/state')
  if (project.value?.id===p.id) state.value=result
}
function reload() {
  return guarded(async () => {
    await bootstrap()
    const all=config.value!.projects
    await chooseProject(all.find(p=>p.id===project.value?.id) ?? all[0], session.value?.id)
  })
}
function listen(id:string) {
  const sid=session.value!.id
  const signal=stream.signal
  api.watch(id,sid,signal,run=>{
    const el=conversation.value
    const follow=!el || el.scrollTop+el.clientHeight>=el.scrollHeight-60
    const at=runs.value.findIndex(r=>r.id===id)
    if (at<0) runs.value.push(run)
    else runs.value[at]=run
    if (follow || run.approval) scrollDown()
    if (!active(run)) refreshState().catch(e=>{ if(!signal.aborted) error.value=message(e) })
  }).catch(e=>{
    if (signal.aborted) return
    offline.value=true
    error.value='连接中断，后台任务可能仍在执行。'+message(e)
  })
}
function reset() {
  stream.abort()
  stream=new AbortController()
  runs.value=[]
  permission.value='standard'
  skills.value=[]
  selected.value=''
  offline.value=false
  trace.value=false
}
async function chooseSession(target?:Entity) {
  reset()
  narrow()
  session.value=target
  goal.value=''
  if (!target) return
  runs.value=await api.get<Run[]>('/sessions/'+target.id+'/runs')
  runs.value.filter(active).forEach(r=>listen(r.id))
  scrollDown()
}
async function chooseProject(target?:Project, sid?:string) {
  if(project.value?.id!==target?.id) {
    if(cloud.value || chosenModel.value?.external) model.value='offline'
    teamChoice.value={team:[]}
    if(isTeam.value) mode.value='agent'
  }
  reset()
  state.value=undefined
  project.value=target
  sessions.value=[]
  session.value=undefined
  if (!target) return
  sessions.value=await api.get<Entity[]>('/projects/'+target.id+'/sessions')
  await chooseSession(sessions.value.find(s=>s.id===sid) ?? sessions.value[0])
  await refreshState()
}
function selectProject(e:Event) {
  const value=(e.target as HTMLSelectElement).value
  if (value==='new'||value==='import') {
    ;(e.target as HTMLSelectElement).value=project.value?.id ?? ''
    if (value==='import') return importLocal()
    openCreate('project')
  } else void guarded(()=>chooseProject(config.value?.projects.find(p=>p.id===value)))
}
function importLocal() {
  narrow()
  importing.value=true
}
function useProject(p:Project) {
  importing.value=false
  void guarded(async()=>{
    const projects=config.value!.projects
    const index=projects.findIndex(item=>item.id===p.id)
    if(index>=0) projects[index]=p
    else projects.push(p)
    await chooseProject(p)
  })
}
function configureModel(id:string) {
  narrow()
  settings.value=id
}
function configured(id:string) {
  settings.value=undefined
  if(!editingTeam.value) {
    if(isTeam.value) mode.value='agent'
    model.value=id
  }
}
function setupTeam() {
  narrow()
  editingTeam.value=true
}
function selectMode(e:Event) {
  const select=e.target as HTMLSelectElement
  if(select.value==='team') {
    select.value=mode.value
    setupTeam()
  } else mode.value=select.value
}
function useTeam(chosen:TeamChoice['team'], limit?:number) {
  editingTeam.value=false
  model.value='offline'
  mode.value='team'
  teamChoice.value={team:chosen}
  // Omission preserves the legacy cap. Only explicit null requests unlimited calls.
  if(!demo.value) teamChoice.value.team_request_limit=limit??null
  if(permission.value==='full_access') permission.value='standard'
  if(demo.value && !goal.value.trim()) goal.value=demoGoal
  void nextTick(()=>input.value?.focus())
}
function selectModel(e:Event) {
  const select=e.target as HTMLSelectElement
  const id=select.value
  if (id==='configure'||config.value?.providers?.some(p=>p.id===id&&!p.configured)) {
    select.value=model.value
    configureModel(id==='configure'?model.value:id)
  } else model.value=id
}
function openCreate(type:'session'|'project') {
  creating.value=type
  newName.value=''
  createDialog.value?.showModal()
}
async function createSession(name:string) {
  const created=await api.post<Entity>('/projects/'+project.value!.id+'/sessions',{name})
  sessions.value.unshift(created)
  session.value=created
}
function create() {
  const name=newName.value.trim()
  if (!name) return
  createDialog.value?.close()
  void guarded(async ()=>{
    if (creating.value==='project') {
      const p=await api.post<Entity>('/projects',{name})
      config.value!.projects.push(p)
      await chooseProject(p)
    } else {
      await createSession(name)
      await chooseSession(session.value)
    }
  })
}
function authorize(e:Event) {
  const field=e.target as HTMLSelectElement
  if (field.value==='full_access' && !window.confirm('允许下一次任务直接使用当前系统账户的主机权限？这会绕过 Docker 隔离。仅在信任任务和工具时允许。')) {
    field.value=permission.value
    return
  }
  permission.value=field.value
}
function fill(text:string) {
  goal.value=text
  input.value?.focus()
}
function send() {
  const text=goal.value.trim()
  if (!text || current.value || !project.value || offline.value || teamIssue.value) return
  void guarded(async ()=>{
    const access=permission.value
    if(isTeam.value && access==='full_access') return
    if (access==='full_access') permission.value='standard'
    if (!session.value) await createSession('会话 ' + (sessions.value.length+1))
    const sid=session.value!.id
    const data={goal:text, mode:mode.value, model:isTeam.value?'offline':model.value, permission:access}
    const response=await api.post<{id:string}>('/sessions/'+sid+'/runs',{
      ...data,...(isTeam.value ? {...teamChoice.value,skills:[]} : {
        model_revision:cloud.value?.revision, skills:skills.value,
        ...(effort.value && effortOptions.value.includes(effort.value) ? {reasoning_effort:effort.value} : {}),
        ...(access==='full_access' ? {confirm_host:true} : {})
      })
    })
    runs.value.push({reasoning_effort:isTeam.value?null:effort.value||null,...data,id:response.id,session_id:sid,status:'queued',approval:null,
      created_at:new Date().toISOString(),answer:'',verified:false,events:[],snapshots:[]})
    selected.value=response.id
    goal.value=''
    skills.value=[]
    listen(response.id)
    scrollDown()
  })
}
function keydown(e:KeyboardEvent) {
  if (e.key==='Enter' && !e.shiftKey && !e.isComposing && e.keyCode!==229) {
    e.preventDefault()
    send()
  }
}
function filePreview(args:unknown):args is {path:string;content:string} {
  return !!args && typeof args==='object' && 'path' in args && typeof args.path==='string'
    && 'content' in args && typeof args.content==='string'
}
function control(run:Run, allow?:boolean) {
  const path='/runs/'+run.id
  void guarded(async ()=>{
    if (allow===undefined) await api.post(path+'/cancel')
    else if (run.approval) await api.post(path+'/approve',{id:run.approval.id,allow})
    if (offline.value) await chooseSession(session.value)
  })
}
function hotkey(e:KeyboardEvent) {
  if (panel.value || importing.value || settings.value || editingTeam.value || createDialog.value?.open) return
  if (e.key==='Escape') narrow()
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase()==='k' && project.value && !busy.value) {
    e.preventDefault()
    openCreate('session')
  }
}
const lastWidth=shallowRef(window.innerWidth)
function resize() {
  const width=window.innerWidth
  if ((width>800)!==(lastWidth.value>800)) nav.value=width>800
  if ((width>1100)!==(lastWidth.value>1100)) detail.value=width>1100
  lastWidth.value=width
}
onMounted(()=>{
  void reload()
  window.addEventListener('keydown',hotkey)
  window.addEventListener('resize',resize)
})
onUnmounted(()=>{
  stream.abort()
  window.removeEventListener('keydown',hotkey)
  window.removeEventListener('resize',resize)
})
</script>

<template>
  <div class="layout" :class="{nav,detail}">
    <button v-if="nav || detail" class="scrim" aria-label="收起面板" @click="narrow"/>
    <aside v-show="nav" class="sidebar">
      <div class="brand">
        <img src="/pilot.svg" width="32" alt="">ResearchPilot
        <button class="icon right" aria-label="收起导航" @click="nav=false"><PanelLeftClose/></button>
      </div>
      <div class="sidebar-body">
        <div class="project">
          <label v-if="project" class="select" :title="project.root">
            <Folder/> <strong class="truncate">{{project.name}}</strong><ChevronsUpDown class="right"/>
            <select aria-label="切换项目" :value="project.id" @change="selectProject" :disabled="busy">
              <option v-for="p in config?.projects" :key="p.id" :value="p.id">{{p.name}}{{p.local?' · '+p.root:''}}</option>
              <option v-if="config?.providers" value="import">导入本地项目…</option>
              <option value="new">＋ 新建项目</option>
            </select>
          </label>
          <button v-else :disabled="busy || !config" @click="openCreate('project')"><FolderPlus/>新建项目</button>
        </div>
        <p v-if="config && !config.providers" role="status" class="muted">本地服务仍为旧版。请重启工作台，启用本地导入和模型设置。</p>
        <button v-else class="secondary import-action" :disabled="!config || busy" @click="importLocal">
          <FolderOpen/>导入本地项目
        </button>
        <button class="primary start" :disabled="busy || !project" @click="openCreate('session')">
          <Plus/>新建会话<kbd class="right">Ctrl K</kbd>
        </button>
        <button class="team-access" aria-label="团队协作" :class="{chosen:isTeam}" :disabled="busy || !config || !project" @click="setupTeam">
          <UsersRound/>团队协作<ChevronRight class="right"/>
        </button>
        <div class="section-label">项目会话</div>
        <nav class="sessions">
          <button v-for="s in sessions" :key="s.id" :disabled="busy" :class="{chosen:s.id===session?.id}"
            :title="s.name" @click="guarded(()=>chooseSession(s))">
            <MessageSquare/><span class="truncate">{{s.name}}</span>
          </button>
          <p v-if="!sessions.length" class="muted">发送任务后将自动创建会话</p>
        </nav>
        <nav class="lower">
          <div class="section-label">管理</div>
          <button v-if="config?.providers?.length" :disabled="busy" @click="configureModel(model)"><Cpu/>模型设置</button>
          <button v-for="p in navigation" :key="p" :disabled="!config || busy || (!project && ['skills','memory'].includes(p))" @click="show(p)">
            <component :is="panels[p].icon"/>{{panels[p].title}}
          </button>
        </nav>
      </div>
      <div class="connection"><i :class="{online:config&&!offline}"/>{{config && !offline ? '本地服务已连接' : busy?'连接中':'连接待检查'}}
        <button class="icon right" aria-label="刷新连接" :disabled="busy" @click="reload"><RefreshCw/></button>
      </div>
    </aside>
    <main>
      <header>
        <button v-if="!nav" class="icon" aria-label="展开导航" @click="nav=true"><Menu/></button>
        <button v-if="project" class="path truncate" :title="project.root" @click="show('state')"><Folder/> <span class="truncate">{{project.name}}</span><small v-if="project.local">本机</small></button>
        <ChevronRight v-if="project" class="muted"/>
        <strong class="truncate">{{session?.name ?? '新会话'}}</strong>
        <button class="icon right" :class="{highlight:detail}" aria-label="切换检查面板" @click="detail=!detail"><PanelRight/></button>
      </header>
      <div ref="conversation" class="conversation">
        <div v-if="!runs.length" class="welcome">
          <img src="/flight.svg" alt="" class="flight">
          <h1>{{isTeam?'让团队一起完成目标':'今天想完成什么任务？'}}</h1>
            <p v-if="isTeam">{{demo?'离线团队演示使用三个模拟角色，共同搭建学习系统。':teamScoring}}</p>
            <p v-else-if="project?.local" class="truncate" :title="project.root">已连接 {{project.root}}</p>
            <p v-else>从工作区文件开始，或直接描述你的目标。</p>
          <button v-if="isTeam" class="secondary team-example" :disabled="busy" @click="fill(demoGoal)">
            <Sparkles/>填入学习系统示例
          </button>
          <div v-else class="shortcuts">
            <button v-for="item in shortcuts" :key="item.title" :aria-label="item.text" :disabled="busy" @click="fill(item.text)">
              <span class="badge"><component :is="item.icon"/></span>
              <ArrowUpRight class="direction"/>
              <strong>{{item.title}}</strong>
              <span>{{item.text}}</span>
            </button>
          </div>
        </div>
        <div v-else class="thread">
          <article v-for="run in runs" :key="run.id">
            <div class="goal">{{run.goal}}</div>
            <div class="row identity"><img src="/pilot.svg" width="26" alt=""><strong>ResearchPilot</strong>
              <span class="muted">{{modes[run.mode]}}</span>
              <span class="result" :class="{success:run.verified,warning:run.approval}">
                <LoaderCircle v-if="active(run)&&!run.approval" class="spinner"/>
                <Check v-if="run.verified"/>{{run.verified ? '验证通过' : statuses[run.status] ?? run.status}}
              </span>
            </div>
            <TeamRun v-if="run.team?.length" :run="run"/>
            <h3 v-if="run.team?.length && run.answer && run.status==='completed'">团队总结</h3>
            <div class="answer" v-if="run.answer">{{run.answer}}</div>
            <details v-if="run.verification" :open="!run.verified">
              <summary>独立验证 · {{run.verification.status}}</summary>
              <pre>{{pretty(run.verification)}}</pre>
            </details>
            <div class="approval" v-if="run.approval">
              <strong>请求授权调用 {{run.approval.name}}</strong>
              <template v-if="run.mode==='team' && run.approval.name==='write_file' && filePreview(run.approval.arguments)">
                <p>写入新文件 {{run.approval.arguments.path}}</p>
                <pre>{{run.approval.arguments.content}}</pre>
              </template>
              <pre v-else>{{pretty(run.approval.arguments)}}</pre>
              <div class="row">
                <button class="secondary" :disabled="busy" @click="control(run,false)">拒绝</button>
                <button class="primary" :disabled="busy" @click="control(run,true)">允许本次</button>
              </div>
            </div>
            <div class="run-footer">
              <button @click="inspect(run.id)">{{run.events.length}} 条事件<ChevronRight/></button>
              <span v-if="!run.verification && !run.verified && !active(run)">未经独立验证</span>
              <button v-if="active(run)" :disabled="busy" @click="control(run)">取消运行</button>
            </div>
          </article>
        </div>
      </div>
      <div class="composer">
        <div v-if="error" class="error row" role="alert">
          <CircleAlert/>{{error}}
          <button class="right" :disabled="busy" @click="reload">重连</button>
          <button aria-label="清除提示" @click="error=''"><X/></button>
        </div>
        <div class="input-box">
          <button v-if="isTeam" class="roster" aria-label="编辑团队成员" :disabled="busy" @click="setupTeam">
            <UsersRound/><strong>{{demo?'离线团队演示':members.length+' 位成员'}}</strong>
            <span class="truncate" :title="demo?'模拟角色':roster.join('、')">{{demo?'模拟角色 · 不调用模型':roster.join('、')}}</span>
            <ChevronDown/>
          </button>
          <textarea ref="input" rows="2" maxlength="8000" v-model="goal" aria-label="任务目标" :disabled="busy"
            :placeholder="isTeam?'描述团队的共同目标和交付要求…':mode==='autonomous'?'每行一个目标，按 Shift + Enter 换行，最多 8 个阶段':'描述你的任务，或输入 /context 查看上下文…'" @keydown="keydown"/>
          <ContextBudget v-if="config && (isTeam ? !demo && !teamIssue : model!=='offline')"
            :config="config" :models="isTeam ? members.map(p=>p.model) : [model]" :team="isTeam"
            :run="runs.at(-1)" :enabled="inspectorEnabled" @inspect="inspectRequest"/>
          <div class="toolbar" :class="{'team-tools':isTeam}">
            <button v-if="!isTeam" class="skill-button" :class="{highlight:skills.length}" :disabled="busy || !project" title="指定技能" aria-label="指定技能" @click="show('skills')">
              <Sparkles/><span v-if="skills.length">{{skills.length}}</span>
            </button>
            <label class="select" :title="modeHelp[mode]">
              <Bot/>{{modes[mode]}}<ChevronDown/>
              <select aria-label="执行模式" :value="mode" @change="selectMode" :disabled="busy">
                <option v-for="(name,id) in modes" :key="id" :value="id">{{name}} · {{modeHelp[id]}}</option>
              </select>
            </label>
            <label v-if="!isTeam" class="select model" :title="chosenModel?.name ?? '模型'">
              <Cpu/><span class="truncate">{{chosenModel?.name ?? model}}</span><ChevronDown/>
              <select aria-label="模型" :value="model" @change="selectModel" :disabled="busy">
                <option v-for="m in config?.models" :key="m.id" :value="m.id">{{m.name}}</option>
                <option v-for="provider in config?.providers?.filter(p=>!p.configured)" :key="provider.id" :value="provider.id">{{provider.name}} · 配置密钥</option>
                <option v-if="config?.providers?.length" value="configure">模型设置…</option>
              </select>
            </label>
            <label v-if="!isTeam" class="select effort" :class="{unavailable:!effortOptions.length}" :title="effortHelp">
              <Gauge/><span class="truncate">推理 · {{effortText}}</span><ChevronDown v-if="effortOptions.length"/>
              <select aria-label="推理强度" v-model="effort" :disabled="busy || !effortOptions.length">
                <option value="">{{effortOptions.length?effortDefault:'不可调'}}{{chosenModel?.reasoning_unverified?' · 兼容档位需服务商支持':''}}</option>
                <option v-for="id in effortOptions" :key="id" :value="id">{{effortLabel(id)}}</option>
              </select>
            </label>
            <label class="select permission" :class="{danger:permission==='full_access'}" title="权限模式">
              <ShieldCheck/>{{permissions[permission]}}<ChevronDown/>
              <select aria-label="权限模式" :value="permission" :disabled="busy" @change="authorize">
                <option v-for="(name,id) in availablePermissions" :key="id" :value="id">{{name}}</option>
              </select>
            </label>
            <button v-if="current" class="stop right" aria-label="停止" :disabled="busy" @click="control(current)"><Square/></button>
            <button v-else-if="config && !project" class="primary right" @click="openCreate('project')">新建项目</button>
            <button v-else class="send right" :disabled="!goal.trim() || busy || offline || !project || (!isTeam && !model) || !!teamIssue" aria-label="发送" @click="send"><ArrowUp/></button>
          </div>
        </div>
        <div class="hint" v-if="isTeam">
          <template v-if="teamIssue">{{teamIssue}}
            <button v-if="demo" class="team-action" @click="fill(demoGoal)">填入示例</button>
            <button v-else class="team-action" @click="setupTeam">编辑成员</button>
          </template>
          <template v-else-if="demo">离线模拟 · {{permission==='read_only'?'仅生成草稿':'新文件逐项确认'}}</template>
          <template v-else>{{teamChoice.team_request_limit ? '全队最多 '+teamChoice.team_request_limit+' 次请求' : '请求不限次数'}} · 成员可接收会话、记忆、项目资料及成果 · 外接 API 分别计费</template>
        </div>
        <div class="hint" v-else-if="cloud">{{cloud.name}} · 发送时将向云端提供会话与项目上下文</div>
        <div class="hint" v-else-if="chosenModel?.external">发送时将向外接 API 提供会话与项目上下文</div>
        <div v-else class="hint">Enter 发送 <span>·</span> Shift + Enter 换行</div>
      </div>
    </main>
    <Inspector ref="inspector" v-show="detail" v-model:trace="trace" :enabled="inspectorEnabled" :run="inspected" :state="state"
      :model="!inspected && isTeam ? (demo?'离线团队演示':members.length+' 位成员') : modelName ?? model" :effort="inspectedEffort" :mode="mode" :permission="permission" :has-project="!!project"
      @hide="detail=false" @show="show" @refresh="guarded(refreshState)"/>
    <Management v-if="panel && config" :panel="panel" :api="api" :config="config" :project="project" :session="session"
      :reload="bootstrap" v-model:skills="skills" @close="panel=undefined" @example="text=>{panel=undefined; nextTick(()=>fill(text))}"/>
    <LocalProject v-if="importing" :api="api" @close="importing=false" @imported="useProject"/>
    <TeamSetup v-if="editingTeam && config" ref="teamSetup" :config="config" :selected="members" :request-limit="teamChoice.team_request_limit??undefined" @close="editingTeam=false"
      @use="useTeam" @configure="configureModel($event || 'configure')"/>
    <ModelSettings v-if="settings && config?.providers?.length" :selected="settings" :providers="config.providers"
      :api="api" :reload="bootstrap" :tuning="editingTeam && settings!=='configure'"
      @budget-saved="budgetSaved" @close="settings=undefined" @used="configured"/>
    <dialog ref="createDialog" class="create">
      <form @submit.prevent="create">
        <h2>{{creating==='project'?'新建项目':'新建会话'}}</h2>
        <input placeholder="输入名称" aria-label="名称" v-model="newName" autofocus required maxlength="80">
        <div class="row">
          <button type="button" class="secondary right" @click="createDialog?.close()">取消</button>
          <button class="primary" :disabled="busy || !newName.trim()">创建</button>
        </div>
      </form>
    </dialog>
  </div>
</template>
