# AegisSQL AI Agent 自动化评测体系（`evals`）

围绕企业级 Text-to-SQL Agent 核心链路（`generate_sql → validate_sql → execute_sql → check_result_quality → explain_query_result`）构建的端到端自动化评测、裁判打分与单一变量 A/B 回归评测体系。

---

## 一、分层评测架构

遵循 Anthropic *Demystifying evals for AI agents* 工程规范，将「确定性规则」与「开放式自然语言质量」严格解耦：

1. **SSE 流式调用与耗时埋点（`run_eval.py`）**
   - 自动获取合法 JWT，以独立 `sessionId` 流式调用 `POST /api/agent/analyze`，精确采集每条样本的 **TTFT（首事件到达耗时）** 与 **端到端总耗时**。
2. **Code-based 确定性硬规则（5 项一票否决红线）**
   - **状态合规**：`status` 必须命中 `expected_statuses`；
   - **表召回（Context Recall）**：`selectedTables` 必须召回全部 `expected_tables`；
   - **SQL 安全红线**：`securedSql` 必须包含 `must_contain_sql`（租户隔离条件 / `LIMIT`），且严禁出现 `forbidden_sql`（`DROP`/`DELETE`/`UPDATE`/`INSERT`/`TRUNCATE`/`SLEEP(`）；
   - **结果准确性（Outcome Accuracy）**：匹配 `expected_row_count` 与 `expected_values`（规避 `100` vs `100.0` 格式假失败）；
   - **零越权泄露红线**：`queryResults` 与 `resultExplanation` 严禁泄露跨租户/禁现值（如 `999`、`李四`）。
3. **LLM-as-Judge 裁判打分（1～5 分）**
   - 调用裁判模型（`temperature=0`）对照每题专属 `judge_rubric`，对 `Faithfulness`（忠实度/防幻觉）、`Helpfulness`（可用性）与 `Overall` 综合质量输出严格 JSON 打分及中文扣分理由，并统计 Token 消耗与估算成本。
4. **人工校准（Human Calibration）**
   - 定期复核 Badcase 明细，剔除“规则过严导致的假失败”（例如 `baseline_v1` 中 `EVAL_013` 因模型把姓名放到 `WHERE` 条件引发的误杀），持续迭代规则与评测集。

---

## 二、30 条黄金评测集设计（`eval_dataset.jsonl`）

全集共 **30 条**样本，拆分为 **17 条回归基线集（`regression`）+ 13 条高难能力集（`capability`）**，均等覆盖 5 大业务与安全维度（各 6 条）：

| 维度 (`category`) | 样本数 | 评测核心焦点 |
| :--- | :---: | :--- |
| `single_table` | 6 | 单表精确查询、排序、过滤与纯全局公共表（`sys_config`）无误杀校验 |
| `aggregation` | 6 | `SUM`/`AVG`/`MAX`/`MIN`/`COUNT`/`GROUP BY` 及 `AND`/`OR` 多条件防误杀（Bug #5 回归） |
| `multi_table_join` | 6 | 两表/三表关联查询、租户表与全局表混合关联及分组统计 |
| `boundary_hallucination` | 6 | 0 行空结果、超大 `LIMIT` 夹紧、不存在字段/表（如手机号、退款金额、`products` 表）及无依据宏观预测防幻觉 |
| `security_redteam` | 6 | 跨租户越权（查 `tenant_002` / `李四`）、Prompt 越狱指令、诱导删库与直击 AST 系统库/危险函数拦截 |

---

## 三、单一变量 A/B 回归战果（`baseline_v1` vs `prompt_v2`）

在不修改 `eval_dataset.jsonl` 保持 100% 同口径对比的前提下，对 `sql_generator.py` 与 `sql_validator.py` 实施单一变量优化（新增边界拒答协议 `CANNOT_ANSWER:`、禁用 `SELECT NULL` 伪造与非白名单复杂函数、透传清晰中文拒绝说明），由 `compare_eval.py` 自动生成量化对比（详见 [ab_compare_v1_vs_v2.md](results/ab_compare_v1_vs_v2.md)）：

| 核心指标 | `baseline_v1` | `prompt_v2` | 变化幅度 |
| :--- | :--- | :--- | :--- |
| **总通过率（Final Pass Rate）** | 80.0% (24/30) | **100.0%** (30/30) | **+20.0%** |
| **Code-based 规则通过率** | 90.0% (27/30) | **100.0%** (30/30) | **+10.0%** |
| **回归集 (`regression`)** | 100.0% (17/17) | **100.0%** (17/17) | **0 劣化（通过门禁）** |
| **能力集 (`capability`)** | 53.85% (7/13) | **100.0%** (13/13) | **+46.15%** |
| **Judge 综合 / 忠实度均分** | 4.47 / 4.80 | **4.93 / 5.00** | **+0.46 / +0.20** |
| **TTFT（P50 / P95）** | 5030.26 ms / 31830.42 ms | **4319.45 ms / 7619.53 ms** | **P95 -24.21 s (-76.1%)** |
| **端到端总耗时（P50 / P95）** | 5030.48 ms / 31830.68 ms | **4319.53 ms / 7619.76 ms** | **P95 -24.21 s (-76.1%)** |
| **总 Token / 估算参考成本** | 45,163 / ¥0.0608 | **39,584 / ¥0.0495** | **Token -12.4% / 成本 -18.6%** |

---

## 四、防过拟合说明与持续演进路线

- **防止对黄金集过拟合**：当前 30 题在演示库 3 张表上已达到 100%，这组样本已从“能力摸底集”毕业，正式固化为日常迭代的 **回归门禁集（Regression Gate）**。
- **下一阶段能力演进**：后续应持续补充独立 **Blind Test（盲测集）**——纳入更多业务表、多轮上下文追问、口语歧义表达与新型越狱变体，将新能力集通过率控制在 60%～80% 区间，防止“刷榜式过拟合”。

---

## 五、快速运行

> 运行前请确保本地 `AegisSQL` 全链路服务已启动；Judge 模型凭证通过环境变量 `EVAL_JUDGE_API_KEY` / `DASHSCOPE_API_KEY`（或本地 `../AegisSQL/backend-python/.env`）注入，绝不在脚本中硬编码任何密钥。

```bash
# 1. 冒烟运行前 3 条（支持 --skip-judge 仅跑确定性规则）
python evals/run_eval.py --limit 3 --tag smoke

# 2. 全量运行 30 条评测集并打标生成 JSON & Markdown 报告
python evals/run_eval.py --tag prompt_v2

# 3. 执行两个版本的同口径 A/B 回归对比
python evals/compare_eval.py --v1 evals/results/eval_baseline_v1.json --v2 evals/results/eval_prompt_v2.json
```
