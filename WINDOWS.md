# 在 Windows Server 上常驻运行 Huginn

适用于带本地账户管理功能的 Windows Server 2019 及以上独立服务器或成员服务器。使用 **64 位 Windows PowerShell 5.1**、Python 3.11+ 和本机 NTFS 磁盘。建议选择带桌面体验的服务器，便于需要时打开浏览器完成验证。请使用可信的专用主机，同机用户也可能访问回环管理页面。

| 任务计划程序根目录中的任务 | 行为 |
| --- | --- |
| Huginn | 无需登录，开机延迟 30 秒启动。进程失败后每隔 1 分钟重试，最多 5 次。取消默认 72 小时运行上限 |
| Huginn-Backup | 本地时间每天 02:30 在线备份，错过后由系统安排补跑，单次最长 2 小时。保留最近 14 份成功快照 |

两个任务各自忽略重复启动。管理进程自带采集调度，备份可与采集并行。不要另启 `monitor.py` 采集同一个库。

## 首次安装

**已有生产数据请看末尾的迁移步骤。** 原地更新信源可参考[本版升级说明](FRESHNESS.md)。 首装使用随包的信源清单。以下命令默认用提升权限的 Windows PowerShell，明确标为“专用账户”的步骤才切换用户。每步确认成功后再继续。

1. 在“计算机管理 → 本地用户和组”创建启用的普通本地用户 `HuginnSvc`，设强密码。只授予必要权限，确认未加入管理员或其他特权组，组策略允许“作为批处理作业登录”，没有待完成的首次改密。任务使用 Windows 密码登录模式，凭据由任务计划程序保管。脚本仅在注册时安全提示输入并传给本机系统接口，不把密码写入脚本、文件或命令行。轮换密码时要在该账号运行的各项任务属性中分别重新保存登录凭据。
2. 为所有用户安装 Python。将可信程序包解压至 `C:\Program Files\Huginn`，保留 `deploy\windows` 子目录。专用账户只需要读取和执行程序与虚拟环境。禁止非管理员修改程序、安装脚本及其父目录。核对本机脚本执行策略，按机构要求审核与签名。
3. 每个新开的 PowerShell 窗口先设置以下变量。更换路径时请同步调整后文命令。

~~~powershell
$app = 'C:\Program Files\Huginn'
$data = "$env:ProgramData\Huginn\Data"
$backups = "$env:ProgramData\Huginn\Backups"
$py = Join-Path $app '.venv\Scripts\python.exe'
Set-Location -LiteralPath $app
~~~

管理员创建虚拟环境并注册任务。以下以已安装 Python 3.12 为例。

~~~powershell
py -3.12 -m venv .venv
& $py -m pip install -r requirements.txt
.\deploy\windows\Install-Huginn.ps1 -UserName HuginnSvc -DataDir $data -BackupDir $backups -Initialize
~~~

脚本拒绝同名任务。`-Initialize` 要求数据和备份目录均未创建，使用仅专用账户可修改、管理员和系统可完全控制的目录权限，并将默认 `sources.json` 复制到数据目录。若安装中断，先检查已创建的目录和任务。请勿为重试而删除生产数据。程序、数据和备份目录须彼此独立，使用可信父目录下的本机绝对路径。可含空格及中文，请避开百分号、链接、联接点、网络盘和同步目录。不能用别的实例的备份目录，保留策略会清理旧快照。

**专用账户**安装浏览器并检查真实配置。可以从获准的桌面运行以下命令，输入专用账户密码后，在新窗口重新设置上述变量。

~~~powershell
runas.exe /profile "/user:$env:COMPUTERNAME\HuginnSvc" "powershell.exe -NoProfile"
~~~

~~~powershell
& $py -m playwright install chromium
& $py -B monitor.py --check --config "$data\sources.json"
~~~

Chromium 装在执行安装的用户配置中，确认与任务账户一致。仅使用静态页面和 RSS 时可跳过浏览器安装。收邮件前请让受信任的凭据管理工具向实际任务进程提供 [邮箱凭证变量](CHANNELS.md)。此脚本不保存邮箱令牌。个人桌面的临时环境变量不会随任务启动。

## 启动及验收

回到**管理员窗口**。注册后本次开机需手动启动一次。之后开机自动启动。若配置校验未通过，请先禁用两项任务，修复后重新启用。

