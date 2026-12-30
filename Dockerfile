FROM python:3.12-slim

# System libraries needed by the Python dependencies:
#   libgl1      - opencv-python
#   libcairo2   - cairosvg (via cairocffi)
#   libglib2.0-0 - runtime for cairo and friends
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libcairo2 \
    libglib2.0-0 \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements-pinned.txt ./
RUN pip install --no-cache-dir -r requirements-pinned.txt

COPY . .

# Keep /app as the default working directory for project-level configuration.
# Callers can use /data as their working directory for album-relative paths.
# The absolute entrypoint keeps the script available in either case.
VOLUME ["/data"]

ENTRYPOINT ["python", "/app/cewe2pdf.py"]
CMD ["--help"]
