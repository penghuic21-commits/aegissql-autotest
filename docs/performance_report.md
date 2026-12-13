# AegisSQL 性能压测与白盒瓶颈调优报告

## 一、压测目标与接口选型决策

本次性能压测旨在摸清 `AegisSQL` Java 后端在本地高并发下的真实吞吐上限（TPS）、响应时间分布（Average / P95 / P99）及核心资源瓶颈，并完成基于现场证据的白盒调优与同口径回归验证。

- **接口选型决策**：压测目标选定为 **`POST http://localhost:8080/api/query`**，而非直接对 `POST /api/agent/analyze` 发起 200 并发压测。
  - **原因 1（规避第三方 LLM 噪音）**：`/api/agent/analyze` 每次请求都会同步调用阿里云百炼大模型（单次耗时 3～15 秒），高并发下最先触发外部平台限流（429）并产生高额 Token 费用，无法客观测量自有后端承载力。
  - **原因 2（全链路后端穿透）**：`POST /api/query` 单次请求 0 大模型成本，却完整经过 **Spring Security WebFlux JWT 验签 → Reactor `boundedElastic` 线程池 → Redis（Redisson 分布式会话锁） → 异步审计线程池 + MySQL HikariCP** 全套核心基础设施，适合用于定位并发拐点与白盒瓶颈。

---

## 二、压测环境与脚本设计

- **被测机与发压机环境**（Windows 同机压测）：
  - CPU：18 核逻辑处理器
  - 服务端：Java 17.0.17 / Spring Boot 3.5.16 WebFlux（`local` Profile，监听 `:8080`）
  - 中间件：MySQL 8.0（`:3306`，管控库 `aegissql`）、Windows Redis-x64-3.2.100（`:6379`）
  - 发压工具：Apache JMeter 5.6.3（CLI 非 GUI 模式）
- **压测脚本设计**（`pref/aegis_query_loadtest.jmx`）：
  1. **登录态复用**：通过「仅一次控制器（Once Only Controller）」调用 `POST /dev/auth/token`，配合 `JSON 提取器`（`$.accessToken`）为每个线程签发并复用 1 次 JWT，避免登录请求污染业务吞吐指标。
  2. **参数化与防锁冲突**：使用 `CSV 数据文件设置`（`pref/query_data.csv`）轮询喂入业务查询参数，并通过 `${__UUID()}` 为每次请求生成唯一 `sessionId`，避免并发碰撞 Redisson 会话锁返回 `409 Conflict`。
  3. **独立作用域 Header 与断言**：`HTTP 信息头管理器`（`Content-Type: application/json`、`Authorization: Bearer ${access_token}`）仅挂载在业务请求下；使用响应断言校验返回文本包含 `"请求参数校验通过"`。
  4. **CLI 压测纪律**：正式压测前禁用「调试取样器」与「查看结果树」，通过 `-Jthreads` / `-Jrampup=5` / `-Jduration=20` 动态注入并发梯队；每档稳压 20 秒，档间冷却 5 秒。

---

## 三、调优前梯度压测结果与拐点分析

| 并发线程数 | Samples | Error % | Average (ms) | P95 (ms) | P99 (ms) | Max (ms) | Throughput (TPS) | 性能阶段判断 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **20** | 36,691 | 0.00% | 9.17 | 12.00 | 15.00 | 93 | 1856.36 | 轻松上升区 |
| **50** | 39,361 | 0.00% | 21.76 | 35.00 | 38.00 | 87 | **1993.16** | **最佳并发拐点（达 99.2% 峰值）** |
| **100** | 39,652 | 0.00% | 43.60 | 57.00 | 64.00 | 115 | 2009.22 | 饱和排队区（TPS 停滞，RT ×2） |
| **200** | 39,545 | 0.00% | 87.74 | 165.00 | 183.99 | 390 | 2010.12 | 严重排队区（TPS 锁死，P99 飙升 12 倍） |

**拐点与排队规律分析（利特尔法则）**：
- `20 → 50` 并发阶段：吞吐量快速爬升至 **1993.16 TPS**，P99 控制在 **38.00 ms**，错误率 **0.00%**，系统在 **50 并发**达到性价比最高点。
- `50 → 100 → 200` 并发阶段：并发数扩大至 4 倍，吞吐量却被死死钉在 **~2010 TPS** 平台期；与此同时，Average RT 严格按照 `21.76 ms → 43.60 ms (×2.00) → 87.74 ms (×2.01)` 等比例翻倍，表明共享资源已 100% 饱和，新增并发请求全部在队列中等待。

---

## 四、白盒瓶颈排查证据与源码缺陷

在 200 并发满载第 8～10 秒瞬间，对 Java 进程（PID `6632`）使用 `jstack` 采集线程快照（`thread_dump_before.txt`），统计阻塞栈热点如下：

