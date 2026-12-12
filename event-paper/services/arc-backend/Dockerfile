FROM python:3.11-slim

WORKDIR /app

COPY server/requirements.txt /tmp/req-server.txt
RUN pip install --no-cache-dir -r /tmp/req-server.txt

COPY server /app/server
COPY admin_web /app/admin_web
COPY ops /app/ops
COPY ios_web /app/ios_web
COPY research /app/research
COPY strategies30 /app/strategies30
COPY consensus30 /app/consensus30
COPY news_events /app/news_events
COPY services/arc-backend/start.sh /app/start.sh

RUN chmod +x /app/start.sh

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 18747

CMD ["/app/start.sh"]
