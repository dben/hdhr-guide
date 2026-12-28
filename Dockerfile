FROM python:3.14-alpine

WORKDIR /app
COPY hdhr-guide.py .

ENV PYTHONUNBUFFERED=1

# Unprivileged "nobody" user
USER 65534:65534

EXPOSE 9000
HEALTHCHECK --interval=1m --timeout=5s --start-period=10s \
  CMD wget -q -O /dev/null "http://127.0.0.1:${PORT:-9000}/health" || exit 1
CMD ["python", "./hdhr-guide.py"]
