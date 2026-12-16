FROM python:3.13-slim
WORKDIR /service
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 flower
COPY app ./app
COPY db/migrations ./db/migrations
USER flower
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
