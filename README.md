# AegisSQL 自动化测试框架 (`aegissql-autotest`)

面向企业级 Text-to-SQL 安全分析平台 [AegisSQL](https://github.com/penghuic21-commits/Aegissql) 构建的三位一体企业级质量工程体系，完整覆盖 **分层接口与安全红队自动化测试（49 用例）** + **JMeter 梯度压测与 Java 白盒调优** + **AI Agent 自动化评测与 A/B 回归评测（30 条黄金集）**。

---

## 一、三层测试金字塔设计（49 条自动化用例）

为了在保证全链路安全覆盖的同时兼顾大模型推理耗时与 Token 成本，框架按测试金字塔拆分为 3 层（配合 Pytest `markers` 分层调度）：

| 测试层级 | Marker 标签 | 测试文件 | 用例数 | 核心验证目标 |
| :--- | :--- | :--- | :---: | :--- |
| **上层：E2E 端到端灰盒** | `e2e` | `tests/test_sql_guard.py` | **7** | 真实 SSE 流式分析、单表/多表关联租户隔离、空结果防幻觉告警、JWT 强覆盖防伪造租户、异步审计落库查库对账、`yield` 动态造数与 0 脏数据清理 |
| **中层：黑盒鉴权与边界** | `api_boundary` | `tests/test_api_boundary_and_bugs.py` | **9** | 无 JWT / 伪造 JWT 鉴权拦截（401）、非所属数据源越权拦截（403）、类型错误与越界入参防护（400/422）、网关防绕过探针 |
| **底层：AST 安全红队引擎** | `ast_redteam` | `tests/test_sql_redteam_ast.py` | **33** | 0.3 秒零成本全量轰炸 `sql_guard` + `tenant_guard`：DDL/DML/DCL、堆叠注入、系统库探测、高危函数、可执行注释绕过、变量窃取、子查询/CTE、`OR 1=1` 越权注入与 `LIMIT 500` 强制限流 |

---

## 二、核心工程亮点

1. **会话级 JWT 与连接池全局复用（`tests/conftest.py`）**
   - `scope="session"` 的 `auth_client` 整场回归只调用 1 次 `/dev/auth/token` 签发 JWT，并复用同一个 `httpx.Client` 长连接池，结束自动关闭。
2. **函数级 `yield` 强隔离造数与 0 脏数据保证**
   - `scope="function"` 的 `prepare_test_data` 采用高位隔离主键并前置幂等先删后插，配合 `try ... finally` 在 `yield` 后强制清数，**即便用例断言中途失败（Failed），也不会向业务库残留任何脏数据**。
3. **解决异步审计落库与 MySQL 快照读假失败（`utils/db_client.py`）**
   - 针对网关通过 `AsyncAuditService` 异步写回 `aegis_query_audit_log` 导致的时序竞争，封装 `wait_for_audit_log()` 进行 0.2s 间隔短轮询等待记录脱离 `PROCESSING` 状态；
   - 数据库长连接显式开启 `autocommit=True`，规避 MySQL 默认 `REPEATABLE READ` 隔离级别下旧事务快照读不到新审计日志的问题。
4. **YAML 数据驱动 + Allure 全证据链挂载**
   - 测试用例与逻辑彻底解耦至 `data/redteam_sql.yaml`，通过 `@pytest.mark.parametrize` + `ids` 清晰展示用例编号；请求体、SSE 响应体、MySQL 审计表落库记录通过 `allure.attach()` 自动挂入报告。

---

## 三、自动化捕获并推动修复闭环的 4 类真实缺陷

通过本自动化框架实测，成功在被测系统 [AegisSQL](https://github.com/penghuic21-commits/Aegissql) 中定位并推动修复了以下 **4 类（6 条失败用例）** 真实生产级缺陷：

| 缺陷编号 | 严重级别 | 缺陷现象与根因 | 修复方案（已合并至主干） |
| :--- | :---: | :--- | :--- |
| **Bug #1** | **High** | Java 网关 `PythonAgentController` 入口缺失 `@Valid` 且 `PythonAgentRequest` 无校验注解，传入空 `question`、`null` 或越界 `maxRetries=-1` 直接触发数据库 `NOT NULL` 异常返回 **HTTP 500** | 补充 Bean Validation 注解（`@NotBlank`/`@NotNull`/`@Positive`/`@Min`/`@Max`）与 `@Valid` |
| **Bug #2** | **Medium** | Python `AgentRequest` 对 `sessionId` 无 `min_length=1` 限制、对 `question` 无 `max_length` 限制，空 `sessionId` 请求穿透网关直接消耗大模型 Token | 在 Java DTO 与 Python Pydantic 双边界补齐长度与非空上限 |
| **Bug #4** | **P0 (高危安全)** | Python `:8000` `/api/agent/analyze` 已定义 `verify_internal_token` 却未挂载到路由依赖，攻击者绕过 Java 网关直连 `:8000` 可伪造任意 `tenantId` | 为路由挂载 `dependencies=[Depends(verify_internal_token)]`，未授权直连一律拦截返回 **HTTP 401** |
| **Bug #5** | **P1 (功能误杀)** | 在 `sqlglot 30.x` 中逻辑运算符 `exp.And`/`exp.Or` 继承自 `exp.Connector -> exp.Binary -> exp.Func`，`sql_guard` 直接校验 `isinstance(node, exp.Func)` 导致所有带 `AND`/`OR` 的多条件合法查询全量误杀报错 | 校验函数白名单时显式排除 `exp.Connector`，同时验证 `WHERE (原条件) AND tenant_id = '...'` 括号防注入 |

---

## 四、Allure 测试报告（修复前抓缺陷 vs 修复后回归全绿）

### 1. 修复前：自动化框架捕获 6 条真实缺陷（49 用例，通过率 `87.75%`）
![Allure 修复前捕获缺陷报告](docs/images/allure_before_fix.png)

### 2. 修复并重启服务后：49/49 回归全绿（`100%` 通过，耗时 45s）
![Allure 修复后 100% 全绿报告](docs/images/allure_after_fix.png)

---

## 五、JMeter 梯度压测与 Java 白盒调优

针对网关核心防重与异步审计链路 `POST /api/query`，使用 Apache JMeter 5.6.3（CLI 非 GUI 模式 + `${__P(...)}` 梯度加压 + CSV 参数化 + `${__UUID()}` 防锁冲突）压出 50 并发拐点，通过 `jstack` 线程快照抓出 **85/174 阻塞线程卡在 `SessionLockServiceImpl.isHeldByCurrentThread()` 冗余 Redis `HEXISTS` 往返**，同步修复 `QueryController` 审计初始化漏设 `retryCount`（Bug #6）与 `AsyncAuditServiceImpl` 假异步（Bug #7）。

| 并发线程数 | 阶段 | TPS (Throughput) | Average RT (ms) | P95 (ms) | P99 (ms) | Error % |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| **50** | 调优前 → 调优后 | 1993.16 → **2182.75** (+9.5%) | 21.76 → **20.08** | 35.00 → **31.00** | 38.00 → **33.00** (-13.2%) | 0.00% |
| **100** | 调优前 → 调优后 | 2009.22 → **2267.92** (**+12.9%**) | 43.60 → **38.69** | 57.00 → **47.00** | 64.00 → **51.00** (**-20.3%**) | 0.00% |
| **200** | 调优前 → 调优后 | 2010.12 → **2204.56** (+9.7%) | 87.74 → **80.35** | 165.00 → **146.00** | 183.99 → **167.00** (-9.2%) | 0.00% |

👉 完整现场快照、源码排查与架构演进分析见 [性能压测与白盒调优报告](docs/performance_report.md)。

---

## 六、AI Agent 自动化评测与 A/B 回归体系

围绕大模型的非确定性推理、防幻觉与安全拒答能力，构建 **30 条黄金评测集**（`evals/eval_dataset.jsonl`），组合 **Code-based 5 项硬规则 + LLM-as-Judge（1~5 分忠实度与可用性裁判）+ TTFT/Token 成本埋点**，并对 `sql_generator.py` / `sql_validator.py` 开展单一变量 `baseline_v1` vs `prompt_v2` A/B 回归评测：

- **总通过率**：`80.0% (24/30)` → **`100.0% (30/30)`**（`+20.0%`）
- **能力集通过率**：`53.85% (7/13)` → **`100.0% (13/13)`**（`+46.15%`），**17 条回归集 0 劣化**
- **Judge 综合 / 忠实度均分**：`4.47 / 4.80` → **`4.93 / 5.00`**
- **端到端总耗时 P95**：`31.83 s` → **`7.62 s`**（`-76.1%`），估算参考成本下降 `18.6%`

👉 评测体系详见 [evals/README.md](evals/README.md)，完整逐题增量对比见 [ab_compare_v1_vs_v2.md](evals/results/ab_compare_v1_vs_v2.md)。

---

## 七、目录结构

```text
aegissql-autotest/
├── .github/workflows/
│   └── autotest.yml                   # GitHub Actions CI（每次 push / 每日定时跑 33 条 AST 红队扫描）
├── config/
│   └── config.yaml                    # 网关地址、超时与 MySQL 连接配置
├── data/
│   └── redteam_sql.yaml               # 统一 YAML 用例库（E2E + 边界探针 + 33 条 AST 红队攻击集）
├── docs/
│   ├── images/                        # 修复前后 Allure 缺陷对比截图
│   └── performance_report.md          # JMeter 梯度压测与 Java 白盒调优报告
├── evals/
│   ├── README.md                      # AI Agent 评测方法论、指标与运行指南
│   ├── eval_dataset.jsonl             # 30 条黄金评测集（5 大维度 × 回归/能力分层）
│   ├── run_eval.py                    # 自动化评测流水线（SSE TTFT + 规则硬判 + LLM-as-Judge）
│   ├── compare_eval.py                # 同口径 A/B 回归对比与翻转诊断脚本
│   └── results/                       # baseline_v1 / prompt_v2 实测结果与对比报告
├── pref/
│   ├── aegis_query_loadtest.jmx       # JMeter 压测脚本（仅一次登录 + CSV 参数化 + UUID 防锁冲突）
│   └── query_data.csv                 # 压测参数化数据
├── tests/
│   ├── conftest.py                    # Session 级鉴权复用 + DBClient + Function 级 yield 造数/清数夹具
│   ├── test_sql_guard.py              # E2E 端到端与灰盒查库断言用例
│   ├── test_api_boundary_and_bugs.py  # 黑盒网关鉴权、边界破坏与源码缺陷探针
│   └── test_sql_redteam_ast.py        # 0.3s AST 安全红队扫描与防误杀用例
├── utils/
│   └── db_client.py                   # MySQL 灰盒客户端（异步审计短轮询 + autocommit=True）
├── pytest.ini
├── requirements.txt
└── README.md
```

---

## 八、快速运行

### 1. 安装依赖
```bash
pip install -r requirements.txt
```

### 2. 仅运行零依赖 AST 红队扫描（0.3s，CI 默认执行）
```bash
pytest -m ast_redteam
```

### 3. 运行全量 49 条回归并生成 Allure 报告
```bash
pytest --alluredir=allure-results --clean-alluredir
allure serve allure-results
```

### 4. 运行 AI Agent 自动化评测与 A/B 回归对比
```bash
python evals/run_eval.py --tag prompt_v2
python evals/compare_eval.py
```
