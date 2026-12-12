"""Local worker status. All node labels come from the operator's configuration."""
from html import escape


def render_status(state):
    age = state["last_success_age_sec"]
    last = "等待主服务器确认" if age is None else f"{age} 秒前"
    return f"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="5">
<title>弧线 · 节点状态</title>
<style>
  body {{ color-scheme: light dark; font: 16px/1.6 system-ui; max-width: 34rem; margin: 10vh auto; padding: 1rem; }}
  h1 {{ overflow-wrap: anywhere; }}
  dl {{ display: grid; grid-template-columns: auto 1fr; gap: 1rem; }}
  dt {{ opacity: .75; }} dd {{ text-align: right; overflow-wrap: anywhere; }}
</style>
<main>
  <p>弧线模拟盘 · 子节点</p>
  <h1>{escape(state["name"])}</h1>
  <dl>
    <dt>节点 ID</dt><dd>{escape(state["node_id"])}</dd>
    <dt>版本</dt><dd>{escape(state["version"])}</dd>
    <dt>已运行</dt><dd>{state["uptime_sec"]} 秒</dd>
    <dt>最近一次心跳确认</dt><dd>{last}</dd>
  </dl>
</main>
</html>"""
