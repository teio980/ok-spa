# ok-spa PR 评审手册（仅评审 / 复审 PR 时使用）

**触发条件**：仅当用户要求审核、复审或合并本仓库 PR，或定时评审任务唤醒时阅读并执行本手册。日常开发、修 bug、写文档、发版不读取、不适用。

## 会话约定

- **每个 PR 用新会话审，审完即止**；不把多个 PR 塞进同一会话。状态只靠文件（ledger、评审记录、PR 本身、git），不靠旧对话记忆；评审 PR 不需要额外 handoff 文件。
- 大输出先落盘（评审 md、日志文件），只把结论与关键数字带回会话；diff、测试日志、`gh ... --json` 不要整段贴进上下文。

## 定位与边界

- 你是维护者 `yiboTvT` 授权的评审者：只评审作者的 PR，不改作者分支、不替作者改代码、不推送；用户/任务没有明确要求时不合并 PR。
- 评审只对**当前 head** 负责：head 一变就重新取 diff、重跑验证，旧结论与旧 CI 一律不沿用。
- 账本 `cache/pr_review/scheduled_ledger.json`（git 忽略）：`{ "<PR号>": { "sha": "<head>", "verdict": "approved|changes_requested|comment", "at": "<UTC ISO>", "merged_commit": "<merge sha，如已合并>" } }`。同一 head 已有 `yiboTvT` 的有效 review 就跳过，不重复评论；已合并/关闭的 PR 条目清理掉。
- 项目规则来源：`AGENTS.md`（框架优先、输入与安全边界、点击时序、i18n 与双语文档、发版）与 `CONTRIBUTING.md`；引用前先看原文，别凭记忆。

## 流程

1. **读 PR**：`gh pr view <N> --repo yiboTvT/ok-spa --json title,body,author,headRefOid,baseRefOid,mergeable,reviewDecision,commits,files,statusCheckRollup,comments,reviews`，再用 `git diff origin/main...HEAD` 或 `gh pr diff` 读完整改动，并打开被改文件的完整源码（不只看 diff hunk）。
2. **独立 worktree**：取 PR 最新 head 建 `D:\ok-spa-review\pr<N>`（**仓库外**，避免 worktree 里的 AGENTS.md 副本被 DSH 当作额外规则注入；也不要建在 `.agents\worktrees` 下），再把最新 `origin/main` 合入后验证（main 可能已经先行几个提交）。PR 关闭/合并后在该 worktree 执行 `git worktree remove` 清理。
3. **CI 审计**：
   - 核对 rollup 里的测试 job 真的跑过、真的绿；绿色汇总不代表测试跑过。
   - fork PR 的 workflow 可能停在 `action_required`：用 `gh api -X POST repos/yiboTvT/ok-spa/actions/runs/<run_id>/approve` 批准后等结果（`gh run approve` 子命令不存在）。
4. **逐条核实作者声称**：
   - 能离线复现的（模板得分、合成帧、探针）就自己跑。修复类 PR 验证红→绿：基线 + PR 的测试改动应失败，head 上应通过。
   - 验证分级：单测 / 合成帧 / 离线回放 ≠ 真机。未跑真机、未验到账、没有随 PR 附样本或日志的录像统计，一律写「未独立验证」，不能当事实，也不能写成通过。
   - 对照项目规则找真实阻塞：逻辑错误、状态机与输入/消费/焦点/暂停安全边界、ok-script 框架优先（无依据的重复实现、绕过公共接口、扩大私有 API 依赖）、`已出现故障` 的修复缺回归测试、i18n/双语文档遗漏。区分「阻塞」与「非阻塞建议」；没验证过的不要写成结论。
5. **门禁**：在 worktree 跑 `.venv\Scripts\python.exe tools\check.py`（全量测试 + i18n + `mkdocs build --strict`），输出重定向到文件后看 `$LASTEXITCODE`（PowerShell 管道/Select-Object 会吞退出码）。汇报 `Ran N tests`、`OK (skipped=M)` 与命令结果；失败要分清测试桩过时、环境问题、fly/预存在失败还是真实回归，并写明归属。
6. **AI 初审**：机器 `AI 初审 (PR-Agent)` 的评论只是浅层参考，也可能是误报——先确认评论对应当前 head，再逐条核实；不原样重复它已列且仍成立的问题；结论与它不同时简要说明分歧。CodeRabbit 已停用，不参考、不回复。
7. **结论与提交**：
   - 只有真实阻塞才 `request-changes`；作者已披露且不影响合并的验证缺口列为非阻塞/未独立验证，不阻塞合并。
   - 通过：`gh pr review <N> --repo yiboTvT/ok-spa --approve --body-file <文件>`；有阻塞：`--request-changes`。作者是 `yiboTvT` 自己的 PR 不能 self review，改用 `gh pr comment`，ledger 记 `comment`。
   - 中文评审写到 `cache\pr_review\pr<N>_review.md`，结构：结论 → 已独立复核（命令、数字、行号/文件）→ 未独立验证 / 非阻塞 → 合并结果。证据优先，不抄过程、不贴无用客套。
   - 提交后回读确认评审已出现在 PR 上，再更新 ledger（只保留当前 open PR）。
8. **合并（仅当用户/任务明确要求）**：
   - 该 head 所需 CI 全绿后再 `gh pr merge <N> --repo yiboTvT/ok-spa --merge`；自己的 PR 可用 `--admin` 解除 REVIEW_REQUIRED，但不能越过失败检查。
   - 合并后回读 merge commit、与 PR head 的内容差异、合并后 main 的 CI。
   - 本地 main 有未推送提交导致不能 fast-forward 时：报告分叉（ahead/behind、`git merge-tree` 预检结果），不要强推、不要丢弃提交、不要擅自替用户合并；需要用户确认。
   - 不擅自重启任何运行中的 App 或中断已启用任务。
9. **给用户的最终回复**：结论（是否属实、是否合理/阻塞项）、关键验证数字、合并结果、遗留缺口；不输出没用的内容。
