# ---------------------------------------------------------------
# Demo 티켓팅 백엔드 이미지 (#65)
#   build   : Gradle로 실행 가능한 jar(bootJar)를 만든다. 테스트는 CI·로컬에서 따로 실행한다.
#   runtime : JRE와 jar만 담는다. root가 아닌 사용자로 실행한다.
# 설정은 모두 환경변수로 받는다(application.properties, deploy/.env.example 참고). 이미지에 비밀값을 넣지 않는다.
# ---------------------------------------------------------------
FROM eclipse-temurin:17-jdk AS build
WORKDIR /src
COPY gradlew settings.gradle build.gradle ./
COPY gradle gradle
# Windows 체크아웃(core.autocrlf)에서 gradlew가 CRLF가 되어도 실행되게 한다.
RUN sed -i 's/\r$//' gradlew && chmod +x gradlew && ./gradlew --no-daemon -q dependencies > /dev/null
COPY src src
RUN ./gradlew --no-daemon -q bootJar && cp build/libs/*-SNAPSHOT.jar /src/app.jar

FROM eclipse-temurin:17-jre
RUN useradd --system --uid 10001 app
WORKDIR /app
COPY --from=build --chown=app:app /src/app.jar app.jar
USER app
# DB 시각은 UTC로 저장하지만(#46), JVM 시간대도 UTC로 맞춰 로그 시각을 통일한다.
ENV TZ=UTC \
    JAVA_TOOL_OPTIONS="-XX:MaxRAMPercentage=75 -Duser.timezone=UTC"
EXPOSE 8080
ENTRYPOINT ["java", "-jar", "/app/app.jar"]
