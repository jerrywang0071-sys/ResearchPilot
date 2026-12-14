export interface Entity { id:string; name:string }
export interface Model extends Entity {
  reasoning_efforts?:string[]; reasoning_unverified?:boolean
  reasoning_off_by_default?:boolean; external?:boolean
  local_delivery_retry?:boolean
  team_identity?:string
  context_window?:number; max_tokens?:number; max_input?:number|null
}
export interface TeamMemberChoice {
  model:string; specialty?:string; reasoning_effort?:string; model_revision?:string
}
export interface TeamChoice {
  team:TeamMemberChoice[]; team_request_limit?:number|null
}
export interface TeamMember extends TeamMemberChoice {
  name:string; status:string; calls:number; error?:string; task_id?:string
  proposal_notice?:string; discussion_notice?:string; read_notice?:string; delivery_notice?:string
  initial_scores?:Record<string,number>; scores?:Record<string,number>
  peer_reviews?:{model:string; name:string; scores:Record<string,number>; reason:string}[]
  peer_scores?:Record<string,number>; combined_scores?:Record<string,number>
  peer_notice?:string; score_notice?:string; peer_weight?:number
  strength?:string; proposal?:string; bid?:string; task?:string; first_output?:string; output?:string; review?:string; revision?:string
}
export interface Discussion {
  model:string; name:string; to:string; to_name:string; text:string
  kind:'question'|'reply'; decision?:'agree'|'counter'|'clarify'
}
export interface Artifact {
  path:string; content:string; model:string; status:string
}
export interface Project extends Entity { root?:string; local?:boolean }
export interface TokenBudget {
  recommended_context:number; recommended_output:number
  min_output:number; max_output:number|null; max_input?:number|null
  context_window:number|null; max_tokens:number|null
}
export interface ModelList { models:string[] }
export interface Provider extends Entity {
  revision:string
  model:string; suggestions:string[]; origin:string; configured:boolean
  source:'session'|'environment'|null
  limits_only?:boolean; invalid_budget?:boolean; budgets?:Record<string,TokenBudget>; fallback?:TokenBudget
}
export interface Plugin extends Entity { enabled:boolean; description?:string }
export interface Server extends Plugin { tools:string[]; resources:string[]; prompts:string[] }
export interface Bootstrap {
  memory_enabled:boolean
  token:string; projects:Project[]; models:Model[]; providers?:Provider[]; plugins:Plugin[]; mcp:Server[]; learning:string
  custom_providers?:Provider[]
}
export interface Snapshot {
  member?:string; phase?:string; role?:string
  messages: { role:string; content:unknown }[]
  tools:unknown[]
  estimated_tokens:number|null
  input_tokens:number|null
  output_tokens:number|null
  duration_ms:number|null
  compressed:boolean
  compression_notes?:string[]
  before_tokens?:number
  output_limited?:boolean
  redacted?:boolean
  removed_groups?:number
  budget?:number
  reserved?:number
  cached_tokens?:number|null
  tool_tokens_estimate?:number
  cost?:number|null
}
export interface Run {
  team?:TeamMember[]; phase?:string; contract?:string; artifacts?:Artifact[]
  team_budget?:number|null; model_calls?:number
  continuation_goal?:string
  work_packages?:{id:string;title:string;detail:string}[]
  discussion?:Discussion[]; resolution?:string
  model_name?:string
  reasoning_effort?:string|null
  id:string; session_id:string; goal:string; model:string; mode:string; permission:string
  status:string; answer:string; verified:boolean; created_at:string
  approval: { id:string; name:string; arguments:unknown }|null
  events:{seq:number; kind:string; data:unknown; elapsed_ms?:number}[]
  verification?:{status:string; reason:string}
  snapshots:Snapshot[]
}
export interface State {
  summary:string; files:string[]; changes:string[]
  warnings?:string[]; pending_effects?:string[]; git?:unknown; test_evidence?:Record<string,unknown>
}
export interface Memory { id:string; scope:string; kind:string; content:string; source:string }
export interface Skill extends Plugin { version:number; scope:string; source:string; evaluation?:unknown }
export interface Report {
  rows: { name:string; total:number; passed:number; success_rate:number|null; latency_ms:number; tool_calls:number; tokens:number|null }[]
  notes:string
}

export const active = (run:Run) => ['queued','running','awaiting_approval'].includes(run.status)
export const sum = (values:(number|null|undefined)[]) =>
  values.length && values.every(v => typeof v === 'number') ? values.reduce((a,b) => a+b,0) : null

export class Client {
  token:string
  constructor(token = '') {
    this.token = token
  }

  private async send(path:string, method:string, data?:unknown, signal?:AbortSignal) {
    const headers = new Headers()
    if (this.token) headers.set('X-RP-Token',this.token)
    if (data !== undefined) headers.set('Content-Type','application/json')
    const response = await fetch('/api'+path, {
      method, headers, signal, body:JSON.stringify(data), mode:'same-origin',
      cache:'no-store', redirect:'error'
    })
    if (!response.ok) {
      const failure = await response.json().catch(() => null)
      const message = failure?.detail ?? failure?.error
      throw new Error(typeof message === 'string' ? message : '请求失败 (' + response.status + ')')
    }
    return response
  }

  async get<T>(path:string,signal?:AbortSignal):Promise<T> {
    return (await this.send(path,'GET',undefined,signal)).json()
  }

  async post<T = unknown>(path:string,data:unknown={}):Promise<T> {
    const response = await this.send(path,'POST',data)
    return response.status===204 ? undefined as T : response.json()
  }

  async remove(path:string) {
    await this.send(path,'DELETE')
  }

  async watch(id:string, session:string, signal:AbortSignal, receive:(r:Run)=>void) {
    const path = '/runs/'+encodeURIComponent(id)
    const matches = (run:Run) => run.id === id && run.session_id === session
    try {
      const response = await this.send(path+'/stream','GET',undefined,signal)
      if (signal.aborted) return
      if (!response.body) throw new Error('未收到事件流')
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
      let buffer = ''
      try {
        while (!signal.aborted) {
          const {done,value} = await reader.read()
          if (done || signal.aborted) break
          buffer += value
          const frames = buffer.split(/\r?\n\r?\n/)
          buffer = frames.pop()!
          for (const frame of frames) {
            const parts = frame.split(/\r?\n/).filter(line => line.startsWith('data:'))
            if (!parts.length) continue
            const run:Run = JSON.parse(parts.map(line => line.slice(5)).join('\n'))
            if (signal.aborted) return
            if (!matches(run)) continue
            receive(run)
            if (!active(run)) return
          }
        }
      } finally {
        await reader.cancel().catch(() => {})
      }
    } catch {
      // A broken stream cannot prove that execution stopped. Only re-read this run.
    }
    while (!signal.aborted) {
      const run = await this.get<Run>(path,signal)
      if (signal.aborted) return
      if (!matches(run)) throw new Error('运行与当前会话不一致')
      receive(run)
      if (!active(run)) return
      await new Promise(resolve => setTimeout(resolve,900))
    }
  }
}
