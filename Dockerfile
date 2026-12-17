FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

WORKDIR /app

COPY app/ /app/app/

RUN mkdir -p /data /ha_config

EXPOSE 8125

CMD ["python", "-m", "app.main"]
