# 资源版本治理：实现及累计 review

日期：2026-12-08。本地 main 基线为 `9512cc92ba8b80d96c05a8c277b058a615ddc650`。本文件只覆盖方案第 8 节及其缓存、配额、迁移边界，不代替全分支或公共 HTTP 集成验收。

## 结构与原有合同

`backend/app/services/resource_versions.py` 在接手前已经是未跟踪的工作区模块；相对 main 应按完整新增模块审查，不能把本轮局部变更称为整个模块的首次实现。原有 immutable SHA-256 对象、清单 ID、thin 包去重、完整校验、下次启动激活、失败回退和旧版资源保留合同继续保留。

新增：

```text
backend/app/storage/resource_index.py   # schema 1，引用、pin、job、lease、GC candidate
backend/app/storage/recovery.py         # 有拥有者证明的任务及中断回收
data/resource_versions/
  activation.json                     # 唯一激活权威，未在索引中复制第二个激活头
  resource_index.sqlite3
  snapshots/<sha256>.json
  objects/sha256/<sha256>
  .jobs/<job-id>/owner.json            # PID、进程启动时刻、instance nonce、目标及预留
  trash/<candidate-id>                 # 同盘隔离，不提前扣除实际占用
```

当前 schema 与默认存储路径由调用方的 `storage_paths` 根解析。未加入新的数据库或后台框架依赖；仍使用 sqlite3、标准文件操作及已有 psutil。

## 引用与删除

- GC 查询真实 `data/storage/workspaces.sqlite3` 的 **所有** `deployment_plans`、`deployment_squads` 行，不仅查询当前 heads。缺失数据库表示没有该来源；损坏、未知 schema、跳转路径、无效 snapshot ID 都停止本轮回收。
- 根包含 current、pending、previous、内置版本、手动安装 pin、未知来源旧版本的 legacy pin、读者 lease、在途任务及临时激活 pin。
- Snapshot 使用弱存活注册；清除强缓存不等于撤销外部读者。缓存的派生 archive 先释放闲置强持有，再通过 `live_keys()` 查询仍由调用者持有的 deployment/simulator pack，保护对应物理对象及引用版本，不能 unlink 后把仍被 FD 占用的空间提前当作可用。
- `workspace_guard()` 是可查询的在途计数，不把互斥锁一直持有到工作区 SQLite 写事务结束。GC 开始后，新 acquire、pin、工作区提交、导入返回明确重试状态。公共 HTTP 工作区处理需由主代理在完整 retain→commit 范围套该 guard。
- 激活操作先验证并 retain 目标，取得临时 pin 后持久发布 activation.json，最后撤销临时凭证。对象损坏、磁盘写失败或配额不足不会发布新指针；已有可读资源不因读取凭证暂时无法写盘而被隐藏。
- 回收为 mark→持久候选→引用再核验→同盘 quarantine→unlink→索引确认。单轮候选最多 4096 项。任一引用来源读取失败时不进入物理删除。unlink 失败优先恢复原位置，仍失败则保留候选和真实占用供恢复重试。
- 崩溃恢复先保守还原未完成隔离，再重新计算引用；不把旧候选当作本轮删除证明。完成 unlink 但未完成索引确认时，恢复仅补齐对应元数据。
- 显式 remove 可撤销所选版本的 user/legacy pin，但仍被 active、pending、previous、工作区、任务或读者引用时拒绝，并返回引用原因。损坏但未引用的清单可显式移除；普通 maintain 不忽略损坏清单猜测垃圾。

## 配额、拥有者与缓存

默认资源根预算 8GiB，另留约 1GiB 卷空间余量；可通过服务构造配置校准。实际文件、未删隔离文件、索引、旧残留及在途预留均计入，删除失败不提前减账。新安装在资源不足时先尝试安全回收系统孤儿，仍不足明确拒绝；不自动删除用户安装版本、预设或媒体。

上传开始前预留上传字节及元数据余量；文件写完后把上传预留转为实际文件占用，清单校验后再预留缺失对象、清单和 SQLite 索引／rollback journal 的重叠成本。首次写入或镜像修复按对象数量保守预留索引工作量；完整且未变的索引图不重写。现用 4159 个唯一对象、217796766B 内容的内置版本，索引峰值预留 136347648B；预留在任务结束释放，不把该数值冒充最终索引大小。

`.object-`、清单和 activation 原子写的临时文件均放在本任务的 owner 目录。拥有者标记本身使用原子替换和 fsync；未知 `.tmp`、旧 `.resource-install-*` 或没有有效拥有者的目录不通删。系统休眠、PID 相同或仅仅过期均不能证明 lease 死亡；租约回收需要过期及 PID 启动时刻确认死亡。已明确完成的任务可重试清理，失败保留收据。

