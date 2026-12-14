// @vitest-environment jsdom
import { createApp } from 'vue'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import App from '../src/App.vue'

const history: [string, any][] = []
const request = (url:string) => history.findLast(([path]) => path === url)?.[1]
const get = <T extends HTMLElement>(selector:string) => document.querySelector<T>(selector)!
const click = (label:string) => {
  const element = [...document.querySelectorAll('button')].find(b => b.textContent.trim() === label || b.getAttribute('aria-label') === label)
  expect(element, label).toBeTruthy()
  element!.click()
}
function fill(selector:string, value:string) {
  const field=get<HTMLInputElement>(selector)
  field.value=value
  field.dispatchEvent(new Event(field.tagName==='SELECT'?'change':'input',{bubbles:true}))
}
const settle = () => new Promise(r => setTimeout(r,10))
let app:ReturnType<typeof createApp>
let routes: Record<string,unknown>
beforeEach(async () => {
  history.length=0
  const run = {
    id:'r', session_id:'s', status:'awaiting_approval', goal:'计算 2 + 3', model:'offline',
    mode:'plan', permission:'ask', answer:'', verified:false,
    approval:{id:'a', name:'add', arguments:{a:2,b:3}},
    events:[{seq:1,kind:'invocation',elapsed_ms:36,data:{code:'<iframe></iframe>'}}],
    snapshots:[{estimated_tokens:21, budget:8192, reserved:1024, cached_tokens:12, redacted:true,
      input_tokens:null, output_tokens:0, messages:[{role:'user',content:'原始请求'}],tools:[],duration_ms:10}]
  }
  routes = {
    '/bootstrap':{token:'local',memory_enabled:true,projects:[{id:'p',name:'示例项目'}],models:[{id:'offline',name:'离线模型'}],plugins:[{id:'plug',name:'测试插件',enabled:false}],mcp:[],learning:'supervised'},
    '/projects/p/sessions':[{id:'s',name:'当前会话'},{id:'t',name:'另一会话'}],
    '/projects/p/state':{summary:'',files:['sales.csv'],changes:[]},
    '/projects/p/skills':[], '/sessions/s/runs':[], '/sessions/t/runs':[], '/runs/r':run,
    '/eval':{rows:[{name:'baseline',total:4,passed:1,success_rate:0.25,tool_calls:2,tokens:null,latency_ms:20}],notes:'本地夹具'}
  }
  vi.stubGlobal('fetch', async (url:string, init:RequestInit) => {
    const path=url.slice(4)
    if(path!=='/bootstrap' && new Headers(init.headers).get('X-RP-Token')!=='local') return new Response('',{status:403})
    if(init.method==='POST'){
      history.push([path, JSON.parse(String(init.body))])
      return Response.json({id:'r'})
    }
    if(init.method==='DELETE'){
      history.push([path,'DELETE'])
      return Response.json({ok:true})
    }
    if(path==='/runs/r/stream') return new Response('data: '+JSON.stringify(run)+'\n\n')
    return Response.json(routes[path] || [])
  })
  HTMLDialogElement.prototype.showModal=function(){ this.open=true }
  HTMLDialogElement.prototype.close=function(){ this.open=false }
  app=createApp(App)
  app.mount(document.body.appendChild(document.createElement('div')))
  await settle()
})
afterEach(() => {
  app.unmount()
  document.body.replaceChildren()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

test('切换会话后向正确会话发送，模式与权限独立生效',async () => {
  click('另一会话')
  await settle()
  fill('select[aria-label="执行模式"]','plan')
  fill('select[aria-label="权限模式"]','ask')
  click('计算 2 + 3')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/t/runs')).toEqual({goal:'计算 2 + 3',model:'offline',mode:'plan',permission:'ask',skills:[]})
})

const effortSelector='select[aria-label="推理强度"]'
const effortControl=()=>get<HTMLSelectElement>(effortSelector)
async function selectReasoningModel(model='gpt-6.3-astra',efforts=['low','medium','high','xhigh','max']) {
  const provider={id:'gpt',model,name:'OpenAI · GPT',configured:true,revision:'v1'}
  const data=routes['/bootstrap'] as any
  data.providers=[provider]
  data.models.push({id:'gpt',name:'OpenAI · GPT · '+model,reasoning_efforts:efforts})
  click('刷新连接')
  await settle()
  fill('select[aria-label="模型"]','gpt')
  await settle()
  return provider
}

const contextButtons=()=>[...document.querySelectorAll<HTMLButtonElement>('.input-box .context-budget')]

test('发送前只列配置值，最新实际输入按单轮计算并遵守单独的输入上限',async()=>{
  const data=routes['/bootstrap'] as any
  const name='OpenAI · GPT · fixture'
  data.models.push({id:'gpt',name,context_window:1050000,max_tokens:32768})
  data.providers=[{id:'gpt',name:'GPT',model:'fixture',configured:true,budgets:{fixture:{max_input:922000}}}]
  click('刷新连接')
  await settle()
  fill('select[aria-label="模型"]','gpt')
  await settle()
  const budget=()=>contextButtons()[0].textContent
  expect(budget()).toContain('上下文')
  expect(budget()).toContain('输入 — / 1,050,000')
  expect(budget()).toContain('输入上限 922,000')
  expect(budget()).toContain('输出预留 32,768')
  const snap={budget:1050000,reserved:32768,input_tokens:419,estimated_tokens:131,tools:[],messages:[]}
  Object.assign(routes['/runs/r'],{model:'gpt',model_name:name,status:'completed',approval:null,
    snapshots:[{...snap,input_tokens:2000,output_limited:true},snap]})
  click('计算 2 + 3')
  await settle()
  click('发送')
  await settle()
  expect(budget()).toContain('最近实测 419 / 1,050,000')
  expect(budget()).toContain('输入余量 921,581')
  contextButtons()[0].click()
  await settle()
  expect(get('dialog[open]').textContent).toContain('最近请求')
  expect(get('dialog[open]').textContent).toContain('922,000 tokens')
  click('查看第 2 轮快照')
  await settle()
  expect(get('.rounds button[aria-pressed="true"]').textContent).toBe('2')
  click('另一会话')
  await settle()
  expect(budget()).toContain('输入 —')
})

test('同一窗口和预留的独立验收快照不会覆盖主模型输入或跳转目标',async()=>{
  const data=routes['/bootstrap'] as any
  const name='本机模型'
  data.models.push({id:'test',name,context_window:8192,max_tokens:1024})
  const snap={budget:8192,reserved:1024,tools:[],messages:[]}
  routes['/sessions/s/runs']=[{...routes['/runs/r'] as object,model:'test',model_name:name,status:'completed',approval:null,
    snapshots:[{...snap,input_tokens:419},{...snap,role:'verifier',input_tokens:848}]}]
  click('刷新连接')
  await settle()
  fill('select[aria-label="模型"]','test')
  await settle()
  const [budget]=contextButtons()
  expect(budget.textContent).toContain('最近实测 419 / 8,192')
  expect(budget.textContent).toContain('输入余量 6,749')
  budget.click()
  await settle()
  click('查看第 1 轮快照')
  await settle()
  expect(get('.rounds button[aria-pressed="true"]').textContent).toBe('1')
})

test('输入上限优先用实际配置，旧版可读取日期型号的预设和自定义端点的预算',async()=>{
  const data=routes['/bootstrap'] as any
  data.models.push(
    {id:'gpt',name:'GPT · 版本',context_window:1050000,max_tokens:32768},
    {id:'custom',name:'外接',context_window:8192,max_tokens:1024},
    {id:'active',name:'已配置',context_window:8192,max_tokens:1024,max_input:5120}
  )
  data.providers=[{id:'gpt',model:'fixture-2026-12-13',configured:true,budgets:{fixture:{max_input:922000}}}]
  data.custom_providers=['custom','active'].map(id=>({id,model:'fixture',configured:true,limits_only:true,budgets:{fixture:{max_input:6000}}}))
  click('刷新连接')
  await settle()
  for(const [id,limit] of [['gpt','922,000'],['custom','6,000'],['active','5,120']]) {
    fill('select[aria-label="模型"]',id)
    await settle()
    expect(contextButtons()[0].textContent).toContain('输入上限 '+limit)
  }
})

test('服务商切换型号、修改预算或关闭检查后，输入框不沿用历史用量',async()=>{
  const data=routes['/bootstrap'] as any
  const model={id:'gpt',name:'GPT · 旧版',context_window:8192,max_tokens:1024}
  data.models.push(model)
  routes['/sessions/s/runs']=[{...routes['/runs/r'] as object,model:'gpt',model_name:model.name,status:'completed',approval:null}]
  click('刷新连接')
  await settle()
  fill('select[aria-label="模型"]','gpt')
  await settle()
  expect(contextButtons()[0].textContent).toContain('最近估算 21 / 8,192')
  for(const update of [{name:'GPT · 新版'},{name:'GPT · 旧版',max_tokens:2048},{max_tokens:1024}]) {
    Object.assign(model,update)
    if(update.max_tokens===1024) data.plugins.push({id:'inspector',enabled:false})
    click('刷新连接')
    await settle()
    expect(contextButtons()[0].textContent).toContain('输入 —')
  }
})

test('根据模型显示推理档位，明确选择后传入请求，历史配置不随输入栏变化',async()=>{
  expect(effortControl().disabled).toBe(true)
  expect(effortControl().selectedOptions[0].textContent).toBe('不可调')
  await selectReasoningModel()
  expect(effortControl().disabled).toBe(false)
  expect([...effortControl().options].map(o=>o.value)).toEqual(['','low','medium','high','xhigh','max'])
  expect([...effortControl().options].map(o=>o.textContent)).toEqual(['模型默认','低','中','高','超高','最高'])
  expect(effortControl().value).toBe('')
  fill(effortSelector,'high')
  click('计算 2 + 3')
  await settle()
  expect(get('.inspector dl').textContent).toContain('推理强度高')
  Object.assign(routes['/runs/r'],{model:'gpt',reasoning_effort:'high'})
  click('发送')
  await settle()
  expect(request('/sessions/s/runs')).toMatchObject({model:'gpt',model_revision:'v1',reasoning_effort:'high'})
  fill(effortSelector,'low')
  await settle()
  expect(get('.inspector dl').textContent).toContain('推理强度高')
})

test('切换模型或更新配置会恢复模型默认，发送时省略推理参数',async()=>{
  const provider=await selectReasoningModel()
  fill(effortSelector,'high')
  fill('select[aria-label="模型"]','offline')
  await settle()
  expect(effortControl().disabled).toBe(true)
  fill('select[aria-label="模型"]','gpt')
  await settle()
  expect(effortControl().value).toBe('')
  fill(effortSelector,'low')
  provider.revision='v2'
  click('刷新连接')
  await settle()
  expect(effortControl().value).toBe('')
  click('计算 2 + 3')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs')).not.toHaveProperty('reasoning_effort')
})

test('明确关闭推理与使用模型默认不同，旧记录不会套用当前档位',async()=>{
  await selectReasoningModel('fixture-model',['none','minimal','low','experimental'])
  expect(effortControl().options[4].textContent).toBe('experimental')
  const previous={...routes['/runs/r'] as object, id:'previous', model:'gpt', status:'completed', approval:null}
  routes['/sessions/t/runs']=[previous]
  click('另一会话')
  await settle()
  fill(effortSelector,'none')
  fill('textarea[aria-label="任务目标"]','计算 2 + 3')
  await settle()
  expect(get('.inspector dl').textContent).toContain('推理强度未记录')
  click('发送')
  await settle()
  expect(request('/sessions/t/runs').reasoning_effort).toBe('none')
})

test('DeepSeek 默认关闭推理，历史的默认档位不受当前选择影响',async()=>{
  const data=routes['/bootstrap'] as any
  data.models.push({id:'deepseek',name:'DeepSeek · deepseek-flash',reasoning_efforts:['low','high','max']})
  routes['/sessions/s/runs']=[{
    ...routes['/runs/r'] as object, model:'deepseek', reasoning_effort:null, status:'completed', approval:null
  }]
  click('刷新连接')
  await settle()
  fill('select[aria-label="模型"]','deepseek')
  await settle()
  expect(effortControl().selectedOptions[0].textContent).toBe('默认（关闭）')
  fill(effortSelector,'max')
  await settle()
  expect(get('.toolbar .effort span').textContent).toContain('最高')
  expect(get('.inspector dl').textContent).toContain('推理强度默认（关闭）')
})

test('外接兼容端点提示档位需服务商支持，并能提交明确的选择',async()=>{
  const data=routes['/bootstrap'] as any
  data.models.push({id:'anthropic',name:'兼容端点',reasoning_efforts:['low','medium','high'],reasoning_unverified:true})
  click('刷新连接')
  await settle()
  fill('select[aria-label="模型"]','anthropic')
  await settle()
  expect(effortControl().options[0].textContent).toContain('兼容档位')
  expect(get('label.effort').title).toContain('支持情况以服务商为准')
  fill(effortSelector,'medium')
  click('计算 2 + 3')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs')).toMatchObject({model:'anthropic',reasoning_effort:'medium'})
})

test('拒绝完全访问后保持原权限', async () => {
  const confirm=vi.spyOn(window,'confirm').mockReturnValue(false)
  fill('select[aria-label="权限模式"]','full_access')
  await settle()
  expect(confirm).toHaveBeenCalledOnce()
  expect(get<HTMLSelectElement>('select[aria-label="权限模式"]').value).toBe('standard')
})

test('从下拉框选择未配置的云服务会打开配置，关闭后仍保持原模型',async()=>{
  Object.assign(routes['/bootstrap'],{providers:[{id:'gpt',name:'OpenAI · GPT',configured:false,model:'gpt-5.4-mini',suggestions:['gpt-5.4-mini'],origin:'https://api.openai.com'}]})
  click('刷新连接')
  await settle()
  fill('select[aria-label="模型"]','gpt')
  await settle()
  expect(get<HTMLInputElement>('input[aria-label="模型 ID"]').value).toBe('gpt-5.4-mini')
  expect(get<HTMLInputElement>('input[aria-label="API 密钥"]').type).toBe('password')
  click('关闭')
  await settle()
  expect(get<HTMLSelectElement>('select[aria-label="模型"]').value).toBe('offline')
})

test('Kimi 按服务端目录显示推理开关，显式开启时传递档位与版本',async()=>{
  const data=routes['/bootstrap'] as any
  data.providers=[{id:'kimi',name:'Kimi',configured:true,revision:'kimi-1'}]
  data.models.push({id:'kimi',name:'Kimi · test',external:true,reasoning_efforts:['none','enabled']})
  click('刷新连接')
  await settle()
  fill('select[aria-label="模型"]','kimi')
  await settle()
  expect([...effortControl().options].map(o=>o.textContent)).toEqual(['模型默认','关闭','开启'])
  expect(effortControl().value).toBe('')
  fill(effortSelector,'enabled')
  click('计算 2 + 3')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs')).toEqual({
    goal:'计算 2 + 3',model:'kimi',mode:'agent',permission:'standard',skills:[],
    model_revision:'kimi-1',reasoning_effort:'enabled'
  })
})

