# S002 循环任务

- [x] spec/design 与 H01–H08 验收条件。
- [x] Loop 1：严格模型、公共配置、版本和快照；先 Red，再 Green。
- [x] Loop 2：变量渲染与 URL/JSON/Header 契约；先 Red，再 Green。
- [x] Loop 3：授权密钥注入、鉴权和版本锁定签名；先 Red，再 Green。
- [x] 本地全回归与 HTTP 契约验证；结果见 `docs/poc/S002-validation.md`。
- [x] 打包与隔离安装 wheel 后的 167 测试回归；更新追踪和 [PR #1](https://github.com/chkch/PTS/pull/1)。

Linux/macOS CI 的实时状态以 PR checks 为准；本地验证完整记录见 `docs/poc/S002-validation.md`。
