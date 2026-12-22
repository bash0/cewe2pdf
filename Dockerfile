FROM python:3.12-slim

# System libraries needed by the Python dependencies:
#   libgl1      - opencv-python
#   libcairo2   - cairosvg (via cairocffi)
#   libglib2.0-0 - runtime for cairo and friends
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libcairo2 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements-pinned.txt ./
RUN pip install --no-cache-dir -r requirements-pinned.txt

COPY . .

# cewe2pdf.ini and loggerconfig.yaml are looked up in the current
# directory, so keep /app as the workdir.
# Albums are read from and written to /data: mount your album folder there.
VOLUME ["/data"]

ENTRYPOINT ["python", "cewe2pdf.py"]
CMD ["--help"]