test.each([
  ['gpt','OpenAI · GPT','api.openai.com'],
  ['claude','Anthropic · Claude','api.anthropic.com'],
  ['kimi','Moonshot · Kimi','api.moonshot.cn'],
  ['glm','智谱 · GLM','open.bigmodel.cn'],
  ['gemini','Google · Gemini','generativelanguage.googleapis.com']
])('%s 云服务保存后可选择，任务请求不携带密钥',async(id,name,host)=>{
  const provider={id,name,configured:false,model:id+'-test',suggestions:[id+'-test'],origin:'https://'+host}
  const data=Object.assign(routes['/bootstrap'] as any,{providers:[provider]})
  click('刷新连接')
  await settle()
  click('模型设置')
  await settle()
  fill('input[aria-label="API 密钥"]','fake-credential')
  fill('input[aria-label="模型 ID"]','custom-'+id)
  await settle()
  data.providers[0].configured=true
  data.providers[0].revision='updated'
  data.models.push({id,name:name+' · custom-'+id})
  click('保存并使用')
  await settle()
  expect(request('/models/'+id)).toEqual({api_key:'fake-credential',model:'custom-'+id})
  expect(get<HTMLSelectElement>('select[aria-label="模型"]').value).toBe(id)
  click('计算 2 + 3')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs').model).toBe(id)
  expect(request('/sessions/s/runs').model_revision).toBe('updated')
  expect(JSON.stringify(request('/sessions/s/runs'))).not.toContain('fake-credential')
})

