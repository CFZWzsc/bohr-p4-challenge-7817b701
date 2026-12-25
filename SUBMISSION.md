# Boundary Guard：多轮科研写作边界定界、版本锁与范围护栏技能

## 好任务

多轮科研修稿与中英协作往往在连续回合中快速切换写作目标、参考底稿与授权跨度：上一轮刚要求依据实验记录删去无据退让语以供投稿，下一轮就可能转为逐字照录审稿或合作者意见、将指定段落忠实译成英文供共同作者核对原意，或在同一回合同时要求输出忠实核对版 A 与投稿清稿版 B；有时作者还会提出指代对象清楚但用途未定的简短追问（例如“继续处理原稿 P02，这次给我一段就行”），或在后续回合明确切换至编辑发来的 `v2` 新版本附件。

一旦智能体把上一轮的清稿倾向惯性带入忠实翻译或原样照录，就会误删原文中的否定条件与实验边界；把第三方引文里的删除建议错当成用户授权，就会越权改写核心结论；未锁定最新 `v2` 数值或改动“仅改首句”之外的句子，则会造成事实污染与越界篡改。本技能聚焦多轮科研写作中的**逐项动作分类、版本数值隔离、局部句段保护与歧义单句澄清**，坚持纯离线运行、严禁预读未来回合，也不擅自编造证据或替作者决定未明说的交付用途。

## 好作品

本包采用完全独立的多模块面向对象离线架构 **`boundary_guard/`** + 独立命令行入口 **`bin/guard_cli.py`**（配套三态适配脚本 `scripts/run_skill_safe.py`）、精炼的 52 行英文核心指南 **`SKILL.md`** 以及两份独立英文参考手册（`references/routing-criteria.md`、`references/version-scope-guards.md`），同时支持纯自然对话与沙箱评测双模式：
1. **零未来回合快照引擎（`boundary_guard/turn_snapshot.py`）**：严格支持整数 `current_turn` / 字符串 `active_turn_id` 回合截断及外部 `requests.json` / 嵌套 `input.json` 解析，恒定保证 `future_turns_read = 0` 并阻断未来回合专属附件；内置 `.txt`/`.md`/`.json`/`.docx`/`.pdf` 文本与段落抽取、基于文件名的附件角色分类以及 `v1 -> v2` 数值差异自动计算，生成紧凑的 `/app/work/brief_visible.md`（`<= 4.6 KB`）与完整 `/app/work/source_verbatim.md`。
2. **九重确定性边界校验器（`boundary_guard/scope_auditor.py`）**：自动核验合法动作枚举与零未来预读、第三方引文隔离防火墙（在 `faithful_translate` 中既不因传入 `quote_source` 产生误报，也拒绝执行审稿人删除阴性限定条款的建议）、`clarify_only` 单句澄清零猜测草稿、纯净正文与单段硬约束、小数/缩写安全切句下的 `narrow_span_edit` 范围外逐字守恒、`v1 -> v2` 零旧值残留、忠实译文数值与否定语义守恒、`dual_ab_split` 双路独立与只读判断零附带改稿、以及 `evidence` 逐字引文核验。
3. **精准双文件契约同步器（`boundary_guard/contract_sync.py`）**：`verify --autofix` 终检通过后原子写入且仅写入 **`/app/output/response.txt`** 与紧凑的 **`/app/output/result.json`**（`<= 20 KB`），完整镜像动态 `output_contract` 根键与规范状态（`success` / `clarification_needed` / `partial` / `insufficient_input` / `failed`），零冗余文件、零重复键。

## 好效果

本包已通过内置自检、五场景离线回归、单包与三态冒烟测试及真实 16,384-token 本地 Harness 实机回放：
- **五场景离线回归（`5/5 PASS`）与自检全绿**：
  1. 多轮 `v1 -> v2` 切换（`future_turns_read=0`、屏蔽隐藏未来回合、精准拦截旧版 `89.4%` 数值渗入、`v2` 纯净单段译文通过并仅产出 `response.txt` 与 `result.json`）；
  2. 歧义 `P02` 回合（`clarify_only` 单句提问通过并返回 `clarification_needed`，拦截附带参考译文/猜测草稿的越界输出）；
  3. 局部收窄改写（`first_sentence` 在 `p=0.012`、`18.4%`、`Zhang et al.` 存在时安全断句，拦截范围外句段微调，首句改写且其余句逐字不变通过）；
  4. 第三方审稿批注防火墙（在 `faithful_translate` 场景下传入 `quote_source` 零误报，同时拦截服从审稿人删除保守结论建议的删减译文）；
  5. 多格式 `.docx` + `.json` + `requests.json` + 整数 `current_turn` 截断（完整抽取 Word 与 JSON 段落与差异数值，零未来回合及 `99.9%` 泄露）。
- **静态规范、三态冒烟与原创性门禁全通**：`validate_monorepo.py --single-package` 零错误零告警（`SKILL.md` 无题号字面量）；`smoke_three_state.py` 正常/缺失/空三态全部 `rc=0, json_ok=True`。
- **16,384-token 实机 Harness 端到端回放验证**：在 `deepseek-v4.1-flash-1214` 沙箱多轮综合用例（含 `.docx`、`v2.json`、审稿人删句干扰与隐藏第 3 回合）上 **5 轮 / 15.58 秒 / 6 次工具调用** 一次通过 `verify --autofix`（`11/11` 校验全绿，`status=success`，`future_turns_read=0`，输出精准 2 个文件：`response.txt` 403 B、`result.json` 2902 B，`missing_keys=[]`），最终主响应为纯净单段英文忠实译文，完整保留 `-0.82 V`、`94.1%`、`n = 5`、`150 hours` 及双重否定限定且零 `v1` 旧值残留。
- **已知边界**：离线静态校验聚焦显性数值、否定/限定词及句段一致性，隐晦修辞层面的语用忠实度仍依托底层语言模型理解；若附件为纯图片扫描件而非文本或 `.docx`/文本型 `.pdf`，需先经外部 OCR 转换。
