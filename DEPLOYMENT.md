# 服务器部署与版本约定

## 目标环境

- 部署目录：`/mnt/medfabric`
- Conda 环境：`medfabric`（`/home/fuwuqi/.conda/envs/medfabric`，Python 3.11）
- 服务端口：`8321`
- 模型服务：`http://114.212.173.201:8080/v1`
- 模型：`qwen3.8-flash-next-iq3_s`（OpenAI 兼容 Chat Completions）
- 模型密钥：服务器私有文件 `/home/fuwuqi/.config/medfabric/api.env`
- 自然语言查询可选模型：Qwen 或 DeepSeek Flash。DeepSeek 使用 `MEDFABRIC_DEEPSEEK_BASE_URL`、`MEDFABRIC_DEEPSEEK_MODEL`、`MEDFABRIC_DEEPSEEK_API_KEY` 和可选的 `MEDFABRIC_DEEPSEEK_TIMEOUT`，只配置在服务器私有 `api.env` 中。
- 数据目录：`/mnt/medfabric/work/demo-data`
- 控制目录：`/mnt/medfabric/runtime`

远端服务绑定服务器校园网地址 `114.212.171.117:8321`。防火墙只放行校园网段 `172.28.64.0/18` 和 `114.212.160.0/20`；应用层演示访问也使用同一白名单。校园网内直接打开：

- 用户工作台 `http://114.212.171.117:8321/user`
- 管理后台 `http://114.212.171.117:8321/admin`
- 课题展示 `http://114.212.171.117:8321/showcase`

SSH 隧道作为备用访问方式：

```sh
ssh -N -L 18321:127.0.0.1:8321 fuwuqi@114.212.171.117
```

保持隧道终端运行，在浏览器打开：
`http://127.0.0.1:18321/static/management/intake.html`

## 本机局域网演示

Windows 本地演示启动脚本 `start.bat` 和 `run_server.ps1` 默认监听 `0.0.0.0:8321`，并开启 `MEDFABRIC_DEMO_ALLOW_PRIVATE_NETWORK=1`。同一私有网络的其他设备可访问：

- 用户工作台 `http://<运行平台电脑的局域网IP>:8321/user`
- 管理后台 `http://<运行平台电脑的局域网IP>:8321/admin`
- 课题展示 `http://<运行平台电脑的局域网IP>:8321/showcase`

将 `<运行平台电脑的局域网IP>` 替换为运行服务电脑的局域网 IPv4 地址。局域网演示入口只接受私有 IP，且只为远端演示设备提供平台工作台身份；数据授权、敏感字段访问审批和查询执行校验仍由数据平面处理。不要将该演示服务配置为公网可访问。若局域网设备仍无法连接，检查运行服务电脑的防火墙是否允许 Python/Uvicorn 的专用网络入站连接，不要关闭整个防火墙。

远端只开放上述校园网段；不要把 8321 端口改为公网通用开放。校园网段变化时，需要同步更新 `deploy/medfabric-campus.conf` 和 `deploy/medfabric-campus-firewall.sh`。

## 后续更新流程

每次更新先在本地项目分支修改和核对代码，再按以下顺序部署：

1. 更新 `VERSION`，并在 `CHANGELOG.md` 中按版本记录改动和日期。
2. 将本地项目代码上传到 `/mnt/medfabric`；不上传 `.git/`、`.venv/`、`2080ti.txt`、密钥或演示数据，不覆盖远端 `runtime/` 和 `work/demo-data/`。
3. `environment.yml` 或依赖清单变化时，更新 Conda 环境；重启 `medfabric.service`。服务器使用用户级 Conda 环境目录；不要更改共享 Conda 安装目录权限。
4. 检查服务状态、启动日志、当前版本文件、校园网 HTTP 响应和数据目录，再记录部署结果。

新环境可用服务账号运行 `python install_skillhub.py --control-dir /mnt/medfabric/runtime`，安装平台支持的 SkillHub 包。命令验证压缩包版本和校验和。离线部署可另用 `--archives` 指定已下载的四个原始压缩包所在目录，文件名需为 `<skill-id>.zip`。

远端校园网入口由 `deploy/medfabric-campus.conf` 和 `deploy/medfabric-campus-firewall.service` 管理；安装防火墙脚本到 `/usr/local/sbin/medfabric-campus-firewall.sh` 后启用该 oneshot 服务，再重启平台服务。

服务器无法直接访问 Conda/PyPI 时，可在联网的开发机下载适配 Linux x86_64、Python 3.11 的 wheel 到临时 wheelhouse，安全传输后使用 `PIP_NO_INDEX=1` 和 `PIP_FIND_LINKS` 执行 `conda env create`；不要关闭 TLS 证书校验。

不要把服务器密码、SSH 私钥或令牌写入代码、版本记录、服务日志或上传包。只有在明确需要重置演示数据时才单独替换远端数据目录。

## 远端影像目录

- 用 4 级平台管理员打开「数据源管理 → 添加数据源 → 远端影像目录」。
- 为影像服务器准备一个对指定目录有读取权限的 SSH 账号，且源端需要 Python 3.9 或以上。把页面显示的平台公钥登记到该账号。平台私钥留在控制目录的 `security/imaging-ed25519`，公钥变更后可在源端撤销旧密钥。
- 默认连接配置包含肺科医院服务器及登记目录。其他经批准的服务器可通过私有服务环境变量 `MEDFABRIC_IMAGING_PROFILES` 添加，值为 JSON 数组，每项包含 `id`、`name`、`host`、`port`、`user`、`root`、`directory` 与经核对的 ED25519 `fingerprint`。目录必须在对应连接的登记范围内。
- 测试连接通过后登记，后台启动全量扫描。数据源列表显示进度、问题明细和每日扫描时间。已发布索引位于平台数据目录的 `managed-imaging/`，扫描进度位于平台控制目录的 `imaging/`。
- 影像索引保存受控标识、批次信息、分割配对及文件扫描统计。「格式统计」按已读取、系统附属、仅清单、失败与待处理分类。DICOM、NRRD、NIfTI 和 PNG 读取可查询的影像元数据，CSV、TSV 和 JSON 提取结构，DOC、DOCX、RTF 和 TXT 提取文档结构统计，ZIP 逐项读取已支持的成员文件。影像像素和文档正文保留在源端。
- 源端如使用仅允许指定命令的 SSH 公钥，更新平台后须同步下发本版本的影像读取程序，并保留已登记的扫描目录限制。

- 医学影像逻辑表和参照关系由索引发布到现有目录与「数据世界」。临床 DICOM 压缩预览在源端使用私有依赖目录 `~/.medfabric/imaging-libs` 中的 pydicom 和 pylibjpeg 解码器，预览只向平台返回所授权切片的 PNG。开放影像归档按已签名查询交付范围读取。

## 外部数据源

统一连接器的端点、依赖和后台操作见 [统一数据源接入](docs/connected-sources.md)。
