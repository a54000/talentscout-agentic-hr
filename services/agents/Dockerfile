FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN useradd --create-home --uid 10001 agent
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Root-owned and read-only for the app user, whatever the file modes were on the build machine
# (a checkout with umask 077 made app/ unreadable for the non-root user).
COPY app app
# chmod as a separate step: some Docker engines (seen on the CI runner) drop the x bit on
# subfolders with COPY --chmod=a=rX, which made app/db unreadable for the app user.
RUN chmod -R u=rwX,go=rX app
USER agent
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
