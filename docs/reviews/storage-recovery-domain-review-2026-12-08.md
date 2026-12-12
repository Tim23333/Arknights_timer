# 存储恢复策略与领域复审

日期：2026-12-08。实际本地 `main`：`9512cc92ba8b80d96c05a8c277b058a615ddc650`，不是远程实时版本。

本文件分开记录异常处理核查与随后获准的领域 code review。范围是本轮新增/累计修改的卫戍 SQLite、证据检查点、资源安装、引用索引、任务与 GC；包含未跟踪模块。不代替整个工具包或长期压力验收。

## 第一阶段：异常处理与恢复策略

| 情况 | 结果与恢复策略 |
|---|---|
| 工作集、writer/barrier 槽位不足 | `BudgetExceeded` / `UI.CAPACITY_EXCEEDED`；请求未被接受，释放工作集后重试，不称为磁盘写坏 |
| 持久归档、目录或证据存储上限 | `StorageCapacityExceeded` 或 `STORAGE.CAPACITY_EXCEEDED`；不确认检查点，保留 dirty，管理容量后重试 |
| 原生 ENOSPC / SQLite FULL | 复用全局纯分类函数 `storage_is_full`，在领域包装和 barrier 跨线程后仍保留容量分类 |
| SQLite 升级/备份失败 | `STORAGE.MIGRATION_FAILED`；原库保留，不把它称为普通读取失败 |
| 归档在分页期间变化、来源身份变化 | 保留版本冲突类型，由 HTTP 返回 409；不降级成“商店损坏” |
| 有效资源版本仍被真实引用 | `ResourceVersionInUse`，HTTP 409 / `UI.REQUEST_REJECTED`；解除对应引用后重试 |
| 确定缺失或格式损坏的旧可选商店分段 | 保留既有结算主体及明确 unavailable，不伪造商店行 |

修正的确定缺陷：旧分段预检原先把临时 `PermissionError`、其他 I/O 和预算拒绝一起吞入格式损坏分支，随后持久化 unavailable 和迁移收据。现在临时故障不提交收据，恢复访问后可以正常迁移。旧档幂等/FIFO 收据及确定坏分段的既有降级政策保留。

完整报告读取原先把 `ArchiveRevisionChanged` 作为 `ValueError` 降级，现保留冲突；容量异常也不再经宽泛 ValueError 包装成泛磁盘错误。barrier 原先把具体失败压为 False，现等待方收到轻量同类错误；实际等待超时仍保持既有 False 结果。保存的 barrier 结果没有原捕获堆栈，每个等待方另建异常副本，不互相挂接 traceback。非等待的提交/flush 语义未改，flush 仍只表示尝试已空闲。

新错误码目录、共享 budget 与全局 HTTP 原生错误分类由主代理提供；本领域仅接入和验证。资源占用的 HTTP 409 单独加在通用 ValueError 前，避免外层再次拦成 400。

## 第二阶段：高风险路径 code review

已核对事务、索引与清理的累计实现，包括：`storage/garrison_archive.py`、`garrison_budget.py`、`garrison_legacy.py`、`garrison_queries.py`、`resource_index.py`、`recovery.py`，以及 report store、writer、shop history、evidence journal、resource versions 的调用路径。并检查 PC/host 恢复入口及其身份判据。

| 发现 | 修复 |
|---|---|
| 首个 owner 标记在 try/finally 之外失败，遗留半标记任务 | 首次标记也进入本次拥有者的清理范围；保留原异常，邻居文件不动 |
| 状态统计使用 GC 候选 quarantine 路径前没有统一校验 | 候选读取先校验 kind、完整 ID、固定相对路径、trash UUID 与字节类型；坏候选在越界 stat 前拒绝 |
| resume shelves 按席过滤，SQL source copy 却复制所有席 | 已知目标席仅复制该席；事务内重核源与目标已知身份，源原档不修改 |
| 合并旧 host 片段的数值后丢弃对应 sourceStates | 同时合并来源状态图，原来源帧和观测时间跟随其数值保留 |
| 增强模式仅协议推进时 source 为 host_protocol，PC 恢复查询只接受 timeline_memory | 查询接受这两种传输来源，但继续要求 PC、同一完整 memoryMatchKey、席位、阶段/终局及 server key 守卫 |
| journal 重启或无新 journal 报告覆盖会清零真实 evidenceGaps | 恢复缺口；同一 session 保存不得把已有缺口抹掉，公开状态保持 failed/partial |

