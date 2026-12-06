# 把私有仓库交给 Claude Code

仓库是 [1124W/eventdesk-v05-strategies](https://github.com/1124W/eventdesk-v05-strategies)。日常开发从 `main` 开新分支，已验证的 Windows 桌面版本在标签 `v0.5.2`。Claude 可以在自己的分支提交和推送，你在 GitHub 审阅后合并。下面以 Claude Code 网页版为例。

## 一次性授权

1. 登录能管理这个仓库的 GitHub 账号 `1124W`，然后用你自己的 Claude 账号打开 [Claude Code 网页版](https://claude.ai/code)，按页面提示连接 GitHub。
2. 打开 [Claude GitHub App 安装页](https://github.com/apps/claude/installations/new)，选仓库所有者 `1124W`，将仓库访问范围设为 **Only select repositories**，勾选 **eventdesk-v05-strategies**，确认安装。若已经装过，在 [GitHub 已安装应用](https://github.com/settings/installations) 的 Claude 项点 **Configure**，把这个仓库加入可访问列表并保存。
3. 返回 Claude Code，在仓库选择器选中 `1124W/eventdesk-v05-strategies`，起始分支选 `main`。看到这个私有仓库后即可发起任务。如果用组织账号且安装显示 **Request**，须由该组织有权限的人批准。普通 Claude 聊天中的 **Add from GitHub** 用于将文件作为聊天上下文，代码任务请从 Claude Code 发起。[Claude Code 官方入门](https://code.claude.com/docs/en/web-quickstart) · [普通聊天的 GitHub 集成](https://support.claude.com/en/articles/10167454-use-the-github-integration)

授权由 GitHub 页面完成，任务描述只需包含仓库、需求和验收条件。不要把 GitHub 令牌、服务器密码或交易所账户凭据贴给 Claude。

## 可以直接粘贴的第一条任务

> 请在 `1124W/eventdesk-v05-strategies` 从 `main` 开始，在本次任务分支提交更新。先读 README、`desktop/mfpi_source.py`、`desktop/seven_source.py`、`legacy_v05/bridge_core.py` 和 `tests/`。网站后台和 Windows 程序是两套系统，本仓提供桌面策略和原版订单账本，完整网站另行交接。
>
> 第一阶段请实现可离线验证的订单执行层。从有效期内的策略信号生成订单计划，按目标账户和策略决策持久去重，支持提交后状态未知、重启恢复、订单查询和对账。用模拟交易所实现端到端测试，包括相同信号重复到达、过期、多账户单独失败和提交超时后查单。保留现有 MFPI L2、七因子模型和原 v0.5.2 可执行文件作为基线。
>
> 平台目标为币安和 HiBT 的 10 分钟、30 分钟事件合约。请分别列出已由该产品正式接口文档证实的下单、权限与查单能力。缺文档的部分标出来，用模拟实现验收。现有两个策略都是 30 分钟。请在 PR 内写清设计、变更、运行测试的方法和仍需要的网站源码或平台文档，推送本次分支并给我草稿 PR。

## 以后的更新怎样进 GitHub

1. Claude Code 完成提交和推送后，在会话 **Changes** 查看改动。检查 PR 的目标是 `main`，来源是这次任务分支。在 **Create PR** 的选项中选 **Create draft PR** 创建草稿，也可以在 GitHub 的 **Pull requests → New pull request** 选择已经推送的分支。
2. 打开 PR 核对代码、测试结果和变更说明。还要调整时，让 Claude 在**同一分支**继续提交并推送，原 PR 会自动更新。确认后在 GitHub 点 **Ready for review**，然后按仓库规则 **Merge pull request**。
3. 下次独立任务从更新后的 `main` 开新分支。若 Claude 看不到库，查 GitHub App 的仓库范围。如果能读代码但推送失败，查 App 安装权限和目标分支规则。仓库可保持私有。[Claude Code 云端 Git 权限说明](https://code.claude.com/docs/en/cloud-environments#github-proxy)

## 用本机 Claude Code 的备选方法

本地已安装并登录 Claude Code 时，在 PowerShell 打开现有 D 盘项目。下面示例假设开始时工作区干净，已有 GitHub 写权限。

```powershell
Set-Location 'D:\事件合约生产开发_20261203\EventDesk-v0.5.2-strategies'
git status --short --branch
git switch main
git pull --ff-only
git switch -c claude/execution-service
claude
```

将上面的任务粘贴给 Claude，并说明使用当前分支。提交完成后可用 `git push -u origin HEAD` 推送，然后按上一节在 GitHub 建草稿 PR。本机写权限由登录 Git 的账号提供。Windows EXE 的构建和离线自检步骤见 [项目 README](README.md)。[Claude Code 本地入门](https://code.claude.com/docs/en/quickstart)
