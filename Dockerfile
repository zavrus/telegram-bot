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
COPY templates_en.yaml ./templates_en.yaml

RUN mkdir -p /app/data

EXPOSE 8080

CMD ["python", "-m", "bot"]
