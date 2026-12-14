<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Activity, ChartNoAxesCombined, ChevronRight, File, FileSpreadsheet, FolderOpen, Layers, ListTree, RefreshCw, SlidersHorizontal, X } from 'lucide-vue-next'
import { sum, type State, type Run } from './client'
import { modes, permissions, pretty, phaseLabels, effortLabel, type Panel } from './labels'

const props=defineProps<{
  run?:Run; enabled:boolean; state?:State; model:string; effort:string; mode:string; permission:string; hasProject:boolean
}>()
const trace=defineModel<boolean>('trace',{required:true})
defineEmits<{hide:[]; refresh:[]; show:[page:Panel]}>()
const rounds=computed(()=>props.enabled ? props.run?.snapshots ?? [] : [])
const index=ref(0)
const limitedIndex=computed(()=>{
  // Older runs recorded the failure only on the member. Its last request
  // can precede snapshots of teammates cancelled by the same failure.
  const legacy=props.run?.status==='failed' && props.run.team?.find(m=>
    m.status==='failed' && m.error==='达到输出上限，请缩小任务或降低推理强度。')
  let fallback=-1
  for(let i=rounds.value.length-1;i>=0;i--) {
    const s=rounds.value[i]
    if(s.output_limited) return i
    if(fallback===-1 && legacy && s.member===legacy.name) fallback=i
  }
  return rounds.value[fallback]?.output_limited==null ? fallback : -1
})
watch([()=>props.run?.id,()=>rounds.value.length,limitedIndex],()=>{
  index.value=limitedIndex.value>=0 ? limitedIndex.value : Math.max(0,rounds.value.length-1)
},{immediate:true})
const snapshot=computed(()=>rounds.value[index.value])
const requestSection=ref<HTMLElement>()
function showRequest(n:number) {
  if(!rounds.value[n]) return
  index.value=n
  requestSection.value?.scrollIntoView?.({block:'start'})
}
defineExpose({showRequest})
const cached=computed(()=>sum(rounds.value.map(r=>r.cached_tokens)))
const format=new Intl.NumberFormat('zh-CN')
const percent=new Intl.NumberFormat('zh-CN',{style:'percent',maximumFractionDigits:2})
const occupancy=computed(()=>{
  const s=snapshot.value
  const input=s?.input_tokens ?? s?.estimated_tokens
  if(!s?.budget || input==null) return null
  const ratio=input/s.budget
  const amount=ratio>0 && ratio<0.0001 ? '<0.01%' : percent.format(ratio)
  return {ratio,amount,label:s.input_tokens==null?'估算输入占窗口':'实际输入占窗口'}
})
function tokens(value?:number|null) {
  if(value==null) return '未知'
  return (value>=10000?format.format(value):value)+' tokens'
}
const compression=computed(()=>{
  const s=snapshot.value
  if(s?.removed_groups) return '已压缩 '+s.removed_groups+' 组历史'
  if(s?.compressed || s?.compression_notes?.length) return '已压缩'
  return s?.compressed===false?'未压缩':'未知'
})
const search=ref('')
const events=computed(()=>(props.run?.events ?? []).filter(e=>
  !search.value || JSON.stringify(e).toLowerCase().includes(search.value.toLowerCase())))
