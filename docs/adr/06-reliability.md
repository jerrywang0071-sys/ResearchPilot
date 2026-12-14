# 06 恢复和独立验证

## 任务边界

同一任务创建一个 `RecoveryManager(max_attempts=2, max_retries=1, max_reviews=2)`。执行前调用 `manager.budget.consume('attempt')`，返回 False 时不执行。与验证器共享同一预算。外层次数限制每次 ReAct 的总启动次数，内部仍使用 RunBudget 限制单次模型及工具调用。每次复核最多两次固定只读操作和一次独立模型调用，已发起的失败或取消同样计入预算。

`manager.decide(error, *, retry_safe=False, authorized=True, unknown_effect=False, progress='')` 接受公开错误码或异常。ErrorClassifier 先将故障分类，RetryPolicy 选择 retry、correct、alternate、replan、manual 或 stop。LoopDetector 按类别和可信进展识别重复失败，BudgetManager 限制次数。仅已授权、明确可重试且没有未知副作用的动作能得到自动恢复建议。恢复建议扣减一次 retry。替代方案仍需重新经过原权限检查，管理器不执行工具。

`await VerifierAgent(root, provider=None, *, budget=None, policy=None).verify(goal, answer, evidence)` 返回 status、reason、evidence 和 missing。由宿主提供任务类型、成功工具调用名与原始参数，禁止使用执行模型自行提交的调用记录。工作台传入原 WorkspacePolicy 保留授权与撤销；SDK 直接提供根目录表示允许在受限工作区读取验收所需的文件。仅检查合计、地区分组、求和、目录列表四类明确条件。缺少可信标准时返回 INCONCLUSIVE。独立模型如已配置，只接收目标、待核实的答复和验证器重新采集的必要证据，不接收执行历史，不授予写入能力。独立复核不能推翻客观失败。未配置复核模型时结果仅说明已注册验收条件的检查结论，不能推断任意自然语言任务成功。
