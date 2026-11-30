# syntax=docker/dockerfile:1.14
# 1.14+ is needed for symbolic --chmod (a=rX); older builders silently drop the x bit on folders.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN useradd --create-home --uid 10001 agent
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Root-owned and read-only for the app user, whatever the file modes were on the build machine
# (a checkout with umask 077 made app/ unreadable for the non-root user).
COPY --chmod=a=rX,u+w app app
USER agent
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
