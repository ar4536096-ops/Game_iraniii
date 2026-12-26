FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py games.py db.py ./

ENV DATABASE_PATH=/data/casino.db
VOLUME ["/data"]
CMD ["python", "bot.py"]