test('本地文件入口、预览与会话快捷键相互独立',async()=>{
  Object.assign(routes['/bootstrap'],{providers:[]})
  click('刷新连接')
  await settle()
  click('导入本地项目')
  await settle()
  expect(get('input[aria-label="文件夹路径"]')).toBeTruthy()
  window.dispatchEvent(new KeyboardEvent('keydown',{ctrlKey:true,key:'k'}))
  expect(document.querySelectorAll('dialog[open]')).toHaveLength(1)
  click('关闭')
  await settle()
  routes['/projects/p/preview?path=sales.csv']={content:'sales-value',truncated:false}
  click('查看项目状态')
  await settle()
  click('预览 sales.csv')
  await settle()
  expect(document.body.textContent).toContain('sales-value')
  expect(request('/sessions/s/runs')).toBeUndefined()
})

test('完全访问只生效一次，审批与取消绑定运行，原始请求及事件可检查', async () => {
  vi.spyOn(window,'confirm').mockReturnValue(true)
  fill('select[aria-label="权限模式"]','full_access')
  click('计算 2 + 3')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs').permission).toBe('full_access')
  expect(request('/sessions/s/runs').confirm_host).toBe(true)
  expect(get<HTMLSelectElement>('select[aria-label="权限模式"]').value).toBe('standard')
  click('允许本次')
  await settle()
  expect(request('/runs/r/approve')).toEqual({id:'a',allow:true})
  expect(document.body.textContent).toContain('原始请求')
  expect(document.body.textContent).toContain('8192')
  expect(document.body.textContent).toContain('已脱敏')
  expect(document.body.textContent).toContain('12 tokens')
  click('运行轨迹')
  await settle()
  expect(document.body.textContent).toContain('invocation')
  expect(document.body.textContent).toContain('36 ms')
  expect(document.body.querySelector('iframe')).toBeNull()
  click('取消运行')
  await settle()
  expect(request('/runs/r/cancel')).toEqual({})
})

