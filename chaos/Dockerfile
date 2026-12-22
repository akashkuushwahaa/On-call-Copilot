FROM python:3.12-alpine
COPY --from=registry.k8s.io/kubectl:v1.31.4 /bin/kubectl /usr/local/bin/kubectl
COPY chaos/ /app/chaos/
ENV HOME=/tmp
USER 65534:65534
ENTRYPOINT ["python", "/app/chaos/inject.py"]
