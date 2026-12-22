# CS2 发布与备份空间巡检

`scripts/storage_maintenance.py` 使用 Python 标准库。生产执行环境为 Linux、项目 Python 3.12 和已挂载的 `/proc`。不连接线上数据库，不停服务，不执行提取、恢复或部署。默认只读，输出一条 JSON 到 stdout，日志中含发布标识和文件摘要，请按运维日志权限保存。

## 先巡检

```bash
PY=/opt/cs2-inventory/venv/bin/python
CLI=/opt/cs2-inventory/current/scripts/storage_maintenance.py
"$PY" -I -B "$CLI"
```

只枚举 `/opt/cs2-inventory/releases/<40位小写十六进制SHA>` 与 `/var/lib/cs2-inventory/pre-deploy-<同格式SHA>`。可用 `--base-dir /绝对路径/app --state-dir /绝对路径/state` 指向隔离夹具。两个目录不能互相包含。应用目录下需要 `releases/` 和直接指向其中一个版本的 `current` 链接。

- 发布成功的输出中，`DEPLOYED_COMMIT` 对应 `current`，`OLD_RELEASE` 的目录名对应紧邻的前一稳定版本 `previous`。必须从已验收的发布记录取值。失败部署、回滚和重复解包均可能改变目录时间。
- `release.sh` 在切换前写入 **pre-deploy-新版本SHA**。恢复上一稳定版本需要保留 `releases/<previous>` 和 `pre-deploy-<current>`。脚本核对两版的入口文件、回滚脚本及上一版本的单元与这份备份是否逐字节一致。旧版预期 web/worker/schedule/cleanup 四个 service 与 schedule/cleanup 两个 timer，新版还应同时包含 extra-scan.service 与 extra-scan.timer。新旧版本可相邻，单缺一个新单元时跳过该备份。
- 以两份最新的可直接回滚的未压缩数据库为基准，保留文件 mtime 不早于第二份的所有完整副本，包括同一时间的副本及较新的压缩包。若当前回滚副本更早也保留。未压缩备份不足两份、当前回滚副本不是有效未压缩库或指定的回滚版本不完整时，整批禁止清理。
- 原始库 `cs2_inventory.db` 允许同名零字节 `-wal` 及其配套 `-shm`。非空 WAL、孤立 SHM、回滚日志、未知文件、链接、跨设备对象均跳过。脚本不会合并或截断 WAL。SQLite 以只读 immutable 打开，检查五张核心表、完整性和外键。单元检查基础结构及启动命令，实际回滚演练仍需在隔离环境执行。
- 已有压缩包仅识别 `cs2_inventory.db.gz` 与 `cs2_inventory.db.gz.meta.json` 同时存在、无原库及旁文件的组合。内存中逐份验证 gzip CRC、解压长度、SQLite、元数据 JSON 及已知摘要和长度字段。解压上限 512 MiB，与历史提取程序一致，最大镜像需预留两份内存。压缩库不计入两份直接回滚副本。脚本不主动压缩，不改写旧包。

## 提取程序交接

使用独立可信路径，例如 `/etc/cs2-inventory-storage.json`。仅允许 root 或执行用户持有且组及其他用户不可写的普通文件。建议 root 持有、模式 0600，在受控目录内先写临时文件，落盘后原子替换。不要把清单放入应用或状态目录。版本 1 的最小示例如下，示例摘要均需换成真实值。

```json
{
  "version": 1,
  "current": "3333333333333333333333333333333333333333",
  "previous": "2222222222222222222222222222222222222222",
  "backups": {
    "pre-deploy-1111111111111111111111111111111111111111": {
      "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "history_extracted": true
    }
  },
  "releases": {}
}
```