test('展示失败核验依据、未确认副作用和项目警告',async () => {
  routes['/sessions/t/runs']=[{
    id:'r2',session_id:'t',goal:'核验',mode:'agent',status:'failed',verified:false,answer:'结果',
    verification:{status:'FAILED',reason:'结果不匹配'},events:[],snapshots:[]
  }]
  routes['/projects/p/state']={summary:'状态摘要',warnings:['项目变更'],pending_effects:['tool-id-1'],changes:[],files:[]}
  click('另一会话')
  await settle()
  expect(document.body.textContent).toContain('结果不匹配')
  click('查看项目状态')
  await settle()
  expect(document.body.textContent).toContain('项目变更')
  expect(document.body.textContent).toContain('tool-id-1')
})

test('MCP 开关只更新配置，示例需要主动发送', async () => {
  Object.assign(routes['/bootstrap'],{mcp:[{name:'本地资料',id:'local_docs',enabled:false,resources:[],tools:['mcp_lookup'],prompts:[]}]})
  click('MCP 服务')
  await settle()
  click('启用')
  await settle()
  expect(request('/mcp/local_docs')).toEqual({enabled:true})
  Object.assign((routes['/bootstrap'] as any).mcp[0],{enabled:true})
  click('关闭')
  await settle()
  click('MCP 服务')
  await settle()
  click('填入示例')
  await settle()
  expect(get<HTMLTextAreaElement>('textarea[aria-label="任务目标"]').value).toBe('查询 MCP 工作区说明')
  expect(request('/sessions/s/runs')).toBeUndefined()
})

