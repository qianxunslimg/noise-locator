# noise-locator 协作规则

## 执行与账号

- 本仓库是 `qianxunslimg/noise-locator` 的个人项目。
- **禁止使用 Ligong、ligong CLI、qodercli、Qoder Worker 或相关 MCP 工具。** 不使用公司额度，不将任务转交公司账号或服务；由当前 Agent 直接完成。
- 本规则覆盖父目录中对 Ligong 的自动委派要求。
- 提交前核对工作目录、remote、分支、工作区和实际作者/提交者。个人身份为 `qianxunslimg <2511167079@qq.com>`，禁止继承公司 Git 身份；需要修正时仅修改本仓库配置。
- 推送目标仅为 `git@github.com:qianxunslimg/noise-locator.git`，推送前确认 SSH 身份属于 `qianxunslimg`。不得修改全局 Git 配置或公司 SSH 配置。
- 未经要求不提交或推送；用户明确要求推送后，完成验证再执行，不使用 force push。
- 这是个人项目；用户明确要求本轮完成后直接推送时，不套用公司仓库的夜间通知限制。

## 开发与验证

- 默认中文说明，新增业务注释和文档使用中文；提交使用英文 Conventional Commit 标题和中文详情。
- 修改前检查并保护已有改动。修复需有针对真实失败场景的回归测试。
- 保持 `firmware/`、`server/`、`tests/` 的职责边界，NL01 协议的 C/Python 定义必须一致。
- 电脑端运行、开发、测试优先使用仓库提供的 Docker Compose 流程；Termux 使用原生 Python；固件用固定版本 PlatformIO 编译。
- 模拟测试、主机测试、固件编译、真实硬件验收分别报告。不得把模拟分类结果写成真实楼层定位准确率。
- 不提交 Wi-Fi 密码、私钥、录音、个人环境文件或运行数据。

## Agent skills

- 问题追踪：GitHub `qianxunslimg/noise-locator`，见 [issue-tracker](docs/agents/issue-tracker.md)。
- 分诊标签：见 [triage-labels](docs/agents/triage-labels.md)；普通修复不自动创建 Issue。
- 业务定义与验证边界：见 [domain](docs/agents/domain.md)。
