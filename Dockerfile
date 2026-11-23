FROM python:3.12-alpine
WORKDIR /app
COPY server.py /app/server.py
RUN adduser -D -u 65532 -H -s /sbin/nologin surfacelab
USER 65532:65532
EXPOSE 8080
CMD ["python", "/app/server.py"]