test('空项目可保存记忆，自动会话名不复制敏感任务文本',async () => {
  routes['/projects/p/sessions']=[]
  click('刷新连接')
  await settle()
  click('记忆管理')
  await settle()
  fill('textarea[aria-label="记忆内容"]','偏好中文')
  await settle()
  click('添加记忆')
  await settle()
  expect(request('/projects/p/memory')).toEqual({session_id:'',content:'偏好中文',scope:'project',kind:'semantic'})
  click('关闭')
  await settle()
  fill('textarea[aria-label="任务目标"]','secret=value')
  await settle()
  click('发送')
  await settle()
  expect(request('/projects/p/sessions').name).not.toContain('secret')
})

test('删除会话记忆需要确认并绑定会话参数',async () => {
  routes['/projects/p/memory?q=&session_id=s']=[{id:'m',kind:'working',scope:'session',content:'任务项'}]
  const confirm=vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  click('记忆管理')
  await settle()
  click('删除')
  await settle()
  expect(history).toEqual([])
  click('删除')
  await settle()
  expect(confirm).toHaveBeenCalledTimes(2)
  expect(request('/projects/p/memory/m?session_id=s')).toBe('DELETE')
})

test('内置技能支持独立评测和手动指定，不提供无效回滚',async () => {
  routes['/projects/p/skills']=[{id:'builtin:report',name:'report',source:'builtin',version:1,enabled:true}]
  click('技能库')
  await settle()
  expect(document.body.textContent).not.toContain('回滚')
  click('评测')
  await settle()
  expect(request('/projects/p/skills/builtin%3Areport')).toEqual({action:'evaluate'})
  get('input[type="checkbox"]').click()
  click('关闭')
  await settle()
  click('计算 2 + 3')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs').skills).toEqual(['builtin:report'])
})

