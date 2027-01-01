# 备份与恢复

使用安装了 `requirements.txt` 的 Python 3.11 或更新版本，在 Huginn 程序目录执行。适用于本机和单机服务器，无需 MCP。建议每天备份一次，另存一份在获准使用的加密存储中。每次升级前再做一次备份。

## 1. 创建和验证

```sh
python backup.py create --config sources.json --out out --dest backups --keep 14
```

以上均为默认值。生产部署请按实际情况替换配置文件、输出根目录与备份目录。同一备份目录仅供一个实例使用。命令成功时输出新快照目录的路径，形如 `backups/huginn-20261231T070000123456Z-a1b2c3d4`。以下命令请替换为实际路径。

```sh
python backup.py verify backups/huginn-20261231T070000123456Z-a1b2c3d4
```

- `create` 读取指定的配置和 `out/monitor/state.sqlite3`。允许管理平台继续采集。SQLite 在线备份会纳入已提交的数据，包括尚在 WAL 中的内容。为了保持配置和库匹配，备份期间请避免手动替换配置。若检测到配置版本变化，本次备份会中止。
- 每份快照是一个完整目录，仅含 `sources.json`、`state.sqlite3` 和 `manifest.json`。清单记录格式版本、UTC 创建时间及 SHA-256 校验值。程序会验证文件、配置、SQLite 完整性及修订索引，成功后才将暂存目录重命名为正式快照。
- 每次成功新建后按创建顺序保留最近 14 份，可用 `--keep` 指定至少一份。仅清理同目录内名称、清单和文件符合约定的旧快照。多余文件、符号链接、改名或损坏的快照可能需要手动检查，建议同时监测磁盘余量。
- 命令成功返回 0，操作失败返回 1，参数错误返回 2。失败时查看标准错误并检查目录权限、空间、数据库占用或配置变动。请勿将在线数据库直接放入云盘同步目录。

**保护备份**。快照含邮件正文、邮箱地址、信源规则、凭证环境变量名、收信进度和监测记录，文件本身未加密。应使用受限的本地目录。备份不会读取邮箱凭证环境变量的值，也不包含浏览器 Cookie、用户配置目录、MCP 密钥库、服务环境文件、日志或导出报告。密钥和服务配置需按机构要求独立管理。同步前先核对目标位置与授权。校验值可发现文件意外受损，无法证明快照的来源，请只恢复可信快照。

Windows Server 建议使用本地 NTFS 短路径，预先限制备份和恢复父目录的访问权限，仅允许运行账号和获准管理员访问。避开目录联接、云同步占位文件及网络共享。计划任务使用 `python.exe` 和脚本的完整路径，重定向输出按 UTF-8 读取。迁移至 Linux 或 Docker 时，复制整份快照后先在目标环境执行 `verify`。Docker 将恢复父目录挂载到持久卷，`--dest` 指向卷内尚不存在的子目录。

## 2. 恢复到新目录

先确认原有管理服务、独立采集器、MCP 读取服务和定时备份的运行状态。切换生产目录前停止这些进程。保留原目录以便回退。单独演练恢复时可使用与生产环境隔离的路径和端口。

```sh
python backup.py restore backups/huginn-20261231T070000123456Z-a1b2c3d4 --dest recovered
python monitor.py --config recovered/sources.json --check
python manage.py --config recovered/sources.json --out recovered/out --port 8775
```

`recovered` 需是快照外尚不存在的目录。程序将文件复制到临时目录并重新验证，再将管理平台的定时检查设为暂停。最终生成 `recovered/sources.json` 和 `recovered/out/monitor/state.sqlite3`，原有库和快照均保留。管理平台启动后会重新生成离线报告。独立的 `monitor.py` 自带调度器，核对前请只使用 `--check`。

在 [本机管理页面](http://127.0.0.1:8775/) 确认调度已暂停，核对信源数量、最新资料、补查记录和邮箱设置。也可先离线试读。

```sh
python ai.py status --database recovered/out/monitor/state.sqlite3
python ai.py export --database recovered/out/monitor/state.sqlite3 --after-revision 0 --limit 1 --text-chars 0
```

正式切换时，将服务、MCP 客户端和备份任务指向同一份已恢复的数据。重新配置获准的邮箱凭证、浏览器验证和远程 MCP 密钥。

每次 `backup.py restore` 都会给恢复的资料库分配新的历史标识，并保留原数据和修订号。普通重启不会改变该标识。直接替换数据库文件无法触发这项保护。

**恢复旧库后，请重置相关 AI 客户端的增量游标。** 快照之后的修订号可能被重新分配，即使旧游标小于当前最大修订号，沿用旧进度也可能漏读或错配。暂停相关客户端，按资料库和授权范围清除对应的游标、分页进度、缓存、旧引用及索引。用 MCP 的 `get_status` 或 `python ai.py status` 取得新 `sync_id`，带此标识从修订号 0 全量同步并重新索引。恢复库在接续读取、翻页和按编号取文时会拒绝缺失或错误的同步标识。详见[增量读取说明](AI.md)。核对后再启动调度和定时备份，并验证一次新的备份。

恢复只能回到快照生成时的状态。之后已从网站撤下的条目或已从邮箱清除的邮件未必能重新取得。建议定期在隔离目录演练恢复，并将恢复步骤和恢复时间记录在本机运维文档中。
