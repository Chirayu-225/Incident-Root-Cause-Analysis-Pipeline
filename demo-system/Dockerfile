FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && opentelemetry-bootstrap -a install
COPY common/ common/
ARG SERVICE
COPY ${SERVICE}/ service/
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
# Auto-instrumentation adds traces and OTLP log export. Custom metrics come from common/telemetry.py.
CMD ["opentelemetry-instrument", "python", "-m", "service.main"]
