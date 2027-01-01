# Huginn 单机服务器

适用 Debian 12、Ubuntu 24.04 等使用 systemd 的独立 Linux 主机，需要 Python 3.11+、本机磁盘和管理员权限。管理页面仅监听 `127.0.0.1:8765`，同机其他用户也可能访问，请使用可信主机。只运行一个管理服务，它已包含调度器。无需另起 `monitor.py`。

## 首次安装

从可信的、未混入个人数据的发行目录执行。安装脚本创建无登录权限的 `huginn` 用户，复制程序、默认清单和三个 systemd 文件。检测到已有用户、组、目标目录或同名服务文件会停止。**已有数据请跳到“升级与迁移”，不要删除原目录来重跑脚本。** 每一步成功后再继续。

~~~sh
sudo apt-get update
sudo apt-get install -y python3-venv
sudo sh deploy/install-files.sh
cd /opt/huginn
sudo python3 -m venv .venv
sudo .venv/bin/python -m pip install -r requirements.txt
sudo .venv/bin/python -m playwright install-deps chromium
sudo -u huginn -H env PLAYWRIGHT_BROWSERS_PATH=/var/lib/huginn/.cache/ms-playwright .venv/bin/python -m playwright install chromium
sudo -u huginn -H .venv/bin/python monitor.py --check --config /var/lib/huginn/sources.json
sudo systemd-analyze verify /etc/systemd/system/huginn.service /etc/systemd/system/huginn-backup.service /etc/systemd/system/huginn-backup.timer
sudo systemctl daemon-reload
sudo systemctl enable --now huginn.service
sudo systemctl start huginn-backup.service
sudo systemctl enable --now huginn-backup.timer
~~~

程序和虚拟环境归 root 管理。`/var/lib/huginn` 是服务用户的 HOME，存放 `sources.json`、`out/` 和浏览器缓存。`/var/backups/huginn` 单独存储快照。两处目录均为 0700，服务创建文件使用 0077 掩码。

**动态网页与人工验证**。安装和运行 Chromium 使用同一用户和缓存路径。服务启用私有临时目录，持久会话保存在 HOME 下。先试抓一个允许自动访问的动态页面，若沙盒无法启动，请核对系统依赖及非特权用户命名空间策略，勿关闭沙盒。`--service` 使用无头浏览器，可尝试复用该账户已保存的站点会话。SSH 网页隧道无法显示验证窗口。遇到验证时暂停该站，优先改用官方 RSS 或另配有受控桌面的运行环境进行[人工验证](MANAGE.md)。不要复制 Cookie。

如需邮件，在管理页配置凭证变量名，并由管理员将对应的 `HUGINN_MAIL_...` 变量写入 `/etc/huginn/mail.env`，每行 `变量名=值`，仅 root 可读，权限 0600。仅放当前使用的凭证，修改后重启管理服务。按机构要求管理此文件，避免将凭证写入命令行和仓库。

## 接入与验收

在个人电脑用管理员 SSH 账号建立隧道，将 `huginn-admin` 替换为服务器别名。不要在防火墙开放管理端口。

~~~sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 huginn-admin
~~~

打开 [管理页面](http://127.0.0.1:8765/)。首次正式启动默认暂停，先核对信源、测试抓取，再点“开始监测”。重启会保留原来的调度开关。关闭 SSH 隧道不会停服。

~~~sh
sudo systemctl status huginn.service
sudo -u huginn -H /opt/huginn/.venv/bin/python /opt/huginn/manage.py --health --out /var/lib/huginn/out
sudo journalctl -u huginn.service -u huginn-backup.service -n 60 --no-pager
sudo systemctl list-timers huginn-backup.timer
~~~

健康命令离线读取 `/var/lib/huginn/out/monitor/health.json`，每 30 秒更新。退出码 0 表示正常，1 表示暂停、没有启用的信源、待检查或覆盖退化，2 表示停止、故障、状态不可读或已过期（120 秒）。同目录 `operations.jsonl` 保存轮转日志。先对照管理页检查失败信源和磁盘空间。外部运维工具可检查退出码和最近一次备份结果。

服务就绪后发出 `READY=1`，每 30 秒发送 `WATCHDOG=1`。进程异常退出或 120 秒没有心跳，systemd 会在故障后等待 15 秒再重启。5 分钟内最多启动 5 次。触发限速后先查日志并修复，再执行 `sudo systemctl reset-failed huginn.service` 和 `sudo systemctl start huginn.service`。单站失败或主动暂停不会触发重启。`sudo systemctl stop huginn.service` 会发送 SIGTERM，给进程 90 秒清理资源。

## 备份与恢复

服务器本地时间每日 02:30 运行，关机错过时间后在定时器重新启用时补做一次。先核对 `timedatectl`。默认保留最近 14 份成功快照，手动运行也计数。**另存异地加密副本并定期试恢复**，本机备份无法抵御主机丢失。核对日志中的真实快照目录，替换下列示例值。

~~~sh
cd /opt/huginn
snapshot=/var/backups/huginn/huginn-20261231T070000123456Z-a1b2c3d4
sudo -u huginn -H .venv/bin/python backup.py verify "$snapshot"
sudo -u huginn -H .venv/bin/python backup.py restore "$snapshot" --dest /var/lib/huginn/rehearsal
~~~

恢复演练目标必须尚不存在，恢复后的调度暂停，生产目录保持原状。切换前先停止采集、MCP 和备份定时器，确认正在运行的备份已结束。保留原配置和输出目录，按[备份与恢复](BACKUP.md)核对快照、凭证及 AI 增量进度。切换后再次验证备份并重新启动定时器。

## 升级与迁移

升级前执行 `sudo systemctl start huginn-backup.service`，校验并异地保留快照。停服后保留旧代码，单独更新 `/opt/huginn` 下的代码和依赖，按需更新服务文件并运行 `sudo systemctl daemon-reload`。沿用 `/var/lib/huginn` 的配置与数据库，禁止用包内清单覆盖。跨主机迁移请从可信快照恢复到新目录，按上述步骤切换。检查文件归属、浏览器安装及调度开关。

**可选 MCP**。另装 `requirements-mcp.txt`，按[远程接入](REMOTE.md)配置独立只读进程。命令及 HTTPS 服务示例的数据库统一改为 `--database /var/lib/huginn/out/monitor/state.sqlite3`。服务账号禁用登录。使用 SSH 模式时给独立受限读取账号授予必要的父目录穿越及数据库只读权限，避免放开整个数据目录。管理端口始终仅通过管理员隧道访问。
