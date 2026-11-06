FROM python:3.12-slim
WORKDIR /app
COPY runtime ./runtime
RUN useradd --uid 10001 --create-home platform && mkdir /data && chown platform:platform /data
USER platform
CMD ["python", "-m", "runtime.alert_inbox"]