</script>
<template>
  <aside class="inspector">
    <header>
      <button :class="{active:!trace}" @click="trace=false"><Layers/>上下文</button>
      <button :class="{active:trace}" @click="trace=true"><Activity/>运行轨迹</button>
      <button class="icon right" aria-label="收起检查面板" @click="$emit('hide')"><X/></button>
    </header>
    <div class="content">
      <template v-if="trace">
        <section>
          <h3><ListTree/>事件记录 <small class="right">{{events.length}} 条</small></h3>
          <input type="search" placeholder="搜索事件、文件或命令" aria-label="搜索事件" v-model="search">
          <p class="muted" v-if="!events.length">{{search?'未找到匹配事件':'运行任务后，在此查看工具调用和执行过程。'}}</p>
          <details v-for="event in events" :key="event.seq" class="event">
            <summary>#{{event.seq}}　{{event.kind}} <small v-if="event.elapsed_ms!=null">+{{event.elapsed_ms}} ms</small></summary>
            <pre>{{pretty(event.data)}}</pre>
          </details>
        </section>
      </template>
      <template v-else>
        <section>
          <h3><SlidersHorizontal/>{{run?'运行配置':'当前配置'}}</h3>
          <dl>
            <template v-if="(run?.mode??mode)==='team'">
              <dt>团队</dt><dd>{{run?.team?.length ? run.team.length+' 位成员':model}}</dd>
              <template v-for="(m,i) in run?.team" :key="m.model">
                <dt>{{i===0?'协调者':'成员 '+(i+1)}}</dt>
                <dd>{{m.name}}<small v-if="m.reasoning_effort"> · {{effortLabel(m.reasoning_effort)}}</small></dd>
              </template>
            </template>
            <template v-else>
              <dt>模型</dt><dd>{{model}}</dd>
              <dt>推理强度</dt><dd>{{effort}}</dd>
            </template>
            <dt>执行模式</dt><dd>{{modes[run?.mode ?? mode]}}</dd>
            <dt>权限模式</dt><dd>{{permissions[run?.permission ?? permission]}}</dd>
          </dl>
        </section>
        <section v-if="!enabled">
          <p>上下文检查插件已停用。</p>
          <button class="secondary" @click="$emit('show','plugins')">管理插件</button>
        </section>
        <section ref="requestSection" v-else-if="snapshot">
          <h3><Layers/>请求快照 <small class="right">第 {{index+1}} / {{rounds.length}} 轮</small></h3>
          <div class="rounds">
            <button v-for="(_,n) in rounds" :key="n" :class="{highlight:index===n,limited:n===limitedIndex}"
              :title="n===limitedIndex?'输出截断':undefined" :aria-pressed="index===n" @click="index=n">{{n+1}}</button>
          </div>
          <p v-if="index===limitedIndex" class="limit-note">本次输出达到上限。压缩输入不会提高输出上限，可在模型设置中调高上限或拆分任务。</p>
          <div v-if="occupancy" class="occupancy">
            <div class="row">{{occupancy.label}}<span class="right">{{occupancy.amount}}</span></div>
            <progress :aria-label="occupancy.label" :value="occupancy.ratio" max="1"/>
          </div>
          <dl class="usage">
            <template v-if="snapshot.member"><dt>成员</dt><dd>{{snapshot.member}}</dd></template>
            <template v-if="snapshot.phase"><dt>协作阶段</dt><dd>{{phaseLabels[snapshot.phase]??snapshot.phase}}</dd></template>
            <dt>上下文窗口</dt><dd>{{tokens(snapshot.budget)}}</dd>
            <dt>单次输出上限</dt><dd :class="{truncated:index===limitedIndex}">{{tokens(snapshot.reserved)}}</dd>
            <dt>实际输入</dt><dd>{{tokens(snapshot.input_tokens)}}</dd>
            <dt>实际输出</dt><dd>{{tokens(snapshot.output_tokens)}}</dd>
            <dt>自动压缩</dt><dd>{{compression}}</dd>
            <template v-if="snapshot.compressed && snapshot.before_tokens!=null">
              <dt>压缩前估算</dt><dd>{{tokens(snapshot.before_tokens)}}</dd>
            </template>
            <dt>输入估算</dt><dd>{{tokens(snapshot.estimated_tokens)}}</dd>
            <dt>其中工具估算</dt><dd>{{tokens(snapshot.tool_tokens_estimate)}}</dd>
            <dt>敏感内容</dt><dd>{{snapshot.redacted == null ? '未知' : snapshot.redacted ? '已脱敏' : '未标记'}}</dd>
            <dt>请求耗时</dt><dd>{{snapshot.duration_ms == null ? '未知' : snapshot.duration_ms+' ms'}}</dd>
          </dl>
          <ul v-if="snapshot.compression_notes?.length" class="notes">
            <li v-for="(note,n) in snapshot.compression_notes" :key="n">{{note}}</li>
          </ul>
          <details>
            <summary>请求消息 · {{snapshot.messages.length}}</summary>
            <details v-for="(msg,n) in snapshot.messages" :key="n">
              <summary>#{{n+1}} {{msg.role}}</summary><pre>{{pretty(msg)}}</pre>
            </details>
          </details>
          <details><summary>工具定义 · {{snapshot.tools.length}}</summary><pre>{{pretty(snapshot.tools)}}</pre></details>
        </section>
        <section v-if="hasProject">
          <h3><FolderOpen/>工作区文件 <small v-if="state">{{state.files.length}}</small>
            <button class="icon right" aria-label="刷新工作区" @click="$emit('refresh')"><RefreshCw/></button>
          </h3>
          <button v-for="file in state?.files.slice(0,5)" :key="file" class="file" @click="$emit('show','state')">
            <FileSpreadsheet v-if="file.endsWith('.csv')" class="green"/><File v-else/>{{file}}
          </button>
          <p v-if="state&&!state.files.length" class="muted">工作区暂无文件</p>
          <button class="link" @click="$emit('show','state')">查看项目状态<ChevronRight/></button>
        </section>
        <section v-if="enabled">
          <h3><ChartNoAxesCombined/>任务累计用量 <small class="right" v-if="rounds.length">{{rounds.length}} 次请求</small></h3>
          <dl v-if="rounds.length" class="usage">
            <dt>累计输入</dt><dd>{{tokens(sum(rounds.map(r=>r.input_tokens)))}}</dd>
            <dt>累计输出</dt><dd>{{tokens(sum(rounds.map(r=>r.output_tokens)))}}</dd>
            <dt>缓存命中</dt><dd>{{tokens(cached)}}</dd>
            <dt>成本</dt><dd>{{sum(rounds.map(r=>r.cost)) ?? '未知'}}</dd>
          </dl>
          <p class="muted" v-else>运行后可查看请求快照和 Token 用量。</p>
          <button class="link" @click="$emit('show','stats')">跨会话统计<ChevronRight/></button>
        </section>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.usage { row-gap:9px; font-variant-numeric:tabular-nums }
.occupancy { margin-bottom:12px; color:var(--text); font-size:12px }
progress { width:100%; height:9px; accent-color:var(--accent) }
.limit-note,.notes { font-size:12px; line-height:1.65; border-radius:9px; overflow-wrap:anywhere }
.limit-note { color:#954316; background:#fff2e7; padding:10px 12px; margin-bottom:12px }
.rounds .limited { border-color:#cc682b; border-bottom-width:3px }
.truncated { color:#a64318; font-weight:600 }
.notes { margin:12px 0 0; padding:9px 12px 9px 26px; background:var(--tint); color:var(--text) }
</style>
