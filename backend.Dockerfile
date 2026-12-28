FROM python:3.12

WORKDIR /app

# CPU-only PyTorch first. It is huge, rarely changes, and does not depend on
# requirements.txt, so Docker can reuse this cached layer when requirements.txt changes.
RUN pip install --no-cache-dir "torch==2.15.0" --index-url https://download.pytorch.org/whl/cpu

COPY backend/requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ .

EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--access-logfile", "-", "--access-logformat", "%(r)s %(s)s %(L)ss"]