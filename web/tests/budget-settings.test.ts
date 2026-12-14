// @vitest-environment jsdom
import { createApp, nextTick } from 'vue'
import { afterEach, expect, test, vi } from 'vitest'
import ModelSettings from '../src/ModelSettings.vue'
import { Client, type Provider, type TokenBudget } from '../src/client'

const budget=(settings:Partial<TokenBudget>={}):TokenBudget=>({
  recommended_context:32768, recommended_output:4096, min_output:1, max_output:null,
  context_window:null, max_tokens:null, ...settings
})
const astra='gpt-6.3-astra'
const mini='gpt-5.4-mini'
const gpt:Provider={
  id:'gpt',name:'GPT',revision:'r1',origin:'https://api.openai.com',model:astra,
  configured:true,source:'session',suggestions:[astra,mini],fallback:budget(),
  budgets:{
    [astra]:budget({recommended_context:1050000,recommended_output:32768,min_output:16,
      max_output:128000,max_input:922000,context_window:1000000,max_tokens:16000}),
    [mini]:budget({recommended_context:400000,recommended_output:32768,max_output:128000})
  }
}
const custom:Provider={
  id:'custom-anthropic',name:'自定义',revision:'c1',origin:'自定义外接端点',
  configured:true,source:null,limits_only:true,model:astra,suggestions:[],
  budgets:{[astra]:budget({recommended_context:120000,recommended_output:12345})}
}
let app:ReturnType<typeof createApp>
const input=(id:string)=>document.querySelector<HTMLInputElement>('#'+id)!
const context=()=>input('context-window')
const output=()=>input('max-tokens')
const select=()=>document.querySelector<HTMLSelectElement>('select[aria-label="选择模型 ID"]')!
const save=()=>document.querySelector<HTMLButtonElement>('button.primary')!
async function set(field:HTMLInputElement|HTMLSelectElement, value:string) {
  field.value=value
  field.dispatchEvent(new Event(field.tagName==='SELECT'?'change':'input',{bubbles:true}))
  await nextTick()
}

function render(providers:Provider[]=[gpt,custom]) {
  const api=new Client()
  const post=vi.spyOn(api,'post').mockResolvedValue({models:[mini,astra,'new-id']})
  const reload=vi.fn(async()=>{})
  const onUsed=vi.fn()
  HTMLDialogElement.prototype.showModal=function(){ this.open=true }
  app=createApp(ModelSettings,{api,providers,selected:providers[0].id,reload,onUsed})
  app.mount(document.body.appendChild(document.createElement('div')))
  return {post,reload,onUsed}
}
afterEach(()=>{
  app.unmount()
  document.body.replaceChildren()
  vi.restoreAllMocks()
})

test('服务端隐藏误填的模型名后可沿用环境密钥修正，不自动选计费模型',async()=>{
  const {post}=render([{...gpt,source:'environment',configured:false,model:''}])
  expect(input('model-id').value).toBe('')
  expect(save().disabled).toBe(true)
  expect(document.body.textContent).toContain('需选择模型')
  await set(select(),mini)
  expect(save().disabled).toBe(false)
  save().click()
  await vi.waitFor(()=>expect(post).toHaveBeenCalledWith('/models/gpt',{
    model:mini,context_window:null,max_tokens:null
  }))
})

test('选择模型后显示所选 ID，切换时区分推荐值与该模型已保存的值',async()=>{
  render()
  expect(select().value).toBe(astra)
  expect(context().value).toBe('1000000')
  expect(output().value).toBe('16000')
  expect(document.body.textContent).toContain('可用输入约 922,000 tokens')
  await set(select(),mini)
  expect(input('model-id').value).toBe(mini)
  expect(select().selectedOptions[0].textContent).toBe(mini)
  expect(context().value).toBe('')
  expect(output().value).toBe('')
  expect(context().placeholder).toBe('400,000')
  expect(output().placeholder).toBe('32,768')
  await set(select(),astra)
  expect(context().placeholder).toBe('1,050,000')
  expect(context().value).toBe('1000000')
  expect(output().value).toBe('16000')
  expect(document.body.textContent).toContain('最低 16 · 最高 128,000')
})

