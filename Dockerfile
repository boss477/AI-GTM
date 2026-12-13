FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 GTM_DATA_DIR=/data GTM_HOST=0.0.0.0
WORKDIR /app
COPY pyproject.toml ./
COPY gtm ./gtm
RUN pip install --no-cache-dir . && useradd --uid 10001 --create-home demo && mkdir /data && chown demo:demo /data
USER demo
EXPOSE 5000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/health', timeout=2)"
CMD ["python", "-m", "gtm"]
