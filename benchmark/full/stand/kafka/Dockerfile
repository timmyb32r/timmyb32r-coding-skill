ARG GO_IMAGE=timmy-full-go:1.27.1
FROM apache/kafka:3.9.1@sha256:4ceccc577f03f51f6af8dbfda55194d0d892f4fa7913ffbded567ce3895622ed AS kafka
FROM eclipse-temurin:17-jre-jammy@sha256:5a08413e590b6e5a47435cd77447bd965c76317a627dcc9b8239a43db5bde096 AS java

FROM ${GO_IMAGE}
COPY --from=kafka /opt/kafka/libs/ /opt/kafka/libs/
COPY --from=java /opt/java/openjdk/ /opt/java/openjdk/
COPY --chmod=755 go.sh /opt/transferia/bin/go
ENV PATH="/opt/transferia/bin:${PATH}"
