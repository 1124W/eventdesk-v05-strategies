# EventDesk Guard 主服务器

**仅模拟研究。新训练模型未通过 2026 年 9–11 月留出测试，562 笔净亏 1.45 U。请勿跟单。** 新模型只记录影子评分，不能发单。Guard 下的模拟开仓信号来自已有的 BTC、ETH 两个 AQT 30 分钟模型。选用它们参考了已知历史结果，后续表现需要新的数据验证。

这份 ZIP 用于 Linux 主服务器。主服务保存模拟账本、运行 Guard 风控并接收 V7 节点心跳。主服务不派发实盘交易，子服务器不运行模型。部署包仅保留两个 AQT 30 分钟子模型及其评分历史和新训练的影子模型，不含其他策略权重、旧回测数据库、子服务器、浏览器采集或交易凭证。保留的 `resonance.py` 供旧版账本设置兼容使用。不要导入旧卷。新实例使用独立账本，历史订单留在原实例上。

## 首次部署

主机需要 Bash、Python 3、unzip、Docker Engine 及 Docker Compose 插件 v2.20 或更新版本。需能访问镜像仓库和币安公开行情源 fapi.binance.com。精简主服只用 Python 标准库。先检查服务器已启用时间同步。将 ZIP 上传到主机当前目录，用可以操作 Docker 的用户执行。将解压目标换成一个未使用的目录。

```bash
docker compose version
timedatectl status
mkdir guard-release
unzip eventdesk-guard-master.zip -d guard-release
cd guard-release/eventdesk-guard
sha256sum -c SHA256SUMS
bash deploy.sh
bash deploy.sh ps
curl -fsS http://127.0.0.1:18000/admin/ -o /dev/null
```

首次部署会创建权限为 600 的 `deploy/guard/.env`，其中包含随机初始密码和集群令牌。仅在私有终端用 `grep '^ARC_INITIAL_PASSWORD=' deploy/guard/.env` 查看初始密码。账户为 `admin`。登录后修改密码。再次运行启动脚本会沿用现有配置和账本，修改环境文件里的初始密码不会重置已有账户。请单独保管配置备份。

两个端口默认只绑定主机回环地址。管理员在自己的电脑运行以下命令，替换 SSH 用户名和服务器地址。保持该会话打开。

```bash
ssh -N -L 18000:127.0.0.1:18000 user@server
```

