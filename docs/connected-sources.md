# 统一数据源接入

## 运行配置

从 `requirements.txt` 安装依赖。SQL Server 还需要在平台主机安装 Microsoft ODBC Driver 18 和系统 ODBC 运行库。数据库统一使用由数据方提供的专用只读账号。平台进程应能通过机构批准的网络路线访问端点，VPN 路由仍由部署环境管理。

可在管理后台直接选择「新建端点」，填写协议、主机或服务地址、读取范围和只读账号。希望集中管理端点或预设私有 CA 时，可以将 `MEDFABRIC_SOURCE_ENDPOINTS` 指向服务账号可读、仅运维可修改的 JSON 文件。以下为集中配置示例。

```json
{
  "project-db": {"kind":"postgresql","name":"项目库","host":"db.example.org","port":5432,"ca_file":"/etc/medfabric/ca.pem","databases":["projects"],"scopes":["reporting"],"classification":"internal"},
  "data-bucket": {"kind":"s3","name":"数据文件","url":"https://storage.example.org","databases":["datasets"],"scopes":["incoming"],"classification":"internal"},
  "service-api": {"kind":"rest","name":"业务 API","url":"https://data.example.org/v1","scopes":["projects"],"classification":"internal"},
  "sftp-files": {"kind":"sftp","name":"共享文件","host":"files.example.org","root":"/shared/data","fingerprint":"SHA256:替换为实际主机指纹","scopes":["projects"]}
}
```

数据库 `kind` 还支持 `mysql`、`sqlserver`、`oracle`。按所选数据库填写数据库名或服务名和 Schema。Oracle 连接可在端点配置 `wallet_location`。数据库及 HTTPS 连接默认验证 TLS。仅本机回归测试可以在回环地址使用明文连接。SFTP 使用固定主机指纹和只读账号。

端点配置没有密码。发布时填入的密码或令牌保存在控制目录的 `connector-credentials/`，由平台服务账号读取。后台直接填写的端点随来源保存在私有配置中。集中配置的端点地址变化后，需要重新登记该来源。把该目录和远程快照作为私有运行数据维护。配置来源默认敏感，来源负责人确认范围后可设置 `classification`，现有字段名敏感分类规则优先。

## 平台操作

1. 在「数据资产 → 数据源管理 → 添加数据源」选择「外部数据源」。
2. 选择「新建端点」填写地址，或选择已有端点。填写账号、读取范围和刷新间隔。测试连接后可查看字段清单，再选表发布。
3. 发布完成后在资源目录或专业查询中选择逻辑表。数据源列表中可查看采集方式、上次成功时间或重新扫描。

REST 连接器使用 GET 集合接口。直接返回记录数组时，记录路径留空。返回 `{ "data": { "items": [...], "next": "token" } }` 时可设置记录路径 `data.items`、游标路径 `data.next`，以及源服务定义的游标参数名。刷新重新枚举完整集合，适合数据量在快照预算内的接口。当前支持无鉴权、Bearer、API Key 请求头和 HTTP Basic。自定义 API Key 请求头需先由运维在端点的 `api_key_headers` 中配置。

S3 和 SFTP 按登记目录枚举对象。快照读取现有文件解析器支持的格式。`sales/year=2026/month=01/...parquet` 和后续月份分区发布为同一个数据集，分区列进入目录。分片字段或分区字段不一致时，本次刷新失败，目录保留上次成功版本。

数据库首次预览可列出一个 Schema 的最多 800 个对象，发布时明确选择表。全选后可启用自动发布，让定期刷新把登记范围内的新表自动纳入目录。对象存储和 REST 快照受行数、大小与扫描时间预算约束，超出时提示缩小范围。数据库读取当前源数据。快照刷新失败时保留已发布目录，查询需在刷新成功后恢复。全量扫描成功后才根据缺失对象更新目录。
