FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 EVENTDESK_GUARD_ONLY=1
COPY server/server.py server/ledger.py server/market.py server/resonance.py server/guard_worker.py server/guard_engine.py server/guard_model.json /app/server/
COPY server/aqt_infer.py server/guard_forward.py /app/server/
COPY research/aqt_selective/BTCUSDT_30m/ /app/research/aqt_selective/BTCUSDT_30m/
COPY research/aqt_selective/ETHUSDT_30m/ /app/research/aqt_selective/ETHUSDT_30m/
RUN python -c "from server.aqt_infer import Runner; assert all(len(Runner('research/aqt_selective/'+s+'_30m').book.scores)>=14400 for s in ('BTCUSDT','ETHUSDT'))"
COPY admin_web/admin_server.py admin_web/admin_store.py admin_web/cluster_master.py admin_web/jin10_mcp.py admin_web/research_dashboard.py /app/admin_web/
COPY admin_web/static/ /app/admin_web/static/
COPY ops/ios_gateway.py /app/ops/ios_gateway.py
COPY ios_web/ /app/ios_web/
COPY deploy/guard/start.sh /app/start.sh
RUN sed -i 's/\r$//' /app/start.sh && test -s /app/server/guard_model.json
CMD ["bash", "/app/start.sh"]
