// @vitest-environment jsdom
import { createApp, nextTick } from 'vue'
import { afterEach, expect, test, vi } from 'vitest'
import TeamSetup from '../src/TeamSetup.vue'
import type { Bootstrap } from '../src/client'

let app:ReturnType<typeof createApp>
const submit = vi.fn()
function setup(id:string, model='qwen3-0.6b', external=false, local_delivery_retry?:boolean) {
  const config:Bootstrap={
    token:'test',projects:[],plugins:[],mcp:[],memory_enabled:false,learning:'disabled',
    models:[
      {id,name:model+' · '+id,external,local_delivery_retry},
      {id:'gpt',name:'OpenAI · GPT',external:true},
      {id:'extra',name:'第三位',external:true}
    ]
  }
  HTMLDialogElement.prototype.showModal=function(){ this.open=true }
  app=createApp(TeamSetup,{config,selected:[{model:id},{model:'gpt'}],onUse:submit})
  app.mount(document.body.appendChild(document.createElement('div')))
  return document.querySelector<HTMLElement>('.person.picked')!
}
afterEach(()=>{
  app.unmount()
  document.body.replaceChildren()
  submit.mockClear()
})

test('已选本机 Qwen 只显示当前限制，专长留空保持原成员',async()=>{
  const row=setup('openai')
  expect(row.textContent).not.toContain('建议选')
  expect(row.textContent).not.toContain('anthropic')
  expect(row.textContent).toContain('不能主动读取项目文件')
  expect(document.querySelector('dialog')!.textContent).toContain('协商分工')
  const field=row.querySelector<HTMLInputElement>('.traits input')!
  expect(field.placeholder).not.toContain('自荐')
  field.value='   '
  field.dispatchEvent(new Event('input'))
  await nextTick()
  document.querySelector<HTMLButtonElement>('button[aria-label="使用团队"]')!.click()
  expect(submit).toHaveBeenCalledWith([{model:'openai'},{model:'gpt'}])
})

test('团队请求上限拒绝非整数和不安全的数值，最低值随实际人数变化',async()=>{
  setup('anthropic')
  const field=document.querySelector<HTMLInputElement>('input[aria-label="团队请求上限"]')!
  expect(field).toBeTruthy()
  const confirm=document.querySelector<HTMLButtonElement>('button[aria-label="使用团队"]')!
  async function fill(value:string){
    field.value=value
    field.dispatchEvent(new Event('input'))
    await nextTick()
  }
  for(const text of ['输出预算优先','他评 70%','自评 30%','只有一种有效评分时','默认不限次数','通常约 16 次','他评占 2 次']) {
    expect(document.body.textContent).toContain(text)
  }
  for(const value of ['17','0','-1','18.5','2e3','9007199254740992','abc']){
    await fill(value)
    expect(confirm.disabled,value).toBe(true)
    expect(field.getAttribute('aria-invalid')).toBe('true')
  }
  await fill('18')
  expect(confirm.disabled).toBe(false)
  document.querySelector<HTMLInputElement>('input[aria-label="选择 第三位"]')!.click()
  await nextTick()
  expect(document.body.textContent).toContain('通常约 23 次')
  expect(document.body.textContent).toContain('他评占 3 次')
  expect(confirm.disabled).toBe(true)
  await fill('25')
  expect(confirm.disabled).toBe(true)
  await fill('26')
  expect(confirm.disabled).toBe(false)
  await fill('9007199254740991')
  expect(confirm.disabled).toBe(false)
})

test('本机 Qwen anthropic 仅提示自身风险，不提示另一协议',()=>{
  const row=setup('anthropic')
  expect(row.textContent).not.toContain('openai')
  expect(row.textContent).toContain('格式不符')
  expect(row.textContent).not.toContain('再生成')
  expect(row.textContent).not.toContain('不能主动读取项目文件')
})

test('仅选中带本机重试标记的成员时说明交付格式重试范围',async()=>{
  const row=setup('anthropic','qwen3-0.6b',false,true)
  expect(row.textContent).toContain('他评、自评、协商回应和交叉审查使用同一本机模型的结构化接口')
  expect(row.textContent).toContain('同一本机模型通过结构化接口最多再生成一次')
  expect(row.textContent).toContain('不调用云端')
  expect(row.textContent).toContain('不重读文件')
  expect(row.textContent).not.toContain('团队任务会中断')
  row.querySelector<HTMLInputElement>('input[type=checkbox]')!.click()
  await nextTick()
  expect(document.body.textContent).not.toContain('再生成')
})

test('同名前缀的其他模型不套用本机 Qwen 的限制',()=>{
  const row=setup('custom-openai','qwen3-0.6b-instruct')
  expect(row.textContent).not.toContain('主动读取')
})

test('外接同名模型不套用本机 Qwen 的限制',()=>{
  const row=setup('custom-openai','qwen3-0.6b',true)
  expect(row.textContent).not.toContain('主动读取')
})
