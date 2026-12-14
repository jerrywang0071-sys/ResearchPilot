import { afterEach, expect, test, vi } from 'vitest'
import { Client, sum } from '../src/client'

afterEach(() => vi.unstubAllGlobals())

test('计量缺失不作为零参与汇总', () => {
  expect(sum([1, 2, 0])).toBe(3)
  expect(sum([0])).toBe(0)
  expect(sum([])).toBeNull()
  expect(sum([1, null])).toBeNull()
  expect(sum([undefined, 3])).toBeNull()
})

test('按完整 SSE 帧接收多字节内容，拒绝其它运行或会话帧，断流后仅读取原任务', async () => {
  const calls: string[] = []
  const run = {id:'r', session_id:'s', status:'running', answer:'结果'}
  const records = [{...run, id:'x'}, {...run, session_id:'x'}, run]
  const data = new TextEncoder().encode(': ping\r\n\r\n' + records.map(r => 'data: '+JSON.stringify(r)+'\r\n\r\n').join(''))
  vi.stubGlobal('fetch', async (url:string, init:RequestInit) => {
    expect(new Headers(init.headers).get('X-RP-Token')).toBe('local')
    expect(init.method || 'GET').toBe('GET')
    calls.push(url)
    if (url.endsWith('/stream')) return new Response(new ReadableStream({
      start(controller) {
        for (const b of data) controller.enqueue(new Uint8Array([b]))
        controller.close()
      }
    }))
    return Response.json({...run, status:'completed'})
  })
  const seen:string[]=[]
  await new Client('local').watch('r','s',new AbortController().signal,r => seen.push(r.status + r.answer))
  expect(seen).toEqual(['running结果','completed结果'])
  expect(calls).toEqual(['/api/runs/r/stream','/api/runs/r'])
})

test('切换会话后旧流不再更新也不自动取消任务', async () => {
  const controller = new AbortController()
  const receive = vi.fn()
  const transport = vi.fn(async () => {
    controller.abort()
    return new Response('data: {"session_id":"s","id":"r","status":"completed"}\n\n')
  })
  vi.stubGlobal('fetch', transport)
  await new Client('local').watch('r','s',controller.signal, receive)
  expect(receive).not.toHaveBeenCalled()
  expect(transport).toHaveBeenCalledTimes(1)
})

test('保存失败时将服务端拒绝原因交给界面', async () => {
  vi.stubGlobal('fetch', async () => Response.json({detail:'权限不足'},{status:403}))
  await expect(new Client('local').post('/learning',{mode:'auto'})).rejects.toThrow('权限不足')
})
