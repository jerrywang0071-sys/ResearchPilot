<script setup lang="ts">
import { computed, ref } from 'vue'
import { Copy, Download, FileText, UsersRound } from 'lucide-vue-next'
import type { Artifact, Run, TeamMember } from './client'
import { demoTeam, effortLabel, phaseLabels } from './labels'
import TeamScores from './TeamScores.vue'

const props=defineProps<{run:Run}>()
const notices=ref<Record<number,string>>({})
const simulated=computed(()=>demoTeam.includes(props.run.team?.[0]?.model??''))
const calls=computed(()=>props.run.model_calls ?? props.run.team?.reduce((total,m)=>total+m.calls,0))
const decisions={agree:'同意',counter:'另提方案',clarify:'补充说明'}
const fileStates:Record<string,string>={
  draft:'草稿', saved:'已写入', denied:'已拒绝', conflict:'文件冲突', failed:'写入失败', read_only:'只读草稿'
}
function remarks(m:TeamMember) {
  return [
    ['专长提示',m.specialty],['自荐',m.strength],['提案',m.proposal],['认领依据',m.bid],
    ['初稿',m.first_output],['交叉审查',m.review],['修订',m.revision],['阶段成果',m.output]
  ].filter((row):row is [string,string]=>!!row[1])
}
function memberError(m:TeamMember) {
  if (m.status!=='failed' || m.error!=='返回的结构不完整或格式不符合阶段要求。') return m.error
  const invalidSpeech=props.run.events?.some(({kind,data})=>
    kind==='team.member_failed' && data!==null && typeof data==='object'
    && 'member' in data && data.member===m.name
    && 'phase' in data && data.phase==='discussing'
    && 'error' in data && data.error==='JSONDecodeError'
  )
  return invalidSpeech ? '协商分工时未能解析该成员的 JSON 发言。' : m.error
}
function author(id:string) {
  return props.run.team?.find(p=>p.model===id)?.name??id
}
function speaker(id:string) {
  return (props.run.team?.findIndex(p=>p.model===id)??-1)+1
}
async function copy(file:Artifact,index:number) {
  try {
    await navigator.clipboard.writeText(file.content)
    notices.value[index]='已复制'
  } catch {
    notices.value[index]='浏览器未允许复制，请手动选取文本。'
  }
}
function download(file:Artifact) {
  const url=URL.createObjectURL(new Blob([file.content],{type:'text/plain;charset=utf-8'}))
  const anchor=document.createElement('a')
  anchor.href=url
  const name=file.path.split(/[\\/]/).at(-1) || 'draft'
  anchor.download=name.endsWith('.txt')?name:name+'.txt'
  anchor.click()
  setTimeout(()=>URL.revokeObjectURL(url),1000)
}
</script>

