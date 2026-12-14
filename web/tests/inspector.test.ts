// @vitest-environment jsdom
import { createApp, h, nextTick, reactive } from 'vue'
import { afterEach, expect, test } from 'vitest'
import Inspector from '../src/Inspector.vue'
import type { Run, Snapshot } from '../src/client'

let app:ReturnType<typeof createApp>
const request=(changes:Partial<Snapshot>={}):Snapshot=>({
  messages:[], tools:[], estimated_tokens:3975, budget:1000000, reserved:16384,
  input_tokens:3910, output_tokens:14003, duration_ms:5600, compressed:false, ...changes
})
function render(snapshots:Snapshot[], changes:Partial<Run>={}) {
  const run=reactive<Run>({
    id:'run', session_id:'s', created_at:'', status:'completed', mode:'team', model:'offline',
    goal:'学习系统', answer:'', permission:'standard', verified:false, approval:null,
    snapshots, events:[], ...changes
  })
  app=createApp({render:()=>h(Inspector,{
    run, trace:false, enabled:true, mode:run.mode, permission:run.permission,
    model:run.model, effort:'默认', hasProject:false
  })})
  app.mount(document.body.appendChild(document.createElement('div')))
  return run
}
afterEach(()=>{
  app.unmount()
  document.body.replaceChildren()
})

function value(label:string) {
  return [...document.querySelectorAll('dt')].find(d=>d.textContent===label)?.nextElementSibling?.textContent
}

test('每轮输入与输出独立于上下文窗口及任务累计，零值保留',()=>{
  render([request({input_tokens:1010,output_tokens:1030}), request({output_tokens:0})])
  expect(value('上下文窗口')).toBe('1,000,000 tokens')
  expect(value('单次输出上限')).toBe('16,384 tokens')
  expect(value('输入估算')).toBe('3975 tokens')
  expect(value('实际输入')).toBe('3910 tokens')
  expect(value('实际输出')).toBe('0 tokens')
  expect(value('累计输入')).toBe('4920 tokens')
  expect(value('累计输出')).toBe('1030 tokens')
  expect(value('自动压缩')).toBe('未压缩')
  expect(document.querySelector('.occupancy')?.textContent).toBe('实际输入占窗口0.39%')
})

test('定位截断请求，兼容追加的队友快照与手动查看，缺失用量保持未知',async()=>{
  const run=render([request(),request({member:'DeepSeek',output_limited:true,input_tokens:null,output_tokens:null})])
  run.snapshots.push(request({member:'GPT'}))
  await nextTick()
  expect(value('成员')).toBe('DeepSeek')
  expect(value('实际输出')).toBe('未知')
  expect(value('累计输出')).toBe('未知')
  expect(document.querySelector('.occupancy')?.textContent).toBe('估算输入占窗口0.4%')
  expect(document.body.textContent).toContain('输出达到上限')
  expect(document.body.textContent).toContain('压缩输入不会提高输出上限')
  document.querySelectorAll<HTMLButtonElement>('.rounds button')[2].click()
  await nextTick()
  expect(value('成员')).toBe('GPT')
  expect(document.body.textContent).not.toContain('压缩输入不会提高输出上限')
})

test('窗口记录缺失时不推算比例，实际用量也不由输入估算补齐',()=>{
  render([request({budget:undefined,input_tokens:null})])
  expect(value('上下文窗口')).toBe('未知')
  expect(value('实际输入')).toBe('未知')
  expect(document.querySelector('.occupancy')).toBeNull()
})

test('自动压缩显示压缩前后估算、历史组数以及节选说明',()=>{
  render([request({compressed:true,removed_groups:2,before_tokens:21000,
    compression_notes:['缩短了讨论摘要','<b>原文保留在本地</b>']})])
  expect(value('自动压缩')).toContain('2 组')
  expect(value('压缩前估算')).toBe('21,000 tokens')
  expect(value('输入估算')).toBe('3975 tokens')
  expect(document.body.textContent).toContain('缩短了讨论摘要')
  expect(document.querySelector('b')).toBeNull()
})

test('只精简了团队材料时不会误报压缩 0 组',()=>{
  render([request({compressed:true,removed_groups:0,compression_notes:['精简了背景资料']})])
  expect(value('自动压缩')).toBe('已压缩')
  expect(document.body.textContent).toContain('精简了背景资料')
  expect(document.body.textContent).not.toContain('0 组')
})

test('旧版失败任务按报错成员最后一轮定位，切换回旧轮次无截断提示',async()=>{
  const old=request({member:'DeepSeek',reserved:4096,budget:32768})
  render([old,old,request({member:'GPT'})],{status:'failed',team:[
    {model:'deepseek',name:'DeepSeek',calls:2,status:'failed',error:'达到输出上限，请缩小任务或降低推理强度。'}
  ]})
  expect(document.querySelector('.rounds .highlight')?.textContent).toBe('2')
  expect(value('单次输出上限')).toBe('4096 tokens')
  expect(document.body.textContent).toContain('输出达到上限')
  document.querySelector<HTMLButtonElement>('.rounds button')!.click()
  await nextTick()
  expect(document.body.textContent).not.toContain('压缩输入不会提高输出上限')
})
