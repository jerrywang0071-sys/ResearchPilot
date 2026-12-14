// @vitest-environment jsdom
import { createApp } from 'vue'
import { afterEach, expect, test } from 'vitest'
import TeamRun from '../src/TeamRun.vue'
import type { Run, TeamMember } from '../src/client'

let app:ReturnType<typeof createApp>
const legacyError='返回的结构不完整或格式不符合阶段要求。'
const member={model:'deepseek',name:'DeepSeek · deepseek-flash',calls:3,status:'failed',error:legacyError}
const failure={member:member.name,phase:'discussing',error:'JSONDecodeError'}
function render(person:TeamMember, events:Run['events']=[], options:Partial<Pick<Run,'goal'|'continuation_goal'|'model_calls'|'team_budget'|'work_packages'>>={}, others:TeamMember[]=[]) {
  const run:Run={
    id:'run', session_id:'s', created_at:'', status:person.status, mode:'team', model:'offline',
    goal:'学习系统', ...options, answer:'', permission:'standard', verified:false, approval:null,
    snapshots:[], events, discussion:[], phase:person.status,
    team:[{model:'gpt',name:'GPT',calls:4,status:person.status==='failed'?'cancelled':'completed'},person,...others]
  }
  app=createApp(TeamRun,{run})
  app.mount(document.body.appendChild(document.createElement('div')))
  return document.querySelectorAll<HTMLElement>('.member')
}
afterEach(()=>{
  app.unmount()
  document.body.replaceChildren()
})

test('全队累计请求以运行记录为准，显示实际设置的上限',()=>{
  render(member,[],{model_calls:8,team_budget:250})
  expect(document.body.textContent).toContain('累计请求 8 次 · 上限 250 次')
})

test('明确不限次数时显示累计请求，缺少总数时按成员求和',()=>{
  render(member,[],{team_budget:null})
  expect(document.body.textContent).toContain('累计请求 7 次 · 不限次数')
})

test('续接时显示完整原目标和重新分工说明，目标中的 HTML 保留为文本',()=>{
  const original='实现学习系统\n<img src="example"> '+'x'.repeat(2000)
  render(member,[],{goal:'继续',continuation_goal:original})
  const note=document.querySelector('.continuation')
  expect(note?.textContent).toContain('续接目标')
  expect(note?.textContent).toContain('重新分工')
  expect(note?.querySelector('p')?.textContent).toBe(original)
  expect(note?.querySelector('img')).toBeNull()
})

test('只凭“继续”两个字不显示续接目标',()=>{
  render(member,[],{goal:'继续'})
  expect(document.body.textContent).not.toContain('续接目标')
})

const assigned={model:'deepseek',name:'DeepSeek',calls:7,status:'completed',task_id:'t2',task:'设计界面'}
const peer={model:'gpt',name:'GPT',scores:{t1:20,t2:75},reason:'擅长设计 <img src="example">'}

test('他评阶段显示进度和已收到的评价，尚未分工时不显示分工结论',()=>{
  const [,owner]=render({...assigned,status:'peer_scoring',task_id:undefined,task:undefined,peer_reviews:[peer]})
  expect(document.querySelector('.heading [role=status]')?.textContent).toBe('独立他评')
  expect(owner.textContent).toContain('独立他评')
  expect(owner.querySelector('summary')?.textContent).toContain('收到 1 份他评')
  expect(owner.querySelector('summary')?.textContent).not.toContain('综合分')
})

test('展示所分任务的实际综合分，展开按任务核对均分、自评变化及每位同伴的原分和理由',()=>{
  const third={model:'local',name:'本地模型',calls:7,status:'completed'}
  const reviews=[{...peer,scores:{t3:50,...peer.scores}},{model:third.model,name:third.name,scores:{t1:40,t2:80,t3:40},reason:'熟悉前端'}]
  const [other,owner]=render({...assigned,initial_scores:{t3:40,t1:60,t2:100},scores:{t1:60,t2:90,t3:40},
    peer_weight:70,peer_scores:{t1:30,t2:77.5,t3:45},combined_scores:{t1:39,t2:81.25,t3:43.5},peer_reviews:reviews,output:'已交付'},
    [],{work_packages:[{id:'t1',title:'课程',detail:''},{id:'t2',title:'界面',detail:''},{id:'t3',title:'测试',detail:''}]},[third])
  const detail=owner.querySelector<HTMLDetailsElement>('.scores')!
  expect(detail.open).toBe(false)
  const summary=detail.querySelector('summary')!
  for(const text of ['t2 综合分 81.25','他评 70%','自评 30%']) expect(summary.textContent).toContain(text)
  summary.click()
  expect(detail.open).toBe(true)
  const rows=Array.from(detail.querySelectorAll('tr'),tr=>Array.from(tr.cells,c=>c.textContent?.trim()))
  expect(rows).toEqual([['任务','他评均分','自评','综合分'],['t1 · 课程','30','60','39'],
    ['t2 · 界面','77.5','100 → 90','81.25'],['t3 · 测试','45','40','43.5']])
  const votes=detail.querySelectorAll('.review')
  expect(votes.length).toBe(2)
  for(const text of ['GPT','t1 · 20','t2 · 75',peer.reason]) expect(votes[0].textContent).toContain(text)
  for(const text of [third.name,'t1 · 40','t2 · 80',reviews[1].reason]) expect(votes[1].textContent).toContain(text)
  expect(detail.querySelector('img')).toBeNull()
  expect(other.textContent).not.toContain(peer.reason)
  expect(owner.querySelector('.snippet')?.textContent).toBe('已交付')
})

