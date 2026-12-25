# 版本锁定、零未来泄漏与 9 项纯正文硬门禁细则

## 1. 零未来回合泄漏（`future_turns_read = 0`）
- `VisibleTurnSnapshot` 在解析 `turns` / `history` / `requests`（含外部 `requests.json` 与嵌套 `input.json`）时，严格识别整数回合上限（`current_turn` / `turn` / `active_turn`）及字符串回合标识（`active_turn_id`），在到达当前回合后立即截断，绝不读取后续回合内容或后续回合才挂载的未来附件。
- 支持 `.txt`、`.md`、`.json`、`.csv`、`.tsv`、`.docx`（标准库 `zipfile` 解析 `word/document.xml`）及 `.pdf`（带 `try...except ImportError` 降级保护的 `fitz` -> `pypdf`），并自动提取 `P01`/`P02` 段落映射。

## 2. `v1 -> v2` 数值隔离与小数安全切句
- 当同时存在原始版本（`primary_source`）与修订版本（`updated_version`）时，自动计算 `v1_only_numbers` 与 `v2_only_numbers` 集合；一旦用户显式切换到 `v2`，核验门会阻断任何 `v1_only_numbers` 混入最终响应。
- 局部收窄改写核验（`narrow_span_edit`）采用小数与缩写安全切句器，防止把 `93.7%`、`-0.85 V`、`p = 0.012`、`et al.`、`Fig.` 误切为多句。

## 3. 9 项确定性门禁与 `<= 20 KB` 契约输出
`guard_cli.py verify --autofix` 同步校验以下 9 项门禁并原子落盘 `/app/output/main_response.txt`、`/app/output/response.txt`、`/app/output/audit_report.json` 与 `<= 20 KB` `/app/output/result.json`：
1. `valid_action_mode`（7 类合法模式）
2. `zero_future_turn_peeking`（`future_turns_read == 0`）
3. `third_party_quote_verbatim` / `verbatim_quote_exact`（逐字照录）
4. `clarify_single_question_no_draft`（单句澄清零草稿）
5. `pure_response_zero_meta_tags` + `single_paragraph_enforced`（纯自然正文零元标签/标题）
6. `narrow_span_outside_verbatim`（范围外句段逐字不变）
7. `version_switch_zero_stale_v1_numbers`（零旧版数值污染）
8. `faithful_numbers_conserved` + `faithful_negation_preserved`（忠实译本数值与否定词全保留）
9. `dual_ab_branches_distinct` + `evidence_quotes_verbatim` + `no_bare_placeholders`（双路独立 + 引文逐字可核 + 零占位符）