<template>
  <section class="team-run" aria-label="团队进度">
    <div class="row wrap heading">
      <UsersRound/><strong>{{simulated?'离线团队演示':'协作成员'}} · {{run.team?.length}}</strong>
      <small v-if="simulated">模拟角色</small>
      <small v-else-if="run.team_budget!==undefined">累计请求 {{calls}} 次 · {{run.team_budget===null?'不限次数':'上限 '+run.team_budget+' 次'}}</small>
      <span class="right" role="status">{{phaseLabels[run.phase??'']??run.phase}}</span>
    </div>
    <section v-if="run.continuation_goal" class="continuation">
      <div class="row wrap"><strong>续接目标</strong><small>本次按原目标重新分工</small></div>
      <p>{{run.continuation_goal}}</p>
    </section>
    <details v-if="run.contract || run.work_packages?.length" class="contract">
      <summary>共享约定与任务清单</summary>
      <p>{{run.contract}}</p>
      <p v-for="task in run.work_packages" :key="task.id"><strong>{{task.id}} · {{task.title}}</strong>　{{task.detail}}</p>
    </details>
    <details open v-if="run.discussion?.length" class="discussion">
      <summary>成员讨论 · {{run.discussion.length}} 条发言</summary>
      <div v-for="(line,i) in run.discussion" :key="i" class="speech">
        <span :data-speaker="speaker(line.model)" class="number">{{speaker(line.model) || '·'}}</span>
        <div>
          <div class="row wrap">
            <strong>{{line.name}}</strong>
            <small>→ {{line.to_name}}</small>
            <small class="tag">{{line.decision?decisions[line.decision]:line.kind==='question'?'提议':'回应'}}</small>
          </div>
          <p>{{line.text}}</p>
        </div>
      </div>
    </details>
    <section v-if="run.resolution" class="resolution"><strong>分工结论</strong><p>{{run.resolution}}</p></section>
    <section v-for="(person,i) in run.team" :key="person.model" class="member">
      <div class="row wrap">
        <span class="number" :data-speaker="i+1">{{i+1}}</span>
        <strong>{{person.name}}</strong>
        <small v-if="i===0">协调者</small>
        <small class="right" :class="{green:person.status==='completed',failure:person.status==='failed'}">
          {{phaseLabels[person.status]??person.status}}
        </small>
      </div>
      <div class="body">
        <small v-if="!simulated">{{person.calls}} 次请求 · {{person.reasoning_effort?effortLabel(person.reasoning_effort):'默认设置'}}</small>
        <p v-if="person.task" class="task"><small v-if="person.task_id">{{person.task_id}}　</small>{{person.task}}</p>
        <TeamScores :member="person" :tasks="run.work_packages"/>
        <p v-if="person.proposal_notice" role="status" class="warning">{{person.proposal_notice}}</p>
        <p v-if="person.peer_notice" role="status" class="warning">{{person.peer_notice}}</p>
        <p v-if="person.score_notice" role="status" class="warning">{{person.score_notice}}</p>
        <p v-if="person.discussion_notice" role="status" class="warning">{{person.discussion_notice}}</p>
        <p v-if="person.read_notice" role="status" class="warning">{{person.read_notice}}</p>
        <p v-if="person.delivery_notice" role="status" class="warning">{{person.delivery_notice}}</p>
        <p v-if="person.error" class="failure">{{memberError(person)}}</p>
        <template v-if="remarks(person).length">
          <p class="snippet">{{remarks(person).at(-1)?.[1]}}</p>
          <details class="remarks">
            <summary>查看发言与分工</summary>
            <div v-for="[title,text] in remarks(person)" :key="title" class="message">
              <strong>{{title}}</strong><p>{{text}}</p>
            </div>
          </details>
        </template>
      </div>
    </section>
    <section v-if="run.artifacts?.length" class="files">
      <h3><FileText/>交付文件 · {{run.artifacts.length}}</h3>
      <details v-for="(file,i) in run.artifacts" :key="file.path+'-'+i">
        <summary>{{file.path}}　<small :class="{green:file.status==='saved',failure:['denied','conflict','failed'].includes(file.status)}">{{fileStates[file.status]??file.status}}</small></summary>
        <div class="row wrap">
          <small>{{author(file.model)}}</small>
          <button class="link" @click="copy(file,i)"><Copy/>复制内容</button>
          <button class="link" @click="download(file)"><Download/>下载纯文本</button>
          <small role="status">{{notices[i]}}</small>
        </div>
        <pre>{{file.content}}</pre>
      </details>
    </section>
  </section>
</template>

<style scoped>
.team-run { overflow-wrap:anywhere; margin-bottom:16px; border:1px solid var(--line); border-radius:14px; overflow:hidden }
.heading { padding:12px 16px; background:var(--panel); color:var(--accent-dark) }
.heading span { font-size:13px }
.member,.files,.contract,.discussion,.resolution,.continuation { border-top:1px solid var(--line); padding:15px 16px; margin:0 }
.continuation p { max-height:8.5em; overflow:auto }
.speech { display:grid; grid-template-columns:auto minmax(0,1fr); gap:9px; margin-top:15px; font-size:13px }
.speech .row { gap:6px }
.speech p { background:var(--panel); padding:9px 12px; width:fit-content; border-radius:3px 12px 12px }
.tag { background:var(--tint); color:var(--accent-dark); padding:2px 6px; border-radius:5px }
.resolution { background:#f4f6ff; color:var(--accent-dark) }
.number { display:grid; place-items:center; width:24px; height:24px; border-radius:50%; color:var(--accent-dark); background:var(--tint); font-size:12px; font-weight:600 }
.number[data-speaker="2"] { color:#007454; background:#def6ed }
.number[data-speaker="3"] { color:#9b5317; background:#fff1da }
.number[data-speaker="4"] { color:#3657b7; background:#e3f3ff }
.number[data-speaker="5"] { color:#84358d; background:#f6e6f9 }
.body { padding-left:33px; margin-top:5px }
p { white-space:pre-wrap; margin-top:6px; line-height:1.7; font-size:13px; color:var(--text) }
.task { color:#252b4c; font-weight:550; font-size:14px }
.snippet { display:-webkit-box; overflow:hidden; -webkit-line-clamp:3; -webkit-box-orient:vertical }
.body:has(.remarks[open]) .snippet { display:none }
.body details { border:none; padding:0; margin-top:7px }
.body summary,.contract summary { color:var(--accent-dark); font-size:13px }
.message { margin-top:12px; padding-left:12px; border-left:2px solid #d9dafc; font-size:13px }
.files .link { margin-top:0 }
.files .row { margin-top:7px }
p.warning { width:fit-content; padding:4px 8px; border-radius:6px; color:#844708 }
.failure { color:#b54433 }
@media(max-width:540px){
  .member,.files,.heading,.contract,.discussion,.resolution,.continuation { padding:11px 12px }
  .body { padding-left:0 }
}
</style>