test('插件开关和真实评测行可见', async () => {
  click('插件管理')
  await settle()
  click('启用')
  await settle()
  expect(request('/plugins/plug')).toEqual({enabled:true})
  click('关闭')
  await settle()
  click('评测报告')
  await settle()
  expect(document.body.textContent).toContain('baseline')
  expect(document.body.textContent).toContain('25%')
  expect(document.body.textContent).toContain('未知')
})

async function setupTeam() {
  const data=routes['/bootstrap'] as any
  data.models.push(
    {id:'openai',name:'Qwen · openai',team_identity:'local'},
    {id:'anthropic',name:'Qwen · anthropic',team_identity:'local'},
    {id:'gpt',name:'OpenAI · GPT',team_identity:'cloud',external:true,reasoning_efforts:['low','high']}
  )
  data.providers=[{id:'gpt',name:'OpenAI',revision:'rev1',configured:true}]
  click('刷新连接')
  await settle()
  click('团队协作')
  await settle()
  return data
}

test('团队逐人显示各自最近一次输入，零值优先于估算，点击能定位成员快照',async()=>{
  const data=routes['/bootstrap'] as any
  const team=[{model:'a',name:'成员甲',calls:2},{model:'b',name:'成员乙',calls:1}]
  data.models.push(...team.map(({model,name})=>({id:model,name,context_window:8192,max_tokens:1024})))
  const snap={budget:8192,reserved:1024,estimated_tokens:888,messages:[],tools:[]}
  routes['/sessions/s/runs']=[{...routes['/runs/r'] as object,mode:'team',team,status:'completed',approval:null,
    snapshots:[{...snap,member:'成员甲',input_tokens:900},{...snap,member:'成员乙',input_tokens:null},
      {...snap,member:'成员甲',input_tokens:0}]}]
  click('刷新连接')
  await settle()
  click('团队协作')
  await settle()
  for(const m of team) get('input[aria-label="选择 '+m.name+'"]').click()
  await settle()
  click('使用团队')
  await settle()
  const [a,b]=contextButtons()
  expect(a.textContent).toContain('最近实测 0 / 8,192')
  expect(a.textContent).toContain('输入余量 7,168')
  expect(b.textContent).toContain('最近估算 888 / 8,192')
  expect(b.textContent).toContain('输入余量 6,280')
  b.click()
  await settle()
  click('查看第 2 轮快照')
  await settle()
  expect(get('.inspector .usage').textContent).toContain('成员乙')
})

test('团队按协调顺序提交专长和推理档位，同权重不能占两个位置',async()=>{
  await setupTeam()
  const confirm=get<HTMLButtonElement>('button[aria-label="使用团队"]')
  expect(confirm.disabled).toBe(true)
  get('input[aria-label="选择 Qwen · openai"]').click()
  await settle()
  expect(get<HTMLInputElement>('input[aria-label="选择 Qwen · anthropic"]').disabled).toBe(true)
  get('input[aria-label="选择 OpenAI · GPT"]').click()
  await settle()
  fill('input[aria-label="OpenAI · GPT 专长"]','产品规划')
  fill('select[aria-label="OpenAI · GPT 推理强度"]','high')
  click('设 OpenAI · GPT 为协调者')
  await settle()
  confirm.click()
  await settle()
  expect(document.querySelector('select[aria-label="权限模式"] option[value="full_access"]')).toBeNull()
  fill('textarea[aria-label="任务目标"]','搭建学习系统')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs')).toEqual({
    mode:'team',model:'offline',goal:'搭建学习系统',permission:'standard',skills:[],team_request_limit:null,
    team:[{model:'gpt',model_revision:'rev1',specialty:'产品规划',reasoning_effort:'high'},{model:'openai'}]
  })
})