~~~powershell
Start-ScheduledTask -TaskPath '\' -TaskName Huginn
Get-ScheduledTask -TaskPath '\' -TaskName Huginn,Huginn-Backup | Select-Object TaskName,State
& $py -B manage.py --health --out "$data\out"
$LASTEXITCODE
Get-Content -LiteralPath "$data\out\monitor\operations.jsonl" -Encoding UTF8 -Tail 20
~~~

等管理进程就绪后，使用服务器桌面的浏览器访问 [管理页](http://127.0.0.1:8765/)。若已启用受控 OpenSSH 管理连接，也可从个人电脑建立以下隧道，替换服务器别名后打开同一地址。**不要对外开放 8765 端口**。

~~~powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 huginn-admin
~~~

新库默认暂停，健康退出码 1 符合预期。先核对信源，测试一条静态和一条获准访问的动态页面，再点“开始监测”。重启保留调度开关。断开桌面或隧道后任务继续运行。安排维护窗口重启一次，核对无人登录期间的心跳、检查记录及备份时间。

健康命令读取 `$data\out\monitor\health.json`。正常每 30 秒刷新，超过 120 秒视为过期。可由独立运维软件定期读取退出码并报警。

| 退出码 | 处理 |
| --- | --- |
| 0 | 运行正常 |
| 1 | 暂停、没有启用的信源、待检查或采集覆盖下降，查看管理页的失败与等待原因 |
| 2 | 已停止、进程故障、状态不可读或过期，核对任务状态、轮转日志 `operations.jsonl` 和事件查看器 |

后台模式会检测调度循环长时间无响应并以失败码退出，交给任务计划程序重启。若整个进程冻结，进程内检测也可能失效。主动暂停或单个网站失败不会触发重启。重试耗尽时先检查凭据、批处理登录权限、端口占用、磁盘余量和目录权限，处理后再手动启动任务。

## 验收备份和排查失败

首次启动成功后手动触发一次，等任务完成再查结果。手动创建的快照也计入 14 份上限。

~~~powershell
Start-ScheduledTask -TaskPath '\' -TaskName Huginn-Backup
Get-ScheduledTask -TaskPath '\' -TaskName Huginn-Backup | Select-Object State
Get-ScheduledTaskInfo -TaskPath '\' -TaskName Huginn-Backup |
    Format-List LastRunTime,LastTaskResult,NextRunTime,NumberOfMissedRuns
$last = Get-ChildItem -LiteralPath $backups -Directory -Filter 'huginn-*' |
    Sort-Object Name -Descending | Select-Object -First 1
if ($last) { & $py -B backup.py verify $last.FullName }
~~~

同时核对 `LastRunTime` 是本次执行时间、任务已结束、`LastTaskResult` 为 0 且出现了匹配时间的新快照。失败时检查任务历史或“事件查看器 → 应用程序和服务日志 → Microsoft → Windows → TaskScheduler → Operational”。如未启用历史记录，可在任务计划程序中启用所有任务历史记录。核对磁盘、专用账户写权限、配置文件与 SQLite 库是否正常。确认没有正在运行的备份后，可在专用账户窗口前台运行同一命令查看具体报错。

~~~powershell
& $py -B backup.py create --config "$data\sources.json" --out "$data\out" --dest $backups --keep 14
~~~

快照含敏感资料，文件本身没有加密。另存一份到获准的加密异地存储，定期按[备份与恢复](BACKUP.md)在隔离目录试恢复。

## 需要人工验证时

后台 Chromium 可以尝试复用同账户保存的有效会话。再次要求验证时，该信源会暂停。后台任务无法显示可点击的验证窗口，管理页隧道也无法转发浏览器桌面。

1. 在管理页面点“暂停监测”，等检查全部完成。管理员执行以下命令。停止任务可能强制结束进程，确认 8765 端口、数据库与浏览器配置已释放再切换。

~~~powershell
Disable-ScheduledTask -TaskPath '\' -TaskName Huginn
Stop-ScheduledTask -TaskPath '\' -TaskName Huginn
~~~

2. 从有图形桌面的服务器会话，使用上面的 `runas` 命令进入**同一专用账户**，重新设置变量，前台启动。

~~~powershell
& $py -B manage.py --config "$data\sources.json" --out "$data\out"
~~~

3. 仅对允许自动访问的站点在管理页选“人工验证”，在弹出的专用 Chromium 中亲自完成。成功后按 Ctrl+C 退出前台管理进程。专用配置位于该账户的 `%LOCALAPPDATA%\WebGrab\profiles`。浏览器决定会话能否跨重启保留，避免复制 Cookie。
4. 管理员运行以下命令，再从管理页面恢复监测。

~~~powershell
Enable-ScheduledTask -TaskPath '\' -TaskName Huginn
Start-ScheduledTask -TaskPath '\' -TaskName Huginn
~~~

## 升级、迁移和移除

- 原地升级前先备份并校验，暂停监测，按上面步骤禁用并停止主任务。禁用备份任务并等正在进行的备份完成。另行停止使用该库的 MCP 服务。保留旧代码以便回退，更新代码及依赖后用专用账户检查生产配置。任务路径和参数未变时无需重注册，重新启用两项任务并启动主任务。
- 更换路径或移除时，先禁用并停止主任务，再禁用备份任务，等正在运行的备份结束后执行移除脚本。脚本仅移除有本项目标记的任务，保留账户、程序、配置、数据库、浏览器会话和备份。

~~~powershell
Disable-ScheduledTask -TaskPath '\' -TaskName Huginn-Backup
.\deploy\windows\Remove-Huginn.ps1
~~~

- 迁入已有实例时先将可信快照恢复到新的受限目录。把 `$data` 指向含 `sources.json` 和 `out\monitor\state.sqlite3` 的恢复目录，核对该目录及子项的专用账户修改权限。执行首次安装中的程序准备与账户配置，使用下列命令注册，**省略 `-Initialize`**。该模式不会重置现有目录的权限或配置。

~~~powershell
.\deploy\windows\Install-Huginn.ps1 -UserName HuginnSvc -DataDir $data -BackupDir $backups
~~~

- 迁往 [Linux](SERVER.md) 或容器时，可用相同的快照和恢复命令。在新环境安装 Python 依赖与 Chromium，重新配置凭据及站点验证。容器需把数据和备份分别挂载到持久存储。切换前停止旧实例，禁止双写。恢复后调度默认暂停，先检查资料与 AI 增量游标，再启动监测并验证新备份。

## 可选的远程只读 MCP

需要让个人电脑或其他 AI 通过 HTTPS 查询资料时，可单独注册 `Huginn-MCP`。它在开机约 60 秒后启动，采用与主任务相同的失败重试策略，固定监听 `127.0.0.1:8766`。请按[远程接入](REMOTE.md)另外配置同机反向代理、证书和访问控制，只转发 `/mcp`，不要对外开放 8766。

1. 确认正式库已建立。管理员执行 `& $py -m pip install -r requirements-mcp.txt`。首次接入在专用账户窗口执行下列命令，为客户端签发仅授权网页和订阅的凭证。将只显示一次的令牌保存到客户端密钥管理器。已有有效凭证可跳过签发。

~~~powershell
& $py -B ai.py key create desktop --database "$data\out\monitor\state.sqlite3" --channels web,rss
~~~

2. 管理员将示例域名换成实际入口，使用标准 HTTPS 端口。脚本检查资料库及相邻的 `state.sqlite3.mcp-keys.sqlite3` 文件，只注册 MCP 任务，不处理令牌、不安装代理，也不修改采集或备份任务。请勿与 `-Initialize` 一起使用。

~~~powershell
.\deploy\windows\Install-Huginn.ps1 -UserName HuginnSvc -DataDir $data -McpPublicUrl 'https://research.example.org/mcp'
Start-ScheduledTask -TaskPath '\' -TaskName Huginn-MCP
Get-ScheduledTask -TaskPath '\' -TaskName Huginn-MCP | Select-Object TaskName,State
~~~

3. 在 AI 客户端配置同一 HTTPS 地址及 Bearer 令牌，调用 `list_updates` 验收。更换域名或移除时，先禁用并停止 `Huginn-MCP`，再执行 `.\deploy\windows\Remove-Huginn.ps1 -McpOnly`。省略 `-McpOnly` 时移除脚本只处理主任务和备份任务。停用客户端时另外撤销凭证。
