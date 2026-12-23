def onAgent(String stageName, Closure body) {
  stage(stageName) {
    node('petclinic-azure') {
      timeout(time: 20, unit: 'MINUTES') {
        deleteDir()
        checkout scm
        body()
      }
    }
  }
}

def removeMavenHome(String path) {
  withEnv(["MAVEN_HOME_TO_REMOVE=${path}"]) {
    sh 'started_ms=$(date +%s%3N); rm -rf "$MAVEN_HOME_TO_REMOVE"; echo "clean-maven took $(($(date +%s%3N) - started_ms)) ms"'
  }
}

def withMaven(String stageName, Closure body) {
  def mavenHome
  if (params.CACHE == 'true') {
    def key = sh(script: 'cat pom.xml .mvn/wrapper/maven-wrapper.properties | sha256sum | cut -d " " -f 1', returnStdout: true).trim()
    mavenHome = "/home/jenkins/m2-cache/${stageName}-${key}"
  } else {
    mavenHome = "${env.WORKSPACE_TMP}/m2"
    removeMavenHome(mavenHome)
  }
  try {
    withEnv(["MAVEN_USER_HOME=${mavenHome}", "MAVEN_ARGS=-Dmaven.repo.local=${mavenHome}/repository"]) {
      body()
    }
  } finally {
    if (params.CACHE != 'true') {
      removeMavenHome(mavenHome)
    }
  }
}

def withDockerHub(Closure body) {
  withCredentials([usernamePassword(credentialsId: 'dockerhub', usernameVariable: 'DOCKERHUB_USERNAME', passwordVariable: 'DOCKERHUB_TOKEN')]) {
    withEnv(["DOCKER_CONFIG=${env.WORKSPACE_TMP}/docker", "IMAGE_TAG=jk-${env.BUILD_NUMBER}"]) {
      try {
        sh 'printf "%s" "$DOCKERHUB_TOKEN" | docker login --username "$DOCKERHUB_USERNAME" --password-stdin'
        body()
      } finally {
        sh 'docker logout; rm -rf "$DOCKER_CONFIG"'
      }
    }
  }
}

currentBuild.description = "ci-pipeline cache=${params.CACHE} mode=${params.MODE} ref=${params.GIT_REF}"

def unitTest = {
  onAgent('unit-test') {
    withMaven('unit-test') {
      try {
        sh './mvnw -B test'
      } catch (error) {
        archiveArtifacts artifacts: 'target/surefire-reports/**', allowEmptyArchive: true
        throw error
      }
    }
  }
}

def staticAnalysis = {
  onAgent('static-analysis') {
    withMaven('static-analysis') {
      sh './mvnw -B compile checkstyle:check@code-style spotbugs:check'
      archiveArtifacts artifacts: 'target/checkstyle-result.xml,target/spotbugsXml.xml'
    }
  }
}

onAgent('build') {
  withMaven('build') {
    sh './mvnw -B compile'
  }
}

if (params.MODE == 'parallel') {
  parallel 'unit-test': unitTest, 'static-analysis': staticAnalysis, failFast: false
} else {
  unitTest()
  staticAnalysis()
}

onAgent('package') {
  withMaven('package') {
    sh './mvnw -B package -DskipTests'
    stash name: 'app-jar', includes: 'target/spring-petclinic-*.jar'
  }
}

onAgent('docker-image') {
  unstash 'app-jar'
  withDockerHub {
    if (params.CACHE == 'true') {
      sh 'docker build --tag "$DOCKERHUB_USERNAME/spring-petclinic:$IMAGE_TAG" .'
    } else {
      sh 'bash infra/clean-docker.sh before-build'
      sh 'docker build --no-cache --pull --tag "$DOCKERHUB_USERNAME/spring-petclinic:$IMAGE_TAG" .'
    }
    sh 'docker push "$DOCKERHUB_USERNAME/spring-petclinic:$IMAGE_TAG"'
  }
}

onAgent('deploy') {
  withDockerHub {
    if (params.CACHE != 'true') {
      sh 'bash infra/clean-docker.sh before-deploy'
    }
    sh 'docker compose -f deploy/docker-compose.staging.yml pull'
    sh 'docker compose -f deploy/docker-compose.staging.yml up -d'
    try {
      sh 'curl --fail --silent --show-error --max-time 5 --retry 60 --retry-delay 2 --retry-all-errors http://127.0.0.1:8090/actuator/health'
    } catch (error) {
      sh 'docker compose -f deploy/docker-compose.staging.yml logs'
      throw error
    }
  }
}
