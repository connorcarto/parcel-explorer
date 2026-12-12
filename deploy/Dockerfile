# Parcel Explorer backend + web app. Standard library only, so the image is just Python.
FROM python:3.12-slim
WORKDIR /app
COPY server.py scoring.py sources.json imagery.json incidents.json ./
COPY web ./web
# County bulk data: the compact SQLite built from the Warren export ships with the code
# (the 181 MB archive itself stays out, see .dockerignore). Caches are rebuilt as needed.
COPY data ./data
RUN mkdir -p cache && pip install --no-cache-dir certifi
ENV PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python3", "server.py"]
