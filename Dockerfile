FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir requests numpy pandas python-dotenv nba_api scipy jinja2
COPY . .
COPY nba_analytics.db.bak_live /app/nba_analytics.db.bak
ENV HOST=0.0.0.0 \
    PORT=8765 \
    MAVERICKS_READ_ONLY=1 \
    MAVERICKS_NO_BROWSER=1 \
    MAVERICKS_DB=/data/nba_analytics.db
EXPOSE 8765
CMD ["python", "main.py"]