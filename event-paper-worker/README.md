# 弧线 Worker 7 · 模拟盘节点

这个独立服务每 3 秒向主服务上报一次节点 ID、名称、版本和运行时长。主服务根据接收时间判断节点是否在线。模拟账本和策略留在主服务。

在本目录将 `.env.example` 复制到 `.env`，填写 `ARC_MASTER_URL`、`ARC_CLUSTER_TOKEN` 和唯一的 `ARC_WORKER_ID`，然后运行以下命令。

```bash
bash deploy.sh
docker compose ps
curl -fsS http://127.0.0.1:18750/health
```

浏览器打开 [本机节点状态页](http://127.0.0.1:18750/) 可查看最近一次心跳确认时间。主服务的「主从集群」页汇总所有节点。多机配置、升级和故障排查见 [Linux 运维说明](../arc_linux.md)。