test('Claude、Kimi、Gemini、GLM 协作时分别保留版本和档位，未选档位沿用模型默认',async()=>{
  const data=routes['/bootstrap'] as any
  const models=[
    {id:'claude',name:'Claude',reasoning_efforts:['low','high','max']},
    {id:'kimi',name:'Kimi',reasoning_efforts:['none','enabled']},
    {id:'gemini',name:'Gemini',reasoning_efforts:['low','medium','high']},
    {id:'glm',name:'GLM',reasoning_efforts:['none','enabled']}
  ]
  data.providers=models.map(({id,name})=>({id,name,revision:id+'-1',configured:true}))
  data.models.push(...models.map(m=>({...m,external:true})))
  click('刷新连接')
  await settle()
  click('团队协作')
  await settle()
  for(const {name} of models) get('input[aria-label="选择 '+name+'"]').click()
  await settle()
  expect(get('select[aria-label="GLM 推理强度"]').textContent).toBe('模型默认关闭开启')
  fill('select[aria-label="Claude 推理强度"]','max')
  fill('select[aria-label="Kimi 推理强度"]','enabled')
  fill('select[aria-label="GLM 推理强度"]','none')
  click('使用团队')
  await settle()
  fill('textarea[aria-label="任务目标"]','分工协作')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs').team).toEqual([
    {model:'claude',model_revision:'claude-1',reasoning_effort:'max'},
    {model:'kimi',model_revision:'kimi-1',reasoning_effort:'enabled'},
    {model:'gemini',model_revision:'gemini-1'},
    {model:'glm',model_revision:'glm-1',reasoning_effort:'none'}
  ])
})

const limitField='input[aria-label="团队请求上限"]'

test.each([['250',250],['',null]])('重开团队设置后可保留或清除高于 200 的全队上限（%s）',async(value,expected)=>{
  await setupTeam()
  get('input[aria-label="选择 Qwen · openai"]').click()
  get('input[aria-label="选择 OpenAI · GPT"]').click()
  await settle()
  expect(get<HTMLInputElement>(limitField)?.value).toBe('')
  fill(limitField,'250')
  click('使用团队')
  await settle()
  click('编辑团队成员')
  await settle()
  expect(get<HTMLInputElement>(limitField).value).toBe('250')
  fill(limitField,String(value))
  click('使用团队')
  await settle()
  fill('textarea[aria-label="任务目标"]','学习系统')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs')).toEqual({
    mode:'team',model:'offline',goal:'学习系统',permission:'standard',skills:[],
    team:[{model:'openai'},{model:'gpt',model_revision:'rev1'}],
    team_request_limit:expected
  })
})

test('密钥或模型版本更新后，团队必须重新确认成员才可发送',async()=>{
  const data=await setupTeam()
  get('input[aria-label="选择 Qwen · openai"]').click()
  get('input[aria-label="选择 OpenAI · GPT"]').click()
  await settle()
  click('使用团队')
  await settle()
  data.providers[0].revision='rev2'
  click('刷新连接')
  await settle()
  fill('textarea[aria-label="任务目标"]','学习系统')
  await settle()
  expect(get<HTMLButtonElement>('button[aria-label="发送"]').disabled).toBe(true)
  click('编辑团队成员')
  await settle()
  expect(get<HTMLInputElement>('input[aria-label="选择 OpenAI · GPT"]').checked).toBe(false)
  get('input[aria-label="选择 OpenAI · GPT"]').click()
  await settle()
  click('使用团队')
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs').team).toEqual([{model:'openai'},{model:'gpt',model_revision:'rev2'}])
})

