FROM python:3.12-slim

RUN pip install --no-cache-dir "httpx>=0.27" "websockets>=13" "pydantic>=2.6"
WORKDIR /workspace
COPY agent/ ./agent/
COPY client/ ./client/
COPY model/*.py ./model/
COPY probe/ ./probe/
COPY strategy/ ./strategy/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
USER 65532:65532
CMD ["python", "-m", "agent.cli", "--output", "/tmp/observations"]
