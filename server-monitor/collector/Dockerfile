FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client openssl \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir prometheus-client==0.21.1 requests==2.32.3
# ssh refuses to run for a uid with no passwd entry; match the host user that owns the key.
ARG UID=1000
RUN useradd -u ${UID} -M -d /tmp collector
USER ${UID}
WORKDIR /app
COPY collector.py ./
COPY remote ./remote
ENV PYTHONUNBUFFERED=1 HOME=/tmp
EXPOSE 9877
CMD ["python", "collector.py"]
