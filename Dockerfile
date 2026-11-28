FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /opt/lightpanel

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY web ./web

RUN mkdir -p /opt/lightpanel/data /opt/lightpanel/plugins

EXPOSE 8899

# 面板需要 root 权限才能管理 systemd / nginx / ufw / cron，请用 --privileged 或挂载对应 socket 运行
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8899", "--proxy-headers"]
