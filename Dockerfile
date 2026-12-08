FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot ./bot
COPY locales ./locales
COPY config ./config
COPY templates_uk.yaml ./templates_uk.yaml

RUN mkdir -p /app/data

CMD ["python", "-m", "bot"]
