FROM python:3.11-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TEAM_HOME=/var/lib/geobrief HOME=/tmp
COPY requirements.txt ./
COPY deploy/h800/requirements.txt deploy/h800/
RUN pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: -r deploy/h800/requirements.txt
COPY scholar/ scholar/
COPY studio/ studio/
COPY config.yaml ./
USER 10001:10001
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "10", "--timeout", "1200", "--worker-tmp-dir", "/tmp", "--limit-request-field_size", "8192", "scholar.team_server:production()"]