由主流程在用户授权的历史提取完成、结果已持久化且核对通过后，按**备份目录全名**写入记录。`sha256` 为提取程序实际读取的源文件全文件 SHA-256，小写 64 位。普通库使用 `cs2_inventory.db`，压缩库使用 `cs2_inventory.db.gz` 的压缩字节摘要，与 `extract_inventory_history.py` 的来源记录一致。`uncompressed_sha256` 仅供审计。确保提取前后摘要一致。不得把巡检输出直接转换为完成标记。未完成可省略该项或用 JSON 布尔值 `false`。脚本只信任这份外部证明，无法独立验证提取结果。每次发布需更新 current/previous。清单重复键、非法路径、过期 current 或格式错误会中止。

### 生成旧代码文件清单

可选的 `releases` 按完整 SHA 映射到该提交的 **相对 POSIX 文件名 → 小写 SHA-256**。只填经过审核允许回收的旧提交。未列出的版本一律跳过。下面的命令在可信工作副本的根目录运行，使用与 `package_release.sh` 相同的 Git 归档内容。输出为 `releases` 字段的值，可直接用 `manifest["releases"] = json.loads(stdout)` 合并。工具允许一个或多个完整 SHA，任一归档失败则不输出部分结果。勿从待清理服务器目录直接生成删除许可。

```bash
python3 -I -B scripts/release_manifest.py --repo . "$OLD_SHA_1" "$OLD_SHA_2"
```

只回收清单与归档逐文件匹配的版本。允许识别本解释器按归档源码生成的常规时间戳模式 `__pycache__`。出现额外文件、未识别缓存、链接、缺件或哈希差异时保留整版。无归档证据时可以只回收符合条件的备份。

## 预览与执行

```bash
MANIFEST=/etc/cs2-inventory-storage.json
"$PY" -I -B "$CLI" --dry-run --manifest "$MANIFEST"
# 核对保留对、每项操作和预计字节数后，才运行下一条。
"$PY" -I -B "$CLI" --apply --manifest "$MANIFEST"
"$PY" -I -B "$CLI" --dry-run --manifest "$MANIFEST"
```

`backup_count` 统计匹配名称的备份条目，`database_count`、`gzip_count` 分别统计独立的原库及压缩文件，`recoverable_count` 统计通过全部检查的备份，`rollback_ready_count` 只计可直接回滚的原库。Linux 挂载表若显示受管条目内部或自身存在挂载点，包括同设备绑定挂载，脚本停止处理。

`entries` 中 `keep` 为保留，`skip` 为不满足条件，`would_remove` 为候选，`blocked` 为整批阻断，`removed` 为已删除。`planned_bytes` 和 `removed_bytes` 按文件长度求和，不代表文件系统实际释放块数。退出码 0 表示完成，可能仍有跳过项。退出码 1 表示存在阻断或运行错误，2 表示参数错误。若遇到 `removal_started`，说明执行中断，需检查部分删除的目录。删除逐文件执行，不能原子撤销。不要追加递归强删。

## 每日自动化

建议先由 root 的 cron 每日在低峰做只读检查，并由现有日志采集监测非零退出码、`blockers`、跳过原因和备份数量。每份完整备份都要读库及计算摘要，应按实测 I/O 调整时间。例子使用服务器本地时间。

```cron
17 4 * * * /opt/cs2-inventory/venv/bin/python -I -B /opt/cs2-inventory/current/scripts/storage_maintenance.py --manifest /etc/cs2-inventory-storage.json --dry-run
```

CLI 对 `/opt/cs2-inventory/releases` 目录取得 Linux 非阻塞排他 flock。现有发布与回滚脚本没有自行取得此锁。自动 apply 前请让发布和回滚入口也用 `flock -n /opt/cs2-inventory/releases bash ...` 串行执行，或设置独占维护窗口。运行期间保持备份和发布目录静止。脚本会复核清单、链接、候选和保留文件，但无法防止不协作进程在最后一次检查和 unlink 之间写入。每日自动清理仍需要逐份提取确认、最新发布记录和显式 `--apply`。

在仓库根目录执行 `python -B -m unittest tests.test_storage_maintenance -v` 可运行独立临时目录测试。Linux 环境额外测试 flock 冲突。
