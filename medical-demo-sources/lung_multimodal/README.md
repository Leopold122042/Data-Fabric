# 肺结节多模态合成数据的逻辑表配置

配置对应 [GitHub 数据目录](https://github.com/chenjiale0171/data-fabric-change-demo/tree/main/lung_multimodal)，包括 16 张表的业务名称、75 个字段定义和 19 条关联。原始数据、账号、授权和运行库均不随配置迁移。

在支持 GitHub 目录接入的平台版本（本机 0.2.10）中，先按 catalog.json 的 source 设置扫描并发布同一目录。已配置的本机无需重复操作。拉取 Git 提交不会自动改变运行库。

在仓库根目录用平台 Python 环境执行以下命令，将 folder_xxx 替换为目标平台的目录任务编号。默认管理目录为 runtime，数据目录为 work/demo-data，可通过 --control 和 --data 指定。脚本用于本地 demo 环境。

```sh
python medical-demo-sources/lung_multimodal/restore.py folder_xxx
python medical-demo-sources/lung_multimodal/restore.py folder_xxx --apply
```

第一条仅核对，第二条写入。恢复会设置表的业务名称，保留原有权限。目录内容变更、表结构不匹配或人工字段定义冲突时停止。跨院编号、检验编码和文档归属关联只在已核验版本成立。源数据变化后需重新核对机构、编码与文档类型。
