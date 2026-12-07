# FileShare - envio de arquivos direto pro servidor (Flask + waitress)
# Build:  docker build -t fileshare .
# Run:    docker run -d -p 8090:8080 -v "$PWD/uploads:/data" fileshare
# Acesse: http://localhost:8090
FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir flask waitress

COPY index.html arquivos.html server.py ./

ENV DATA_DIR=/data
VOLUME /data

EXPOSE 8080
CMD ["python", "server.py"]
