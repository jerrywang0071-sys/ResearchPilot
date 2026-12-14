<script setup lang="ts">
import { computed } from 'vue'
import type { Run, TeamMember } from './client'

const props=defineProps<{member:TeamMember;tasks?:Run['work_packages']}>()
const reviews=computed(()=>props.member.peer_reviews??[])
const selected=computed(()=>{
  const m=props.member
  return m.task_id ? m.combined_scores?.[m.task_id] : undefined
})
const rows=computed(()=>{
  const m=props.member
  // Keep historic and in-progress records readable without inferring any scores.
  const ids=Object.keys({...m.initial_scores,...m.scores,...m.peer_scores,...m.combined_scores})
  return ids.sort().map(id=>{
    const title=props.tasks?.find(t=>t.id===id)?.title
    const initial=m.initial_scores?.[id], score=m.scores?.[id]
    const changed=initial!=null && score!=null && initial!==score
    return {
      id, task:title ? id+' · '+title : id, changed,
      self:changed ? initial+' → '+score : score??initial??'—',
      peer:m.peer_scores?.[id]??'—', combined:m.combined_scores?.[id]??'—'
    }
  })
})
</script>

<template>
  <details v-if="rows.length || reviews.length" class="scores">
    <summary>
      <template v-if="selected!=null">
        <strong>{{member.task_id}} 综合分 {{selected}}</strong>
        <template v-if="member.peer_weight===100"> · 仅用他评</template>
        <template v-else-if="member.peer_weight===0"> · 仅用自评</template>
        <template v-else-if="member.peer_weight!=null"> · 他评 {{member.peer_weight}}% · 自评 {{100-member.peer_weight}}%</template>
      </template>
      <template v-else-if="reviews.length">收到 {{reviews.length}} 份他评</template>
      <template v-else>自评匹配度</template>
    </summary>
    <table v-if="rows.length" :aria-label="member.name+' 的分工评分'">
      <thead>
        <tr>
          <th scope="col">任务</th>
          <th v-if="member.peer_scores || member.combined_scores" scope="col">他评均分</th>
          <th scope="col">自评</th>
          <th v-if="member.combined_scores" scope="col">综合分</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.id" :class="{assigned:row.id===member.task_id}">
          <th scope="row">{{row.task}}</th>
          <td v-if="member.peer_scores || member.combined_scores">{{row.peer}}</td>
          <td>{{row.self}}</td>
          <td v-if="member.combined_scores"><strong>{{row.combined}}</strong></td>
        </tr>
      </tbody>
    </table>
    <small v-if="rows.some(row=>row.changed)">自评变化为初评 → 协商后</small>
    <small v-if="selected!=null && reviews.length">收到 {{reviews.length}} 份他评</small>
    <div v-for="review in reviews" :key="review.model" class="review">
      <div class="row wrap">
        <strong>{{review.name}}</strong>
        <span v-for="id in Object.keys(review.scores).sort()" :key="id">{{id}} · {{review.scores[id]}}</span>
      </div>
      <p>{{review.reason}}</p>
    </div>
  </details>
</template>

<style scoped>
.scores { font-size:13px; font-variant-numeric:tabular-nums; color:var(--text) }
summary { color:var(--accent-dark) }
table,.review { margin-top:9px }
th,td { text-align:right; padding:6px; white-space:normal }
th:first-child { text-align:left; width:40% }
tbody th { background:none; color:inherit }
.assigned { background:var(--tint); color:var(--accent-dark) }
small { display:block; margin-top:5px }
.review .row { gap:3px 12px }
.review p { margin-top:3px; white-space:pre-wrap }
@media(max-width:540px) {
  table { font-size:12px }
  th,td { padding:5px 3px }
  th:first-child { width:32% }
}
</style>