在本机打开 [管理台](http://127.0.0.1:18000/admin/)。手机浏览器同样使用 `/admin/`。需要修改初始密码时可在 [旧移动页](http://127.0.0.1:18000/ios/) 操作。旧移动页仅保留账户兼容功能，不支持管理 Guard，旧策略和手动开仓请求会被拒绝。本机 18000 被占用时可以将命令左侧端口换成 28000，同时调整浏览器地址。服务端端口冲突时，在 `deploy/guard/.env` 修改 `GUARD_PORT` 或 `GUARD_IOS_PORT` 并再次启动。独立移动端入口默认位于服务器回环 18001。

新账本默认关闭自动开仓，每笔模拟投入固定为 1 U。先在「策略」查看「AQT 30 分钟 · Guard 风控」的评分、方向和拦截原因，核对首页指数价的更新时间及账户风控。

1. 在「策略」勾选「允许 AQT 30 分钟模拟开仓」。
2. 在「账户设置」启用「模拟盘自动开单总开关」，点击「保存账户与风控设置」。
3. 两个开关均启用后从下一完整分钟起评估。在「订单」页按「AQT 30 分钟 · Guard 风控」筛选。关闭开关后仍会结算已有持仓。

首次启动时，每个币种会分批拉取约 1.2 万至 5.4 万根永续分钟线，补齐 AQT 过去 28 天的评分。此后按分钟更新，保留最近 100 天的双币观测记录（账本表 `guard_observations`）。关闭模拟开仓仍会记录观测。首次预热可能跨过多根分钟线，服务不会补下已错过的订单。

模型只用已收盘的永续分钟线，信号形成后留出一整分钟，模拟入场与到期使用币安指数分钟开盘价。若任一币种行情不完整，或评估完成时已过目标分钟起点 15 秒，当前信号不会开仓。服务健康检查只判断进程与页面能否响应，不能证明有可用信号、策略盈利或能用于实盘。

## 用新行情独立核对

在解压后的主目录运行只读统计。脚本不启用任何开关，不写账本。

```bash
bash deploy.sh exec -T backend python /app/server/guard_forward.py
```

第一组为留存时段内 AQT 实际已结模拟单，第二组用两币在 15 秒窗口内都完成的记录，独立回放未通过测试的新模型。影子回放包含开关关闭期，不会发送订单。若有到期缺价，将报告首个阻断时刻。观测记录滚动保存 100 天，建议在部署之初就记下起始时间，并于 90 天结束时记录结果。期间保持模型、阈值、赔率与风控规则不变，以免用同一组数据反复调参。健康检查通过不代表行情覆盖完整，请同时核对准时分钟数。

## 旧版切换与备份

旧版默认 8000、8001，Guard 默认 18000、18001。二者可同时运行。先完成新实例验收，暂停旧版自动策略，等待旧仓位全部结算。停旧版前，在原 GitHub V7 的 `event-paper` 目录执行下列命令，按旧实例的实际 Compose 项目名和配置启动方式调整。如果旧版本另有实盘、浏览器或其他数据卷，需按原部署清单另行备份，**下面仅针对 GitHub 模拟版的单一 `/data/paper` 卷**。

```bash
set -eu
umask 077
backup="$HOME/eventdesk-backup-$(date +%Y%m%d-%H%M%S)"
mkdir "$backup"
cp -p .env "$backup/old.env"
cid=$(docker compose ps -q arc-backend)
test -n "$cid"
image=$(docker inspect -f '{{.Image}}' "$cid")
docker compose stop
docker run --rm --network none --volumes-from "$cid:ro" --entrypoint /bin/tar "$image" -C /data/paper -czf - . > "$backup/paper.tar.gz"
tar -tzf "$backup/paper.tar.gz" | grep -E '(^|/)ledger\.sqlite$'
```

保留原项目目录和原数据卷。若暂不切换或备份失败，在旧目录执行 `docker compose start` 恢复原服务。备份包含账本及会话等数据，请限制读取权限并加密保存。

若使用同机 HTTPS 反代，将原管理台上游改为 `http://127.0.0.1:18000`，保持原 Host，覆盖传入的 `X-Forwarded-Proto` 为 `https`，保留 `/admin/`、`/ios/` 和 `/cluster-agent/heartbeat` 路径。独立移动端域名可指向 18001。容器中的反向代理无法通过自己的 127.0.0.1 访问宿主机回环端口，需在宿主机反代或使用受控的内部网络。避免把后台 HTTP 端口直接发布到公网。

回滚到旧版时先暂停 Guard 并等待模拟单结算，在新版解压目录运行 `bash deploy.sh stop`，回到原版目录运行 `docker compose start`，把反代和节点配置恢复为原值。两个实例账本独立，回切不会合并订单。不要删除数据卷。

## 后续更新、日志和回退

ZIP 根目录支持以下操作。每次更新前先关自动开仓、清空未结算仓位并备份。

```bash
bash deploy.sh ps
bash deploy.sh logs --tail 100 backend
bash deploy.sh exec -T backend python -c "import urllib.request as u;print(u.urlopen('http://127.0.0.1:18746/api/health',timeout=4).read().decode())"
```

Guard 更新前在旧 Guard 解压根目录做离线快照。快照命令以只读方式挂载停止的后端容器数据卷。

```bash
set -eu
umask 077
backup="$HOME/guard-backup-$(date +%Y%m%d-%H%M%S)"
mkdir "$backup"
cp -p deploy/guard/.env "$backup/guard.env"
cid=$(bash deploy.sh ps -q backend)
test -n "$cid"
image=$(docker inspect -f '{{.Image}}' "$cid")
bash deploy.sh stop
docker run --rm --network none --volumes-from "$cid:ro" --entrypoint /bin/tar "$image" -C /data/paper -czf - . > "$backup/paper.tar.gz"
tar -tzf "$backup/paper.tar.gz" | grep -E '(^|/)ledger\.sqlite$'
```

将更新 ZIP 解压到新目录。切换到新解压根目录，用 `sha256sum -c SHA256SUMS` 验证，再执行 `cp -p "$backup/guard.env" deploy/guard/.env` 和 `bash deploy.sh`。固定 Compose 项目名 `eventdesk-guard` 会沿用 Guard 卷。**不同 Guard 版本共享一个项目与卷，请勿同时启动。** 若新版启动失败且账本结构兼容，在旧 Guard 解压目录执行 `bash deploy.sh` 即可重建旧镜像。若数据库已发生不兼容迁移，保留当前卷并在隔离环境用离线副本及对应旧版进行恢复演练，不要覆盖原卷。

## 子节点

本包保留 GitHub 版的心跳监控，不带子服务器程序。主服务换新地址或生成新令牌后，已部署的 V7 子节点需要同步 `ARC_MASTER_URL` 与 `ARC_CLUSTER_TOKEN`。在子机原 `event-paper-worker/.env` 将前者设为主机可达的 HTTPS 根地址，后者私下复制自主机 `deploy/guard/.env`，并保留唯一 `ARC_WORKER_ID`。只做本机验证时可跳过节点切换。

```bash
# 在每台子机的 event-paper-worker 目录内执行
bash deploy.sh
docker compose ps
curl -fsS http://127.0.0.1:18750/health
```

检查主服务的「主从集群」是否持续收到心跳。子节点换址不涉及账本迁移。

## 从 GitHub 分支构建

在仓库的 `event-paper` 目录运行 `python3 deploy/guard/pack.py ../eventdesk-guard-master.zip`。目标文件必须尚不存在。打包脚本仅复制白名单文件并生成 `SHA256SUMS`。可在 Python 3.11 环境运行 `python3 -B deploy/guard/test_pack.py`，验证临时解压后的 HTTP 服务、模拟账本和心跳。直接从源码部署此模式请用 `bash deploy/guard/deploy.sh`。源码根目录的 `deploy.sh` 仍是原版入口，只有精简 ZIP 根目录的 `deploy.sh` 会启动 Guard。