test('团队演示预填学习系统且不自动发送，禁止沿用完全访问和其他目标',async()=>{
  vi.spyOn(window,'confirm').mockReturnValue(true)
  fill('select[aria-label="权限模式"]','full_access')
  await settle()
  fill('select[aria-label="执行模式"]','team')
  await settle()
  click('离线团队演示')
  await settle()
  const field='textarea[aria-label="任务目标"]'
  const demo=get<HTMLTextAreaElement>(field).value
  expect(demo).toContain('学习系统')
  expect(request('/sessions/s/runs')).toBeUndefined()
  fill(field,'其他任务')
  await settle()
  get(field).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))
  await settle()
  expect(request('/sessions/s/runs')).toBeUndefined()
  fill(field,demo)
  await settle()
  click('发送')
  await settle()
  expect(request('/sessions/s/runs')).toEqual({mode:'team',goal:demo,model:'offline',permission:'standard',skills:[],
    team:[{model:'demo-course'},{model:'demo-design'},{model:'demo-code'}]})
})

test('项目切换解除团队，取消选择不替换单人模式',async()=>{
  const data=await setupTeam()
  click('取消')
  await settle()
  expect(get<HTMLSelectElement>('select[aria-label="执行模式"]').value).toBe('agent')
  data.projects.push({id:'p2',name:'另一个项目'})
  routes['/projects/p2/state']={files:[],changes:[]}
  click('刷新连接')
  await settle()
  click('团队协作')
  await settle()
  get('input[aria-label="选择 Qwen · openai"]').click()
  get('input[aria-label="选择 OpenAI · GPT"]').click()
  await settle()
  click('使用团队')
  await settle()
  fill('select[aria-label="切换项目"]','p2')
  await settle()
  expect(get<HTMLSelectElement>('select[aria-label="执行模式"]').value).toBe('agent')
  expect(get<HTMLSelectElement>('select[aria-label="模型"]').value).toBe('offline')
})

test('同一对话可查成员认领、互审、文件、审批和分阶段请求快照',async()=>{
  const run=routes['/runs/r'] as any
  Object.assign(run,{mode:'team',phase:'publishing',contract:'接口共识',
    work_packages:[{id:'t1',title:'课程设计',detail:'分配各节课时'}],
    discussion:[{model:'gpt',name:'AI 甲',to:'gemini',to_name:'AI 乙',text:'请先确认数据接口',kind:'question'},
      {model:'gemini',name:'AI 乙',to:'gpt',to_name:'AI 甲',text:'同意先统一数据格式',kind:'reply',decision:'agree'}],
    resolution:'明确最终分工',
    team:[{model:'gpt',name:'AI 甲',task:'制定大纲',strength:'教学设计',proposal:'制定课程计划',
      task_id:'t1',initial_scores:{t1:75},scores:{t1:90},first_output:'第一版大纲',
      bid:'认领第 1 项',output:'课程结构',review:'建议降低难度',revision:'修订大纲',status:'completed',calls:5},
      {model:'gemini',name:'AI 乙',task:'实现界面',status:'failed',error:'接口无法连接',calls:2}],
    artifacts:[{path:'study.html',content:'<iframe>文本预览</iframe>',model:'gemini',status:'draft'}],
    approval:{id:'file1',name:'write_file',arguments:{path:'study.html',content:'<iframe>文本预览</iframe>'}}})
  Object.assign(run.snapshots[0],{member:'AI 甲',phase:'bidding'})
  routes['/sessions/t/runs']=[run]
  click('另一会话')
  await settle()
  expect(get<HTMLDetailsElement>('.discussion').open).toBe(true)
  expect(get('.discussion').textContent).toMatch(/AI 甲.*→ AI 乙.*请先确认数据接口.*AI 乙.*→ AI 甲.*同意先统一数据格式/s)
  expect(get('.thread').textContent).toContain('明确最终分工')
  expect(get('.thread').textContent).toContain('75 → 90')
  expect(get('.thread').textContent).toContain('t1 · 课程设计')
  expect(get('.thread').textContent).toContain('第一版大纲')
  for (const text of ['AI 甲','制定大纲','接口共识','认领第 1 项','课程结构','建议降低难度','修订大纲','接口无法连接','study.html','文本预览']) {
    expect(get('.thread').textContent).toContain(text)
  }
  expect(document.querySelector('iframe')).toBeNull()
  expect(get('.inspector').textContent).toContain('AI 甲')
  expect(get('.inspector').textContent).toContain('认领')
  click('允许本次')
  await settle()
  expect(request('/runs/r/approve')).toEqual({id:'file1',allow:true})
})