test('检测连接更新列表时保持模型选择，未知别名显示独立推荐值',async()=>{
  const {post}=render()
  const check=[...document.querySelectorAll('button')].find(b=>b.textContent==='检测连接')!
  check.click()
  await vi.waitFor(()=>expect(select().options).toHaveLength(4))
  expect(post).toHaveBeenCalledWith('/models/gpt/check',{})
  expect(select().value).toBe(astra)
  await set(select(),'new-id')
  expect(select().value).toBe('new-id')
  expect(context().placeholder).toBe('32,768')
  expect(output().placeholder).toBe('4,096')
  expect(document.body.textContent).toContain('服务商上限未知')
  await set(input('model-id'),'my-alias')
  expect(select().selectedOptions[0].textContent).toBe('手动填写')
  await set(context(),'200000')
  await set(output(),'129000')
  save().click()
  expect(post).toHaveBeenLastCalledWith('/models/gpt',{model:'my-alias',context_window:200000,max_tokens:129000})
})

test('日期后缀沿用基础模型推荐值，不继承基础模型手填预算',async()=>{
  render()
  await set(input('model-id'),astra+'-2026-11-28')
  expect(context().value).toBe('')
  expect(output().value).toBe('')
  expect(context().placeholder).toBe('1,050,000')
  expect(output().placeholder).toBe('32,768')
})

test.each([
  ['1M','32k',1048576,32768],
  ['1,000,000','128,000',1000000,128000],
  ['64000','16',64000,16],
  ['128K','',131072,null],
  ['','12000',null,12000]
])('手动填写窗口 %s、输出 %s 并仅提交指定的数字',async(windowText,outputText,context_window,max_tokens)=>{
  const {post,reload,onUsed}=render()
  await set(context(),windowText)
  await set(output(),outputText)
  expect(save().disabled).toBe(false)
  save().click()
  await vi.waitFor(()=>expect(onUsed).toHaveBeenCalledWith('gpt'))
  expect(post).toHaveBeenCalledExactlyOnceWith('/models/gpt',{model:astra,context_window,max_tokens})
  expect(reload).toHaveBeenCalledOnce()
})

test('恢复推荐后将两个自定义值显式置空',async()=>{
  const {post}=render()
  document.querySelector<HTMLButtonElement>('.budgets button')!.click()
  await nextTick()
  expect(context().value).toBe('')
  expect(output().value).toBe('')
  save().click()
  expect(post).toHaveBeenCalledExactlyOnceWith('/models/gpt',{model:astra,context_window:null,max_tokens:null})
})

test.each([
  ['1','16','上下文窗口'],['1.5M','32K','上下文窗口'],['2147483648','16','上下文窗口'],
  ['32K','32K','必须小于'],['100K','15','最低为 16'],['1M','128001','最高为 128,000'],
  ['1M','1,23','整数'],['1M','2e3','整数'],['1M','-1','整数']
])('拒绝无效窗口 %s 或输出 %s，拦截直接提交表单',async(windowText,outputText,error)=>{
  const {post}=render()
  await set(context(),windowText)
  await set(output(),outputText)
  expect(document.querySelector('[role="alert"]')?.textContent).toContain(error)
  expect(save().disabled).toBe(true)
  document.querySelector('form')!.dispatchEvent(new Event('submit',{cancelable:true}))
  await nextTick()
  expect(post).not.toHaveBeenCalled()
})

