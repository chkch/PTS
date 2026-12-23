# D05 迁移设计

`poc/native-executor` 移至 `runner/`，新模块路径为 `github.com/chkch/PTS/runner`。协议中 go_package 更新为对应 runnerpb；生成器沿用 protoc 35.1、protoc-gen-go 1.36.10 与 protoc-gen-go-grpc 1.6.0。保留依赖版本与 go.sum，不顺带升级。

受影响 Make 入口和 PostgreSQL 部署用例同时调整工作目录。历史 POC/评审记录保留当时路径，新的 Runner README 提供现行入口与旧目录映射。旧路径不留转发副本，避免两个执行入口漂移。

变更只触及布局、导入与代码生成选项。比较生成前后的规范化 FileDescriptorProto（只去掉 go_package）来验证传输契约不变，随后用现有测试验证授权、监督、停流、数据集和证书能力。
