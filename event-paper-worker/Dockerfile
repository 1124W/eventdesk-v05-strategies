FROM python:3.11-slim
WORKDIR /app
COPY --chmod=0444 admin_web/cluster_worker.py admin_web/worker_ui.py ./
USER 65534:65534
EXPOSE 18750
CMD ["python", "-B", "-u", "cluster_worker.py", "--bind", "0.0.0.0"]
