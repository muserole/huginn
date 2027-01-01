# 从个人电脑或云端 AI 读取服务器上的 Huginn

在服务器运行 Huginn 后，个人电脑可以关机。只要服务器的监测进程还在运行，采集会继续。电脑上的 AI 重新连接后可用 `list_updates` 读取增量。云端定时任务若能连接 HTTPS 服务，也可以自行查询。

**入口在服务器管理页面的“资料库 → AI 接入”。** 选择 SSH 或远程 HTTPS 即可生成配置。页面只生成命令和配置，不会修改 SSH、签发令牌或开放网络服务。

| 选择 | 客户端需要 | 服务器需要 |
| --- | --- | --- |
| SSH，个人电脑优先 | 支持启动 stdio 子进程，有 OpenSSH 客户端和专用私钥 | POSIX 系统、OpenSSH、受限公钥和可读的资料库 |
| 远程 HTTPS，多个代理使用 | 支持 Streamable HTTP，允许设置 Authorization 请求头 | MCP 常驻服务、独立令牌、可信证书和 HTTPS 反向代理 |

两种方式可以同时使用。默认只开放网页和 RSS。两个客户端配置示例均使用 `huginn` 作为服务名。若同一个客户端需要同时保留两项，请分别改成 `huginn-ssh` 和 `huginn-https`，保留已有配置。每个定时任务独立保存进度，避免同时处理两次相同来源。

**使用常驻服务时**，请先按 [Windows](WINDOWS.md) 或 [Linux](SERVER.md) 指南安装。下文示例使用项目内默认路径。按 Linux 服务指南安装后，所有资料库和凭证操作请明确指定 `--database /var/lib/huginn/out/monitor/state.sqlite3`，并同步修改 MCP 服务示例。Windows 默认路径是 `C:\ProgramData\Huginn\Data\out\monitor\state.sqlite3`。仅授予必要的目录穿越和文件读取权限，不共享整个数据目录。Windows 上的远程 HTTPS 读取进程需单独部署。

## 一、在服务器准备资料库

以下命令假定 Linux 服务器上项目路径为 `/opt/huginn`，使用 Python 3.11 或更高版本。域名、用户名和路径都应按实际情况替换。升级前请先备份原有的 `sources.json` 和 `out/`。使用已安装的虚拟环境时，跳过创建步骤。

```sh
cd /opt/huginn
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-mcp.txt
python manage.py
```

运行一次新版管理平台即可创建或升级 `out/monitor/state.sqlite3`。需动态抓取的服务器还要按[管理指南](MANAGE.md)安装 Chromium。涉及人工验证时，需要能访问服务器图形桌面。本指南中的 MCP 只负责读取已有资料，不会触发抓取。

