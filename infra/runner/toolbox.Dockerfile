FROM eclipse-temurin:21.0.13.1_2-jdk-jammy

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
  && apt-get install -y --no-install-recommends ca-certificates curl git jq unzip wget zip zstd \
  && install -m 0755 -d /etc/apt/keyrings \
  && curl --fail --silent --show-error --location --retry 5 https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc \
  && echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu jammy stable" > /etc/apt/sources.list.d/docker.list \
  && apt-get update \
  && apt-get install -y --no-install-recommends \
    docker-ce-cli=5:29.9.3-1~ubuntu.22.04~jammy \
    docker-buildx-plugin=0.39.1-1~ubuntu.22.04~jammy \
    docker-compose-plugin=5.8.1-1~ubuntu.22.04~jammy \
  && rm -rf /var/lib/apt/lists/*

RUN printf '%s\n' \
    'tries = 5' \
    'waitretry = 3' \
    'retry_connrefused = on' \
    'retry_on_host_error = on' \
    'retry_on_http_error = 429,500,502,503,504' \
    >> /etc/wgetrc
