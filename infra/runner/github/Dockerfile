FROM petclinic/ci-toolbox:1

ARG RUNNER_VERSION=2.339.1

ENV RUNNER_ALLOW_RUNASROOT=1 \
    RUNNER_TOOL_CACHE=/opt/hostedtoolcache \
    AGENT_TOOLSDIRECTORY=/opt/hostedtoolcache

WORKDIR /runner

RUN curl --fail --silent --show-error --location --retry 5 \
    "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz" \
    -o /tmp/runner.tar.gz \
  && tar -xzf /tmp/runner.tar.gz -C /runner \
  && rm /tmp/runner.tar.gz \
  && ./bin/installdependencies.sh \
  && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /opt/hostedtoolcache/Java_Temurin-Hotspot_jdk/21.0.13-1 \
  && ln -s "$JAVA_HOME" /opt/hostedtoolcache/Java_Temurin-Hotspot_jdk/21.0.13-1/x64 \
  && touch /opt/hostedtoolcache/Java_Temurin-Hotspot_jdk/21.0.13-1/x64.complete

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
