FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home platform
COPY compat ./compat
COPY contracts ./contracts
COPY scripts ./scripts
RUN mkdir data && chown platform:platform data
USER platform
EXPOSE 8020
CMD ["uvicorn", "compat.main:app", "--host", "0.0.0.0", "--port", "8020"]
