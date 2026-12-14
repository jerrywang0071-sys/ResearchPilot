import { Blocks, Brain, ChartColumn, FolderOpen, Network, Sparkles, Activity } from 'lucide-vue-next'

export const modes:Record<string,string> = {chat:'Chat',plan:'Plan',agent:'Agent',autonomous:'Autonomous',team:'团队协作'}
export const demoTeam=['demo-course','demo-design','demo-code']
export const demoGoal='搭建一个学习系统，包含学习计划、进度和知识自测'
export const teamScoring='每人一项，输出预算优先，再按全队综合分分配。他评 70%，自评 30%。只有一种有效评分时，全部采用该项。'
export const phaseLabels:Record<string,string>={
  waiting:'等待中',proposing:'自荐提案',planning:'拆解目标',peer_scoring:'独立他评',bidding:'认领任务',
  discussing:'协商分工',responding:'回应建议',
  working:'并行执行',reviewing:'交叉审查',revising:'修订成果',synthesizing:'汇总成果',
  publishing:'交付文件',completed:'已完成',failed:'执行失败',cancelled:'已取消'
}
const effortNames=new Map(Object.entries({
  none:'关闭', enabled:'开启', minimal:'最低', low:'低', medium:'中', high:'高', xhigh:'超高', max:'最高'
}))
export const effortLabel=(value:string)=>effortNames.get(value) ?? value
export const defaultEffort=(id:string,offByDefault=id==='deepseek')=>offByDefault?'默认（关闭）':'模型默认'
export const modeHelp:Record<string,string> = {
  chat:'对话并按需调用工具', plan:'只规划，不修改项目',
  agent:'执行指定任务并检查结果', autonomous:'每行一个目标，依次验证，失败即停',
  team:'多个 AI 先独立他评，再协商分工、并行执行与互审'
}
export const permissions:Record<string,string> = {
  read_only:'只读', standard:'标准权限', ask:'逐次询问', auto:'自动授权', full_access:'完全访问'
}
export const statuses:Record<string,string> = {
  queued:'排队中', running:'执行中', awaiting_approval:'等待授权', completed:'已完成',
  failed:'执行失败', cancelled:'已取消', budget_exhausted:'预算耗尽', inconclusive:'待补充证据'
}
export const panels = {
  state:{title:'工作区文件',icon:FolderOpen},
  memory:{title:'记忆管理',icon:Brain},
  skills:{title:'技能库',icon:Sparkles},
  plugins:{title:'插件管理',icon:Blocks},
  mcp:{title:'MCP 服务',icon:Network},
  eval:{title:'评测报告',icon:ChartColumn},
  stats:{title:'用量统计',icon:Activity}
}
export type Panel = keyof typeof panels
export const pretty = (v:unknown) => typeof v === 'string' ? v : JSON.stringify(v,null,2)
export const message = (e:unknown) => e instanceof Error ? e.message : String(e)