test('切换到同名自定义端点后隔离配置，只提交该端点预算',async()=>{
  const {post,onUsed}=render()
  await set(input('api-key'),'fake-secret')
  document.querySelectorAll<HTMLButtonElement>('.providers button')[1].click()
  await nextTick()
  expect(input('model-id').disabled).toBe(true)
  expect(document.querySelector('#api-key')).toBeNull()
  expect(context().value).toBe('')
  expect(context().placeholder).toBe('120,000')
  expect(output().placeholder).toBe('12,345')
  await set(context(),'1m')
  await set(output(),'256K')
  save().click()
  await vi.waitFor(()=>expect(onUsed).toHaveBeenCalledWith('custom-anthropic'))
  expect(post).toHaveBeenCalledExactlyOnceWith('/models/custom-anthropic/limits',{context_window:1048576,max_tokens:262144})
})

test('更换服务商时清空密钥、账号模型和检测结果，域名和预算跟随当前目录',async()=>{
  const providers=[
    ['claude','Anthropic · Claude','api.anthropic.com'],
    ['kimi','Moonshot · Kimi','api.moonshot.cn'],
    ['glm','智谱 · GLM','open.bigmodel.cn'],
    ['gemini','Google · Gemini','generativelanguage.googleapis.com']
  ].map(([id,name,host],i):Provider=>({
    id,name,origin:'https://'+host,model:id+'-test',revision:id+'-v1',configured:false,source:null,
    suggestions:[id+'-test'],budgets:{[id+'-test']:budget({recommended_output:2000+i})}
  }))
  const {post}=render(providers)
  const buttons=document.querySelectorAll<HTMLButtonElement>('.providers button')
  for(const [i,p] of providers.entries()) {
    buttons[i].click()
    await nextTick()
    expect(document.querySelector('.host')!.textContent).toContain(p.origin)
    expect(input('api-key').value).toBe('')
    expect(select().value).toBe(p.model)
    expect(select().options).toHaveLength(2)
    expect(output().placeholder).toBe('2,00'+i)
    expect(document.querySelector('.notice')).toBeNull()
    expect(save().disabled).toBe(true)
    await set(input('api-key'),'test-key-'+p.id)
    if(i===0) {
      document.querySelector<HTMLButtonElement>('button.secondary')!.click()
      await vi.waitFor(()=>expect(document.querySelector('.notice')).toBeTruthy())
      expect(post).toHaveBeenCalledExactlyOnceWith('/models/claude/check',{api_key:'test-key-claude'})
      await set(select(),'new-id')
    }
  }
  save().click()
  expect(post).toHaveBeenLastCalledWith('/models/gemini',{
    api_key:'test-key-gemini',model:'gemini-test',context_window:null,max_tokens:null
  })
})

test('拦截误填密钥和非法模型 ID，直接提交表单也不发送',async()=>{
  const {post}=render()
  await set(input('api-key'),'fake-secret')
  const glmKey='a'.repeat(32)+'.'+'A1'.repeat(8)
  const clipboard=new Event('paste',{cancelable:true})
  Object.defineProperty(clipboard,'clipboardData',{value:{getData:()=>glmKey}})
  input('model-id').dispatchEvent(clipboard)
  await nextTick()
  expect(clipboard.defaultPrevented).toBe(true)
  expect(input('model-id').value).toBe('')
  expect(save().disabled).toBe(true)
  for(const id of ['sk-ant-test','AIza-test',glmKey,'fake-secret','models/bad','bad id']) {
    await set(input('model-id'),id)
    expect(save().disabled,id).toBe(true)
    expect(document.querySelector('[role=alert]')?.textContent).toBeTruthy()
    document.querySelector('form')!.dispatchEvent(new Event('submit',{cancelable:true}))
    expect(post).not.toHaveBeenCalled()
  }
  await set(input('model-id'),'valid-id')
  await set(input('api-key'),'secret with spaces')
  expect(save().disabled).toBe(true)
  expect(document.querySelector<HTMLButtonElement>('button.secondary')!.disabled).toBe(true)
  await set(input('api-key'),glmKey)
  expect(save().disabled).toBe(false)
})
