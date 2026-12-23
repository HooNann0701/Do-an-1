FROM jenkins/jenkins:2.580.3-lts-jdk21

COPY plugins.txt /usr/share/jenkins/ref/plugins.txt
RUN jenkins-plugin-cli --plugin-file /usr/share/jenkins/ref/plugins.txt

COPY casc.yml /usr/share/jenkins/casc.yml
ENV CASC_JENKINS_CONFIG=/usr/share/jenkins/casc.yml \
    JAVA_OPTS="-Djenkins.install.runSetupWizard=false -Xmx1g"