席位修复有固定 main 源码对照：从上述提交读取旧 ShopHistory.resume，比较完整行结果，而非只比较数量。正常观测的字段/原帧对照仍保留。SQLite、配额和显式拒绝属于有意的新存储/失败政策，不能把它们称为单纯等价优化。

## settlement_evidence 的归属与 FIFO

源码事实：EvidenceJournal 在 PcMemorySession 内创建。正常重启验证成功后复用原 captureSessionId，因此同一会话已有 SQL 证据不应被搬成另一个生产者。仅协议 checkpoint 的查询修正闭合了这里真实发生的新 UUID 误建路径；同进程 epoch、玩家账户摘要、关卡、模式、seed、席位及 server key 的校验没有放松。其他进程 epoch 的反例不能认领旧档。

对已明确存在的跨 session 续接，则在同一检查点事务内继承可证明归属的证据：

- 原来源已在 source copy 中通过当时的已知身份校验；证据还要求相同、有效的完整 memoryMatchKey 或 serverMatchKey。
- 流式复制原 event_id、payload、原 match、修订及来源帧，按事件 ID 幂等；冲突 payload 拒绝，不挑选一份冒充正确值。
- 继承行的实际编码字节计入目标 8MiB 证据预算、128MiB 逻辑归档预算及数据库上限；在复制/提交全部成功后才允许 FIFO 回收来源。
- 外部生产者的水位不参与目标 evidence_watermark 的 MAX。测试中源水位 5、目标本地提交 1，重启仍从本地 1 恢复，下一条为 2；旧事件的修订 5 和原始 payload 仍完整保留。
- COMMIT 失败、超限或身份冲突时目标回滚；本地 journal 不 ACK，来源仍受在途引用保护。

**不能安全自动合并的情况**：缺少上述强绑定、来源已知身份冲突、同事件 ID 的 payload 冲突，以及跨生产者的真实 gap 无法用现有单生产者计数无损表达。当前明确返回版本冲突并保留源档，不吸收/清零这些缺口，也不把另一生产者的修订伪装成本地已确认。正常同 ID 的已有 gap 可以恢复和继续采集；它不受这条跨 ID 拒绝政策影响。

这项证据继承未重写并发可靠性任务的 schema 3、`_evidenceOwner`、2MiB/1024 条工作集或共享 16MiB 合同。JSON/权重/deepcopy 继续同时排除 `_shop`、`_evidence` 私有 owner；两个 immutable batch 的确认仍各按捕获水位进行。

## 验证边界

所有新故障回归先复现 RED 再修复，使用包装器和 D 盘 dev-scratch。没有执行真实用户档案迁移/删除，没有可见测试窗口，没有由本代理重启正式工具包。

最终同组重跑 **156 项全部通过**（session 49338，退出码 0），范围为 evidence_inheritance、storage_domain_review、storage_error_recovery、garrison_sqlite_archive、garrison_pc_session、resource_version_gc、resource_versions。新增异常/复审/证据继承的 **32 项是这 156 项的子集，不能相加**。另有异步版本冲突分类的轻量断言通过。语法与 tracked diff 空白检查通过。

中间第一轮同组的 HTTP 占用用例返回 400，原因是 do_POST 外层通用 ValueError 抢先拦截；补专用分支后真实 HTTP 链单测通过，再执行上述最终 156 项全绿。不把中间的 155/156 写成全绿，也不继续沿用更早版本的计数。

主代理另负责全局错误码、REST 组合、正式工具包加载及长期测试，不能用本领域短测替代。当前限定复审没有留下未处理的重大缺陷；前述不能无损表达的跨生产者 gap 等情形是明确拒绝并保留原档的边界，不宣称已自动合并。
