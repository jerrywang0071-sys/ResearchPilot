// @vitest-environment jsdom
import { createApp, nextTick } from 'vue'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import LocalProject from '../src/LocalProject.vue'
import { Client } from '../src/client'

let app:ReturnType<typeof createApp>
const post=vi.fn()
const imported=vi.fn()
const close=vi.fn()
const project={id:'p', name:'项目', root:'E:\\研究\\项目', local:true}
const dialog=()=>document.querySelector('dialog')!
const input=(label:string)=>document.querySelector<HTMLInputElement>('input[aria-label="'+label+'"]')!
const button=(text:string)=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===text)!
const submit=()=>document.querySelector<HTMLButtonElement>('button[type=submit]')!
const alert=()=>document.querySelector('[role="alert"]')?.textContent
const settle=()=>new Promise(resolve=>setTimeout(resolve,0))

function fill(label:string,text:string) {
  input(label).value=text
  input(label).dispatchEvent(new Event('input'))
}

async function select(...files:File[]) {
  const picker=document.querySelector<HTMLInputElement>('input[type=file]')!
  Object.defineProperty(picker,'files',{value:files,configurable:true})
  picker.dispatchEvent(new Event('change'))
  await nextTick()
}

beforeEach(()=>{
  HTMLDialogElement.prototype.showModal=function(){ this.open=true }
  HTMLDialogElement.prototype.close=function(){ this.open=false }
  const api=new Client()
  api.post=post
  app=createApp(LocalProject,{api,onImported:imported,onClose:close})
  app.mount(document.body.appendChild(document.createElement('div')))
})
afterEach(()=>{
  app.unmount()
  document.body.replaceChildren()
  vi.resetAllMocks()
})

test('浏览只填路径，确认后才连接且重复点击只提交一次',async ()=>{
  expect(dialog().open).toBe(true)
  expect(dialog().textContent).toContain('导入本地项目')
  expect(dialog().textContent).toContain('原文件夹')
  expect(submit().disabled).toBe(true)
  post.mockResolvedValueOnce({path:project.root}).mockResolvedValueOnce(project)
  button('浏览文件夹').click()
  await settle()
  expect(post.mock.calls).toEqual([['/projects/browse',{}]])
  expect(imported).not.toHaveBeenCalled()
  expect(input('文件夹路径').value).toBe(project.root)
  submit().click()
  submit().click()
  await settle()
  expect(post).toHaveBeenCalledTimes(2)
  expect(post).toHaveBeenLastCalledWith('/projects/import',{path:project.root})
  expect(imported).toHaveBeenCalledExactlyOnceWith(project)
})

test('取消系统选取保留手填路径，目录错误后可修改再提交',async ()=>{
  post.mockResolvedValueOnce({path:''}).mockRejectedValueOnce(new Error('目录不可用')).mockResolvedValueOnce(project)
  fill('文件夹路径','E:\\旧目录')
  button('浏览文件夹').click()
  await settle()
  expect(input('文件夹路径').value).toBe('E:\\旧目录')
  submit().click()
  await settle()
  expect(alert()).toContain('目录不可用')
  fill('文件夹路径',' "'+project.root+'" ')
  await nextTick()
  submit().click()
  await settle()
  expect(post).toHaveBeenLastCalledWith('/projects/import',{path:project.root})
  expect(imported).toHaveBeenCalledWith(project)
})

test('导入多个文件时保留正文空白，确认前不发送内容',async ()=>{
  post.mockResolvedValueOnce(project)
  button('导入文件').click()
  await nextTick()
  await select(new File([' 华东\r\n'],'样本.csv'),new File(['\uFEFFabc\n'],'readme.txt'))
  expect(dialog().textContent).toContain('样本.csv')
  expect(post).not.toHaveBeenCalled()
  fill('项目名称',' 追踪 ')
  await nextTick()
  submit().click()
  await vi.waitFor(()=>expect(imported).toHaveBeenCalledWith(project))
  expect(post.mock.calls).toEqual([['/projects/files',{
    name:'追踪',files:[{name:'样本.csv',content:' 华东\r\n'},{name:'readme.txt',content:'abc\n'}]
  }]])
})

test('拦截同名、超限、非 UTF-8 和含空字节的文件，不传输部分内容',async ()=>{
  button('导入文件').click()
  await nextTick()
  fill('项目名称','测试')
  await select(new File(['KEY=value'],'.env'))
  expect(alert()).toContain('隐藏')
  await select(new File(['a'],'A.txt'),new File(['b'],'a.txt'))
  expect(alert()).toContain('重名')
  await select(...Array.from({length:33},(_,i)=>new File([''],i+'.txt')))
  expect(alert()).toContain('32')
  await select(new File([new Uint8Array(1048577)],'large.txt'))
  expect(alert()).toContain('1 MiB')
  await select(...Array.from({length:9},(_,i)=>new File([new Uint8Array(1048576)],i+'.txt')))
  expect(alert()).toContain('8 MiB')
  for (const byte of [255,0]) {
    await select(new File(['ok'],'ok.txt'),new File([new Uint8Array([byte])],'bad.txt'))
    submit().click()
    await vi.waitFor(()=>expect(alert()).toContain('bad.txt'))
  }
  expect(post).not.toHaveBeenCalled()
  button('取消').click()
  expect(close).toHaveBeenCalledOnce()
})
