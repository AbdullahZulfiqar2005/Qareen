FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY embedding_server.py qareen_client.py qareen_dotenv.py qareen_embeddings.py ./
COPY qareen_core/ ./qareen_core/
COPY dashboard/ ./dashboard/
COPY scripts/demo.py scripts/run_demo.py scripts/evaluate.py ./scripts/

EXPOSE 2846
CMD ["python", "scripts/run_demo.py", "--host", "0.0.0.0", "--port", "2846"]
