FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY ai_studio_stage1 ./ai_studio_stage1
COPY ecomr_app ./ecomr_app
COPY COMPLIANCE.md README.md ./

EXPOSE 8000

CMD ["uvicorn", "ecomr_app.main:app", "--host", "0.0.0.0", "--port", "8000"]