1. **第一瓶颈实锤（Redisson 冗余网络往返 + 单线程 Redis 饱和）**：
   - 174 个业务执行线程（`QueryController` Lambda）中，有 **172 个（98.9%）** 卡在 Redisson 等待 Redis 响应：
     - **85 个线程（48.9%）** 卡在 `SessionLockServiceImpl.unlock()` 第 41 行的 `isHeldByCurrentThread()`（Redisson 底层会向 Redis 发起一次额外的 `HEXISTS` 网络 RPC）。
     - **48 个线程（27.6%）** 卡在 `tryLock()`（`SessionLockServiceImpl` 第 27 行）。
     - **39 个线程（22.4%）** 卡在 `lock.unlock()`（`SessionLockServiceImpl` 第 42 行）。
   - MySQL / HikariCP / MyBatis 相关线程仅出现 **4** 处，并非当前第一堵点。
   - **定量算账**：每次请求触发 3 次同步阻塞 Redis RPC，`2000 TPS × 3 = 6000 ops/s`，刚好打满单线程 Windows `Redis-x64-3.2.100` 的处理上限，并把 `boundedElastic` 线程池拉爆至 **181** 个线程（18 核环境默认上限为 `10 × 18 = 180`）。
2. **同步排查出的源码缺陷**：
   - **Bug #6（已修）**：`QueryController` 初始化 `QueryAuditLog` 时漏设 `auditLog.setRetryCount(0)`，而 `aegis_query_audit_log.retry_count` 建表约束为 `NOT NULL DEFAULT 0` 且 MyBatis 显式插入 `#{retryCount}`，导致请求直接触发 `SQLIntegrityConstraintViolationException` 返回 `HTTP 500`。
   - **Bug #7（假异步，已修）**：`AsyncAuditServiceImpl` 顶部导入了 `@Async` 且 `AsyncConfig` 定义了 `auditExecutor`，但 `saveAuditLog` 与 `updateAuditLog` 方法漏加 `@Async("auditExecutor")` 注解，导致主线程持锁期间仍同步阻塞写库；同时原线程池容量（`core=2, max=5, queue=100`）与管控库默认 HikariCP 上限（`10`）无法承接真异步后的高并发洪峰。

---

## 五、白盒调优措施与前后量化对比

### 1. 精准白盒调优清单（保持业务安全语义等价）
1. **`SessionLockServiceImpl.java`**：移除 `unlock()` 中触发额外 Redis `HEXISTS` 请求的 `if (lock.isHeldByCurrentThread())`，改为直接调用 `lock.unlock()` 并捕获 `IllegalMonitorStateException` 记 `debug` 日志（由 Redisson 底层 Lua 脚本原子校验线程归属），砍掉 1/3 Redis RPC 开销。
2. **`AsyncAuditServiceImpl.java`**：为 `saveAuditLog` 和 `updateAuditLog` 补加 `@Async("auditExecutor")` 使异步写库真正生效，并为 `saveAuditLog` 补充异常处理与告警兜底。
3. **`AsyncConfig.java`**：将 `auditExecutor` 从 `core=2, max=5, queue=100` 扩容至 `core=8, max=16, queue=20000`，拒绝策略设为 `ThreadPoolExecutor.CallerRunsPolicy` 并开启优雅停机等待，防止高并发下触发 `TaskRejectedException` 丢审计数据。
4. **`application-local.yaml`**：为管控库追加 `spring.datasource.hikari` 配置（`maximum-pool-size: 30`、`minimum-idle: 10`、`connection-timeout: 5000`），匹配异步写库并发度。

### 2. 同口径压测前后量化对比表

| 并发线程数 | 阶段 | Samples | Error % | Average (ms) | P95 (ms) | P99 (ms) | Throughput (TPS) | 量化收益 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **50** | 调优前 | 39,361 | 0.00% | 21.76 | 35.00 | 38.00 | 1993.16 | 基线 |
| **50** | **调优后** | 42,496 | 0.00% | **20.08** | **31.00** | **33.00** | **2182.75** | **TPS +9.5%，P99 -13.2%** |
| **100** | 调优前 | 39,652 | 0.00% | 43.60 | 57.00 | 64.00 | 2009.22 | 基线 |
| **100** | **调优后** | 44,483 | 0.00% | **38.69** | **47.00** | **51.00** | **2267.92** | **TPS +12.9%，P99 -20.3%** |
| **200** | 调优前 | 39,545 | 0.00% | 87.74 | 165.00 | 183.99 | 2010.12 | 基线 |
| **200** | **调优后** | 43,238 | 0.00% | **80.35** | **146.00** | **167.00** | **2204.56** | **TPS +9.7%，P99 -9.2%** |

---

## 六、客观归因与架构演进建议

1. **为什么本轮提升为 +9.5%～+12.9%，而不是成倍暴涨？**
   - **重型可重入锁与 Redis 3.2 天花板**：本次仅去掉了轻量的 `HEXISTS` 查询，加解锁核心仍保留 Redisson `RLock` 的两次重型 `EVALSHA` Lua 脚本 + `PUBLISH` 广播，在单线程 Windows `Redis-x64-3.2.100` 上吞吐很快再次触顶。
   - **同机资源竞争与保底反压**：JMeter、Java、MySQL、Redis 同机运行争抢 CPU/IO，且 `auditExecutor` 采用 `CallerRunsPolicy` 在高吞吐写库时通过轻微反压确保 0 丢日志、0 报错。
2. **下一步架构级演进建议（冲刺 5000+ TPS）**：
   - 会话防重提交无需可重入与看门狗语义，可将重型 `RLock` 替换为**轻量原子命令 `SET key val NX PX` + 极简 Lua 校验删锁**，消除 Hash 与 PubSub 广播开销；
   - 正式性能回归时将发压机与 Linux 高版本 Redis / MySQL 独立部署，消除同机资源争抢。
