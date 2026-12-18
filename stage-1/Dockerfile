FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

WORKDIR /app
COPY server.py /app/server.py
RUN mkdir -p /data

EXPOSE 8080
CMD ["python", "/app/server.py"]
