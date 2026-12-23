FROM jenkins/inbound-agent:3398.v6017b_7079644-1-jdk21 AS agent

FROM petclinic/ci-toolbox:1

COPY --from=agent /usr/share/jenkins/agent.jar /usr/share/jenkins/agent.jar
COPY agent-entrypoint.sh /usr/local/bin/agent-entrypoint.sh
RUN chmod 0755 /usr/local/bin/agent-entrypoint.sh && mkdir -p /home/jenkins/agent

ENTRYPOINT ["/usr/local/bin/agent-entrypoint.sh"]