Windows 路径拒绝 `..`、绝对路径、流名、尾部点/空格以及 symlink/junction/reparse point。递归清理先核验归属及树内跳转；不会把命名类似的普通用户文件当作任务残留。生产跨进程单写由主代理接入的 DataRootOwner 保证。

共享 WeightedCache 的长期强留目标仍是 256MiB。经现用语料校准，独立聚合装载峰值预算为 768MiB；活跃调用者使用的值在最后一个读者结束前仍计费。快照元数据、game catalogs、图片目录及地图索引接入该缓存，`_loaded` 改弱字典，移除按条数永久保存大 catalog 的路径。预算是应用准入估算，不是进程 RSS 的硬上限。

## 真实语料校准

所有正式资源均只读，版本库只在 dev-scratch 建立：

| 语料 | 压缩大小 | 条目数 | 展开大小 | 最大条目 |
|---|---:|---:|---:|---:|
| deployment.zip | 8318837B | 3945 | 172485830B | 760185B |
| tomimi.zip | 71265099B | 3776 | 180072609B | 1754144B |

两包在同文件描述符 ZIP 预检及原有目录/内容验证下均通过；现行内置 snapshot 清单 717289B。合法 ZIP64 由公共 preflight 回归覆盖，未以禁用 ZIP64 回避问题。

characters.json 为 10192522B，实际 Python 保留量测得 30800511B，独立 tracemalloc 的解析及计量峰值为 60705973B。旧的 48×raw 预留在 256MiB 共用峰值下会拒绝合法数据；分开保留目标和装载峰值后，真实 ResourceVersions 冷启动成功，1443 个 characters 条目与正式 JSON 全字段相等。整套资源缓存保留 54934616B，峰值**预留** 513037734B，拒绝为 0；没有删掉字符、目录验证或字段来迎合预算。

## 验证与交付边界

- 新增 `backend/test_resource_version_gc.py`，覆盖手动/旧版 pin、所有历史方案及编队根、外部 Snapshot/pack、损坏工作区失败关闭、GC 后续 acquire、拥有者死亡/存活、失败上传、配额及孤儿回收、quarantine 恢复、显式坏清单管理、目标激活复核、索引图修复/不重写、路径跳转、索引暂时不可写仍可读及只读校验。
- 与原有资源、配额、工作区、只读迁移测试一起执行；结果及最终计数见任务记录。已有受控测试均在 D 盘 dev-scratch，通过包装器运行，未执行正式资源库的 GC、安装、迁移或删除。
- `status()` 保持原响应结构；新增 `upload(length)`、`workspace_guard()`、`storage_status()`、`maintain()`、`remove(id)` 供公共服务挂接。公共 HTTP 的 503 预算重试、下载/工作区 guard、设置统计展示由主代理集成验收，本领域测试不冒充这些路径已全部完成。
- tools/roguelike_catalog.py 原有 maxsize=1 解析缓存已向主代理单列，未擅自更改独立 tools 的依赖层。此处不宣称全项目所有缓存都已统一。
- 本轮未重启工具包；由主代理完成公共集成、独立 review 后统一重启。

## 独立 review 后的故障修正

清单和对象回收改成两个物理阶段：先完成本轮清单的隔离、删除及索引确认，再把所有仍存活、Windows 占用失败或因单轮上限尚未处理的清单作为根重新标记对象。清单 rename/unlink 失败不会再使它引用的独有对象被后续候选删掉；若失败清单本身无法核验引用图，本轮不进入对象阶段。故障回归分别注入 Windows 清单 rename 和 quarantine unlink 失败，确认该版本仍能完整读取，解除占用后可重试移除。

`storage_status()` 使用独立 `mode=ro` 索引视图。它不补登记未知清单、不新增 legacy pin、不修复对象边，也不清理过期的本实例 lease；缺失索引明确失败且不创建空库。发现尚未对账的图时返回 `reconciliationRequired=true`，对应版本先标为受保护，`reclaimable` 保守为零。对账及拥有者清理仍由初始化、安装或显式维护路径执行。状态读取前后 SQLite 文件逐字节不变的回归覆盖了未知清单与待清 lease 同时存在的情况。

更新后的资源版本、GC、公共配额、工作区和迁移集合共 **74 项通过**。这是本领域验收，不替代公共 HTTP、设置页或整分支验收；正式资源版本库未执行破坏性操作。

后续真实设置验收发现安装任务专用的 Snapshot 缓存键还会保留候选，从而把已完成安装误标为 reader。现以任务 ExitStack 在成功/失败退出时只撤销该 job 的 idle 强引用；外部持有的返回 Snapshot 及其 lease 不撤销，GET 状态仍不清缓存或写索引。新增真实 HTTP 安装→GET 存储状态→移除，无手动 clear/GC 的回归通过；失败安装不遗留任务 Snapshot，外部读者保护的原回归仍通过。本次资源版本/GC 小套 **42 项通过**，没有重复整分支大套。
