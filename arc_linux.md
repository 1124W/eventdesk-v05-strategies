# 弧线 ARC V7 · Linux 部署与运维

本说明适用于分支中的模拟盘监控版。主服务运行交易模拟、策略、管理台和移动网页。Worker 独立上报运行状态，主服务按节点 ID 记录最近一次心跳。

| 部署目录 | Compose 服务 | 默认本机入口 |
| --- | --- | --- |
| [event-paper](event-paper/) | `arc-backend`、`arc-gateway` | 管理台 `http://127.0.0.1:8000/admin/`，移动端 `http://127.0.0.1:8000/ios/` |
| [event-paper-worker](event-paper-worker/) | `arc-worker` | 节点状态 `http://127.0.0.1:18750/` |

## 运行环境

在每台 Linux 主机上确认 Docker Engine 和 Compose 插件可用。Ubuntu 安装步骤见 [Docker 官方指南](https://docs.docker.com/engine/install/ubuntu/)。

```bash
docker version
docker compose version
```

## 主服务

从仓库根目录进入主服务目录。首次安装时创建配置，升级时沿用原有的 `.env`。

```bash
cd event-paper
umask 077
test -f .env || cp .env.example .env
```

在 `.env` 中填写以下值。

| 变量 | 用途 |
| --- | --- |
| `ARC_INITIAL_PASSWORD` | 创建新账本时为 `admin` 设置的密码。已有账本沿用原密码。 |
| `ARC_CLUSTER_TOKEN` | 开启集群监控时，填写用 `openssl rand -hex 32` 生成的随机值，子节点使用同一值。留空时可独立运行模拟盘。 |
| `ARC_PORT`、`ARC_IOS_PORT` | 网关与独立移动端的本机端口，默认分别为 8000 和 8001。 |

从 Pro5 升级时，将新增的 `ARC_CLUSTER_TOKEN` 加到原有配置中。保持 Compose 项目名和数据卷一致，以便继续使用已有模拟账本。节点记录单独存放于数据卷中的 `cluster.sqlite`。

```bash
bash deploy.sh
docker compose ps
```

登录管理台，打开「主从集群」。首次上报前页面显示「等待子节点首次上报」。

跨主机运行时，将自己的 HTTPS 域名反向代理到主服务本机网关。将 `ARC_ADMIN_ORIGIN` 和 `ARC_IOS_ORIGIN` 设为对外 HTTPS 来源，将 `ARC_ALLOW_HTTP` 和 `ARC_TRUST_DYNAMIC_ORIGIN` 设为 `0`。反向代理应保留原始 Host，并转发 `/admin/` 下的请求。配置变更后重新运行 `bash deploy.sh`。

## 子节点

在子节点主机上从仓库根目录运行。

```bash
cd event-paper-worker
umask 077
test -f .env || cp .env.example .env
```

编辑子节点的 `.env`。

| 变量 | 填写方式 |
| --- | --- |
| `ARC_MASTER_URL` | 主服务的 HTTPS 地址，例如 `https://paper.example.com/admin`。替换为自己的域名。 |
| `ARC_CLUSTER_TOKEN` | 与主服务的集群配置一致。 |
| `ARC_WORKER_ID` | 每台节点使用独立且稳定的 ID，例如 `worker-01`。同一 ID 的新心跳会更新同一条记录。 |
| `ARC_WORKER_NAME` | 管理台显示的名称，留空时使用节点 ID。 |
| `ARC_WORKER_BIND_PORT` | 本机状态页端口，默认为 `18750`。 |

```bash
bash deploy.sh
docker compose ps
curl -fsS http://127.0.0.1:18750/health
```

`status` 表示本地服务状态。`last_success_age_sec` 表示距离主服务上次确认心跳的秒数，首次确认前为 `null`。主服务超过 20 秒未收到心跳时将节点标为离线。恢复上报后，节点自动回到在线状态。

## 日常维护

在相应服务的目录中查看状态、查看最近 50 行日志或重启服务。

```bash
docker compose ps
docker compose logs --tail 50
docker compose restart
```

升级时更新源码，再运行 `bash deploy.sh` 重建容器。下线子节点时在其目录运行 `docker compose down`，等管理台显示离线后点击「移除离线节点」。

| 现象 | 检查方法 |
| --- | --- |
| 管理台显示「未启用」 | 检查主服务 `.env` 的 `ARC_CLUSTER_TOKEN` 是否已填写，重新创建主服务容器。 |
| 心跳一直未获确认 | 在子节点目录查看 `docker compose logs --tail 50 arc-worker`，核对域名、证书和集群配置。 |
| 已启动多台机器，管理台只显示一台 | 核对每台机器的 `ARC_WORKER_ID`，为重复项分配新 ID。 |
| 磁盘或内存紧张 | 用 `df -h /`、`free -h` 和 `docker system df` 查看资源占用。 |
