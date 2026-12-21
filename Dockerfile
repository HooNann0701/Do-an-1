FROM eclipse-temurin:21-jre

RUN groupadd --system petclinic && useradd --system --gid petclinic --no-create-home petclinic

WORKDIR /app
COPY target/spring-petclinic-*.jar /app/app.jar

USER petclinic
EXPOSE 8080
ENTRYPOINT ["java", "-jar", "/app/app.jar"]