test.each([
  {peer_weight:0,scores:{t2:0},combined_scores:{t2:0},source:'仅用自评',value:0},
  {peer_weight:100,peer_reviews:[peer],peer_scores:{t2:75},combined_scores:{t2:75},source:'仅用他评',value:75}
])('只有一种有效分时不补造另一项，并分别显示发出他评和自评的提示 $source',({source,value,...data})=>{
  const peer_notice='给同伴的他评格式异常。'
  const score_notice='自评格式异常。'
  const [other,owner]=render({...assigned,...data,peer_notice,score_notice})
  const summary=owner.querySelector('.scores summary')?.textContent
  expect(summary).toContain(source)
  expect(summary).toContain('综合分 '+value)
  expect(summary).not.toContain('70%')
  expect(owner.querySelector('tbody')?.textContent).toContain('—')
  expect(Array.from(owner.querySelectorAll('[role=status]'),node=>node.textContent)).toEqual([peer_notice,score_notice])
  expect(other.textContent).not.toContain(peer_notice)
  expect(owner.querySelector('.failure')).toBeNull()
})

test('旧自评记录保留初评和协商结果，不追加他评或综合分',()=>{
  const [,owner]=render({...assigned,scores:{t2:65},initial_scores:{t2:45}})
  expect(owner.textContent).toContain('45 → 65')
  expect(owner.textContent).toContain('自评')
  expect(owner.textContent).not.toMatch(/他评|综合分/)
})

test('自荐异常和讨论提示在对应成员下独立显示，不补写自荐或误报失败',()=>{
  const proposal_notice='自荐格式异常，已跳过。'
  const discussion_notice='提议格式异常，已跳过。'
  const [other,owner]=render({...member,status:'completed',error:undefined,proposal_notice,discussion_notice})
  expect(Array.from(owner.querySelectorAll('[role="status"]'),n=>n.textContent)).toEqual([proposal_notice,discussion_notice])
  expect(owner.querySelector('.message,.failure')).toBeNull()
  expect(other.textContent).not.toContain(proposal_notice)
})

test('跳过无效发言的提示只属于对应成员，不计为失败或真实发言',()=>{
  const notice='已跳过格式异常的提议。'
  const [other,owner]=render({...member,status:'completed',error:undefined,discussion_notice:notice})
  expect(owner.querySelector('[role="status"]')?.textContent).toBe(notice)
  expect(owner.textContent).toContain('已完成')
  expect(owner.querySelector('.failure')).toBeNull()
  expect(other.textContent).not.toContain(notice)
  expect(document.querySelector('.discussion')).toBeNull()
})

test('交付重试与讨论提示可同时出现，只在对应成员下显示，保留失败原因',()=>{
  const discussion_notice='已跳过格式异常的提议。'
  const delivery_notice='本机已重试交付。'
  const [other,owner]=render({...member,model:'anthropic',name:'Qwen',discussion_notice,delivery_notice})
  expect(Array.from(owner.querySelectorAll('[role="status"]'),node=>node.textContent)).toEqual([discussion_notice,delivery_notice])
  expect(other.textContent).not.toContain(delivery_notice)
  expect(owner.querySelector('p.failure')?.textContent).toBe(legacyError)
})

test('读取预算提示仅属于对应成员，完成时也能单独显示',()=>{
  const read_notice='读取次数已用完，已根据现有资料交付。'
  const [other,owner]=render({...member,status:'completed',error:undefined,read_notice})
  expect(owner.querySelector('[role="status"]')?.textContent).toBe(read_notice)
  expect(owner.querySelector('.failure')).toBeNull()
  expect(other.textContent).not.toContain(read_notice)
})

test('读取预算提示与交付重试提示分别显示，保留原失败原因',()=>{
  const read_notice='读取次数已用完。'
  const delivery_notice='本机已重试交付。'
  const [,owner]=render({...member,read_notice,delivery_notice})
  const notices=Array.from(owner.querySelectorAll('[role="status"]'),node=>node.textContent)
  expect(notices).toContain(read_notice)
  expect(notices).toContain(delivery_notice)
  expect(owner.querySelector('p.failure')?.textContent).toBe(legacyError)
})

test('旧记录通过失败事件定位协商分工 JSON 解析错误，保留失败和取消状态',()=>{
  const [other,owner]=render(member,[{seq:31,kind:'team.member_failed',data:failure}])
  expect(document.body.textContent).not.toContain('累计请求')
  expect(owner.querySelector('[role="status"]')).toBeNull()
  expect(owner.querySelector('p.failure')?.textContent).toContain('协商分工时未能解析该成员的 JSON 发言')
  expect(owner.textContent).toContain('执行失败')
  expect(other.textContent).toContain('已取消')
  expect(other.textContent).not.toContain('JSON')
  expect(member.error).toBe(legacyError)
})

test.each([
  {...failure,phase:'working'}, {...failure,member:'GPT'}, {...failure,error:'ValidationError'}, null
])('其他成员、阶段、错误或不完整事件仍显示原错误 %j',data=>{
  const [,owner]=render(member,[{seq:31,kind:'team.member_failed',data}])
  expect(owner.querySelector('p.failure')?.textContent).toBe(legacyError)
})

test('跳过提议后在其他阶段失败，提示和实际失败原因分别显示',()=>{
  const error='草稿使用了不允许的路径。'
  const discussion_notice='提议格式异常，已跳过。'
  const [,owner]=render({...member,error,discussion_notice})
  expect(owner.querySelector('[role="status"]')?.textContent).toBe(discussion_notice)
  expect(owner.querySelector('p.failure')?.textContent).toBe(error)
})