如需从电脑管理远端信源，可使用已有的**管理员连接**在电脑上执行下列命令，再访问 [本机转发的管理页面](http://127.0.0.1:8765/)。将 `huginn-admin` 换成自己的管理账号别名。专用 MCP 密钥不允许此类转发。请始终将管理端口 8765 留在回环地址。

```sh
ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 huginn-admin
```

如先体验演示，在服务器用 `python manage.py --demo`，后面与资料库有关的命令都加 `--database /opt/huginn/out/console-demo/state.sqlite3`。管理页面生成的命令已指向当前资料库。正式和演示使用独立配置及凭证。

## 二、SSH 方式

适合能在电脑上启动本地程序的 AI 客户端。无需开放额外 HTTP 端口，客户端连接时由 SSH 启动服务器上的只读进程。

1. 在电脑上准备一对专用 SSH 密钥，私钥保存在电脑或密钥代理中。带口令的密钥应先解锁到客户端可用的 SSH 代理。向管理员独立核对主机公钥指纹，并将已核实的主机密钥登记到 `known_hosts`。客户端严格检查主机密钥。
2. 在服务器准备仅用于此用途的账号，例如 `huginn-reader`。它需要能执行项目虚拟环境的 Python、读取项目代码和指定 SQLite 数据库，并有权进入各级父目录。限制其对凭证文件、浏览器资料和信源配置的访问。保持 OpenSSH 的目录权限检查，专用账号仅允许对应的受限公钥登录。
3. 在服务器管理页切换到 SSH，复制“专用公钥限制前缀”。也可从服务器项目目录执行下面第一条命令。若仅允许部分信源，用第二条替代第一条。使用相同的服务器环境生成前缀，配置中包含绝对路径。

```sh
python ai.py config --ssh-restriction
python ai.py config --ssh-restriction --channels web --source "S10 · M07 · BIS · 季度评论"
```

4. 由管理员把生成的完整前缀、一个空格和**公钥**追加到专用账号的 `~/.ssh/authorized_keys`。保持一行，保留其他有效记录，避免同一把公钥又通过不受限的条目生效。示意格式如下，请用实际生成值替换。

```text
restrict,command="/opt/huginn/.venv/bin/python /opt/huginn/ai.py serve --database /opt/huginn/out/monitor/state.sqlite3 --channels web,rss" ssh-ed25519 <专用公钥内容> huginn-reader
```

5. 在个人电脑的 `~/.ssh/config` 添加专用别名，修改主机、端口、账号和密钥路径。客户端传递固定标记 `huginn-mcp`，服务器根据公钥执行预先指定的程序。读取范围由服务器的强制命令固定。

```sshconfig
Host huginn-reader
    HostName research.example.org
    Port 22
    User huginn-reader
    IdentityFile ~/.ssh/huginn_reader
    IdentitiesOnly yes
    StrictHostKeyChecking yes
    BatchMode yes
```

6. 在页面填写该别名，点“生成配置”，复制“配置 AI 客户端”里的 JSON。若不用界面，在项目目录执行 `python ai.py config --ssh huginn-reader` 可生成同一配置。把服务项合并到客户端，重新加载后检查四个工具。电脑无需安装服务器端 Python 依赖。

停用 SSH 访问时，管理员应撤销对应公钥，并结束该账号已有的 MCP 会话。删除公钥只会阻止下次连接。

## 三、远程 HTTPS 方式

使用带独立 Bearer 令牌的无状态 Streamable HTTP。选择机构获准的域名或 VPN 内的 HTTPS 入口。客户端必须能访问该地址、验证证书并设置请求头。本版未实现 OAuth 交互登录，仅支持 OAuth 的客户端不能直接使用此配置。

### 1. 创建专用令牌

在服务器的另一个终端进入项目目录，激活虚拟环境。每个客户端签发独立凭证。以下第一条按默认范围授权，第二条示例只允许读取指定信源。有效期默认为 90 天，可指定 1 至 365 天。

```sh
python ai.py key create desktop
python ai.py key create research-task --channels web,rss --source "S10 · M07 · BIS · 季度评论" --days 30
```

每次成功后只在终端显示一次原始令牌。将其保存在该客户端的密钥管理器，或通过受信任的启动环境提供 `HUGINN_MCP_TOKEN`。不要把它写入网址、聊天消息、版本库或反向代理配置。服务端只保存令牌摘要和授权信息，默认位置为 `out/monitor/state.sqlite3.mcp-keys.sqlite3`，POSIX 文件权限为 600。以能读取该凭证库的专用服务用户运行 HTTP 进程。不要公开、共享或同步此目录。

渠道 `patrol`、`followup`、`mail` 分别代表 AI 巡查、补查和普通邮件，只有加到命令中才会开放。对邮件可用 `--source` 限定已获准的专用邮箱信源。信源名称为精确匹配，可重复提供。没有指定名称时覆盖获准渠道的所有历史资料，包括已停用和已删除的信源。授权过的名称不要挪作他用。

### 2. 启动服务并配置反向代理

```sh
python ai.py http --public-url https://huginn.example.org/mcp
```

服务固定监听 `127.0.0.1:8766`，可用 `--port` 调整端口。反向代理需要位于同一台服务器并能访问该回环地址。参数 `--public-url` 声明受信任的外部入口，域名和证书需另外配置。省略该参数仅用于本机 HTTP 联调，不能用此模式对外转发。HTTP 进程与采集进程可同时运行，采集仍由 `manage.py` 或 `monitor.py` 单独负责。

- **常驻运行**可参考 [systemd 服务示例](deploy/huginn-mcp.service.example)。按实际用户、虚拟环境路径、数据库路径和域名修改，作为独立服务运行。手动进程和 systemd 实例不可同时占用相同端口。
- **HTTPS 代理**可参考 [Caddy 配置示例](deploy/Caddyfile.example)。将示例域名替换为与启动参数一致的域名，使用有效证书。只转发精确路径 `/mcp`，保留外部 Host、Authorization、Accept 和 MCP 协议头，代理应覆盖写入可信的 `X-Forwarded-Proto: https`，不要相信客户端自报的协议。Caddy 的 HTTPS 反代默认会处理该请求头。
- 禁止转发管理端口、信源清单、数据库及其他文件。建议按机构要求使用 VPN、来源白名单和请求频率限制。请勿在代理日志中记录认证头、查询词或响应正文。

### 3. 配置客户端

在“AI 接入 → 远程 HTTPS”填写实际地址生成配置，或运行 `python ai.py config --http-url https://huginn.example.org/mcp`。支持 `httpUrl`、`headers` 和环境变量展开的客户端可用下面的结构。

```json
{
  "mcpServers": {
    "huginn": {
      "httpUrl": "https://huginn.example.org/mcp",
      "headers": {
        "Authorization": "Bearer ${HUGINN_MCP_TOKEN}"
      }
    }
  }
}
```

若客户端使用 `url`、`type` 或专门的密钥设置界面，按其要求选择 Streamable HTTP。确认客户端会替换占位符。只在已确认归属的域名上使用凭证。

### 4. 检查与撤销

```sh
python ai.py key list
python ai.py key revoke desktop
```

撤销或过期后，下一个 HTTP 请求即被拒绝，其他凭证仍然有效。在途请求可能已读取数据。轮换时先用新名称创建令牌，确认新配置有效后再撤销旧凭证。HTTP 进程在标准错误中记录调用时间、凭证名和工具名，不在调用记录中写入令牌、检索词或正文。

## 四、验证和常见问题

连接后，先让 AI “列出 Huginn 工具，用 get_status 核对状态，带返回的 sync_id 检索最近 3 条资料。选一篇有正文的记录，用返回的编号与修订号读取，注明机构、原始链接和资料类型”。应能看到 `get_status`、`search_documents`、`get_document`、`list_updates`。工具参数和增量翻页见 [AI 使用指南](AI.md)。

| 现象 | 检查项 |
| --- | --- |
| SSH 无法连接或输出协议错误 | 核对别名、主机指纹、私钥是否已解锁、强制命令绝对路径和数据库读取权限。终端启动脚本不能向标准输出打印欢迎语 |
| HTTP 401 | 核对 Authorization 请求头、令牌是否过期或被撤销，确认客户端已替换环境变量 |
| HTTP 403 或 421 | 外部域名和端口、Host、Origin 及代理设置的 X-Forwarded-Proto 必须与服务配置匹配 |
| 浏览器直接打开地址出现 405 | 此服务只接受 MCP POST 交互，不提供普通网页、长连接 GET 或会话删除接口 |
| 查询为空 | 查看 `get_status` 的授权范围采集结果和心跳时间，再核对渠道、实际数据库和演示标识。监测暂停时仍可读历史资料 |
| 提示同步标识失效 | 无参调用 `get_status`，确认资料库和授权范围。清理旧游标、缓存及引用，以新 `sync_id` 从修订号 0 重新同步 |

远程接口只能读取指定范围，不提供任意 SQL、修改信源、删除资料或触发抓取的工具。AI 客户端若另有文件或终端权限，应独立控制。向云端模型提供资料前，请按机构要求核准数据范围。
