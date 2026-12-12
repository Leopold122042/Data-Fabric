# 双节点联合计算试点

用户工作台 → 科研沙箱 → 跨机构联合计算。预览只登记方案，确认才访问两个节点。方案五分钟内一次有效。测试环境未配置远端时使用两个独立子进程，分别生成 40 行和 60 行合成记录。此模式下平台生成掩码密钥，只能用于演示。

## 节点约定

两个机构分别提供一个本地 SQLite 表或视图 research_input(x,y)，事先统一字段含义、时间范围、单位和入组条件。联合描述统计只读取 x。回归使用 x、y 同时有效的行。按行计算，不做跨机构身份匹配。单端最多读取一百万行，数值绝对值不超过 10 亿，四舍到千分位后按整数累计。超限直接失败。R² 和 RMSE 均为训练集指标。

每端部署 execution/federated_node.py，Python 3.12 标准库即可。用低权限账号启动，只允许读取本地数据和证书，审计库单独可写。配置及密钥放在代码仓库和静态目录之外，使用绝对路径。每对机构单独生成并安全分发同一份 32 字节随机密钥，文件内容为 64 个十六进制字符。密钥不能交给调度端。两个节点各自使用与主机名匹配的服务端证书，节点须信任客户端证书的 CA，并核对客户端叶证书 DER 的 SHA-256 小写十六进制指纹。

节点 A 的示例配置如下。节点 B 设置 site 为 B，替换本地地址、数据库、证书、密钥和审计路径。dataset 使用双方协商的不可变版本。来源范围或字段含义变化时更新版本。

```json
{
  "site":"A", "host":"10.10.1.11", "port":9443,
  "dataset":"study-v1", "methods":["summary","regression"],
  "source":"/srv/study/data.sqlite", "audit":"/var/lib/study/audit.sqlite",
  "pair_key":"/etc/study/pair.hex", "ca":"/etc/study/client-ca.pem",
  "cert":"/etc/study/a.pem", "key":"/etc/study/a.key",
  "client_sha256":"替换为平台客户端证书指纹"
}
```

在各节点运行 `python federated_node.py /etc/study/node.json`。节点只接受 POST /v1/compute 的固定计算请求，允许的时钟偏差为 90 秒。节点审计库记录任务随机数、时间及方法，同一随机数只能使用一次。

## 平台端

将 MEDFABRIC_FEDERATION_CONFIG 设为以下 JSON 文件的绝对路径并重启。users 填允许使用该项目的实际平台账户 ID。已配置远端时不会回退演示。双方需保留审计日志，通过平台任务的 nonce 关联节点日志。

```json
{
  "dataset":"study-v1", "label":"双机构研究", "x":"基线评分", "y":"随访评分",
  "methods":["summary","regression"], "users":["替换为授权账户ID"],
  "sites":{"A":{"name":"机构甲","host":"a.example.org","port":9443},
           "B":{"name":"机构乙","host":"b.example.org","port":9443}},
  "ca":"/etc/study/sites-ca.pem", "cert":"/etc/study/client.pem", "key":"/etc/study/client.key"
}
```

## 边界

两端用任务随机数和配对密钥生成相反的 HMAC 掩码，按模 2^256 合并计数、和、平方和与交叉乘积。平台按全局统计量拟合有截距的一元最小二乘模型。只有两端都成功才交付。平台记录任务状态，不保存原始行或单端向量。

方案假设两端诚实计算且不与平台串通。无法抵御一方提供虚假统计量、节点和平台合谋或通过多个汇总推断个人。没有最小人数限制或差分隐私。标准库 HTTP 服务用于隔离测试网络内的受控试点。上线前需要生产级服务托管、网络隔离、速率限制、密钥轮换、审计与独立安全评估。尚未实现可信执行环境或远程证明。
