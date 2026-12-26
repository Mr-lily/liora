FROM python:3.13-slim
WORKDIR /srv/liora
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -m -u 10001 liora && mkdir -p /var/lib/liora && chown liora:liora /var/lib/liora
COPY --chown=liora:liora app/ ./app/
COPY --chown=liora:liora run.py manage.py ./
USER liora
ENV HOST=0.0.0.0 PORT=8000 DATA_ROOT=/var/lib/liora PYTHONDONTWRITEBYTECODE=1
EXPOSE 8000
CMD ["python","run.py"]
