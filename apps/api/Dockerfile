FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TRADEBOT_DATA_DIR=/var/lib/tradebot
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --create-home tradebot \
    && install -d -o tradebot -g tradebot /var/lib/tradebot
COPY tradebot ./tradebot
USER tradebot
EXPOSE 8000
CMD ["uvicorn", "tradebot.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
