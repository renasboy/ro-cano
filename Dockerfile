FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 RUFF_NO_CACHE=true
COPY requirements.txt .
RUN pip install --require-hashes --no-cache-dir -r requirements.txt
COPY ro_cano ro_cano
COPY tests tests
COPY pyproject.toml .
USER 10001
ENTRYPOINT ["python","-m","ro_cano.app"]
