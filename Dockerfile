FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY screener.py server.py ./
COPY public/ ./public/

EXPOSE 8765

CMD ["python", "server.py", "--host", "0.0.0.0"]
