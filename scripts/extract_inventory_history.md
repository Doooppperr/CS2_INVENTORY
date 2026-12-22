# 从部署备份提取历史库存

脚本 `scripts/extract_inventory_history.py` 使用 Python 3.12 标准库。输入是同一服务的静止 SQLite 文件，输出是只含新增业务证据的独立 SQLite 归档。脚本不调用应用、上游 API、迁移、恢复、清理或 checkpoint。

## 运行与验收

当前库默认位于 `/var/lib/cs2-inventory/cs2_inventory.db`。只检查直接子目录中的下列来源。部署目录缺库、提交号格式不符或存在已知修复目录却缺少对应文件时，来源进入阻断清单。

- `pre-deploy-<40 位十六进制提交号>/cs2_inventory.db` 或 `cs2_inventory.db.gz`。两者同时存在时分别计为一个来源。
- `completeness-fix-20261020/before-probe.db`
- `scan-recovery-20261019/before-scans.db`

不读取 `.gz.meta.json`、`maintenance-20261021/OLD_VERSIONS.tar.gz` 或其他目录。用盘点的备份文件数设置 `--expect-sources`，包括修复库，排除当前库、SHM、WAL 及元数据。21 份部署备份加 2 份修复库时填 23。

在已有停写窗口内运行。所有输入须已由数据库所有者正常关闭或提供静止且无未合并日志的文件。普通数据库用 `mode=ro&immutable=1` 直接读取，所有来源启用 `query_only`，拒绝非空 WAL 和回滚日志。空 WAL 与残留 SHM 可以保留，不要手工删除日志文件。输出放在已存在的单独受限目录中，使用全新文件名。

`.gz` 逐份校验解压长度和 CRC，通过 Python SQLite 的 `deserialize` 接口在内存中只读查询，不落地解压文件。单份解压上限 512 MiB，反序列化阶段需为该份文件预留约两倍解压大小的内存，另计当前库的业务键索引和查询开销。WAL 格式独立备份的日志模式字节仅在临时内存中转换。无 `deserialize` 支持、超限或解析失败均阻断清理。普通库不会整库复制到内存或磁盘。

```bash
umask 077
python3 scripts/extract_inventory_history.py \
  --root /var/lib/cs2-inventory --expect-sources 23 \
  --output /srv/inventory-archive/history-001.sqlite
```

标准输出是单个 JSON。保留首次运行的 JSON，并用其中的 `sha256` 离线复核归档。

```bash
python3 scripts/extract_inventory_history.py \
  --verify /srv/inventory-archive/history-001.sqlite --sha256 "$ARCHIVE_SHA256"
```

| 退出码 | 含义 |
| --- | --- |
| 0 | 归档校验通过，全部来源满足本次业务提取条件，`cleanup_allowed=true` |
| 2 | 归档可读但存在阻断，或没有发现任何来源。保留原库，查 `issues`、`blocked_sources` 和各来源的 `issues` |
| 1 | 当前库不可用、输入变化、归档写入或校验失败等，`verified=false`。输出已存在时拒绝覆盖 |

参数错误也可能返回 2。缺失有效 JSON 或任何非零退出码都应阻止清理。只有首次提取和带原始 SHA-256 的复核均返回 0，且 `verified`、`cleanup_allowed` 均为真时，才通过业务数据提取检查。复核只读归档，不能证明源文件此后未变。主流程仍需核对现有来源目录清单、各库 SHA-256、当前有效映射和发布回滚保留要求。本工具从不删除文件。业务归档不能用来恢复应用数据库或 systemd 配置。

## 纳入与去重

- 仅选择当前库中有订阅且用户启用的目标。沿用每日扫描权益，管理员、内部账号、永久套餐或尚未到期的账号有效，宽限期和过期账号不计。只查询判定所需字段。备份中须存在指向该目标的订阅，且 SteamID64 和规范化后的目标创建时间与当前完全一致。不会写出用户、订阅关系、昵称、备注、密码、密钥、任务请求、上游原文、错误文本或未筛选的 JSON。
- 各库的内部整数 ID 仅用于本库连接。先检查当前库，再按目录名排序检查备份。时间统一为带微秒的 UTC ISO 8601，SQLite 无时区时间按 UTC 处理，日报保留原北京业务日。同名物品按资产标识区分，件数按 amount 加总。
- 库存仅收录完整可比较快照，或 API 已成功核实的黄锁分区。要求可识别的资产、实时证据、显式保护标志和数量一致。失败、私密、无可信分区的部分轮次及非 ready 日报单独计为未采纳。黄锁分区有明确的空结果时保留 0。普通分区未知时整库数量为 NULL。不能把黄锁分区单独用于确认整库移除。
- 同一目标以黄锁分区观测时间去重，缺该时间时使用快照扫描时间。进度和最终快照具有相同的黄锁观测时间且黄锁资产一致时，只保留完整度更高的证据。扫描轮号或快照 ID 均不能独立作为跨库键。日报按目标和业务日去重，已核实对比优先于仅有基线。同键不兼容会排除该键并阻断清理。长期历史按目标和资产保留备份可补充的最早、最晚观测边界。
- 缺表或缺关键列时保留其他可判定的表，同时阻断清理。旧快照明细缺 classid、instanceid 或 first_seen_at 时分别使用空串、"0" 或省略首次观测时间。当前库缺判定所需结构则停止。无可采纳记录的备份会阻断清理。若全部可靠记录都在当前库中，新增记录为零也可通过。

## 读取归档 v1

| 表 | 业务字段 |
| --- | --- |
| `targets` | 仅有增量数据的 steamid 和 target_created_at，接入时应再次校验现有目标及访问权限 |
| `snapshots` | (steamid, observed_at)，另存 scanned_at、source_policy、数值型 scan_round 文本、scope、total_items、protected_items、items_zlib、source_id。scope 为 inventory 或 protected |
| `daily_observations` | (steamid, day)，另存 scanned_at、source_policy、total_items、comparable、baseline_at、assets_zlib、changes_zlib、source_id。仅存已验证变动，不能从空列表推断没有变化 |
| `target_asset_history` | (steamid, asset_key)，first_seen_at、last_seen_at 和各自的 first_source_id、last_source_id。与当前边界取最小首次、最大末次。首次观测不代表获得时间 |
| `sources` | source_id 为 0 代表当前库，正数代表备份。label 为来源目录名，filename 为库文件名，存输入文件大小、SHA-256、counts_json、issues_json。压缩库按 .gz 文件原始字节计算 |

所有 `*_zlib` 均可用 `json.loads(zlib.decompress(blob))` 得到列表。资产字段为 asset_key、name、amount、market_name、item_type、classid、instanceid，另有可选的 first_seen_at。快照资产另带 is_trade_protected，日报资产不推测保护状态。变动字段为 key、name、before、after、delta、first_seen、reappeared、increase、decrease。跨不同 source_policy 不能直接计算增减。

JSON 的 `sources[].counts` 记录各表行数、排除数、重复数、升级数和异常数，缺少的计数为 0。`kept` 按最终落盘的来源归属计数，inventory 和 protected 分别指完整快照与仅黄锁快照，first_seen 和 last_seen 分别计边界。`totals` 是各业务表最终行数。每个输入都计算 SHA-256 并检查 SQLite 结构，归档发布前复读完整性、外键、压缩内容及数量。读取期间发现输入列表或文件指纹变化时停止。归档先在输出目录内写入私有临时文件，校验完毕后以不可覆盖的硬链接原子发布，因此输出文件系统需要支持硬链接。

本地回归使用 `python -m unittest -v tests.test_extract_inventory_history`，所有数据库均由测试在临时目录内生成。
