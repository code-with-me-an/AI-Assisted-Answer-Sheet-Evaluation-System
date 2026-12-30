FROM python:3.12

WORKDIR /app

# CPU-only PyTorch first (huge, rarely changes, independent of requirements.txt).
RUN pip install --no-cache-dir "torch==2.15.0" --index-url https://download.pytorch.org/whl/cpu

COPY backend/requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

# Download the grading models at build time into a fixed folder, then forbid network
# access to the model hub at runtime.
ENV HF_HOME=/opt/hf-cache
RUN python -c "from sentence_transformers import SentenceTransformer, CrossEncoder; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2'); CrossEncoder('cross-encoder/nli-deberta-v3-base')"
ENV HF_HUB_OFFLINE=1

COPY backend/ .

EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "4", "--timeout", "120", "--access-logfile", "-", "--access-logformat", "%(r)s %(s)s %(L)ss"]