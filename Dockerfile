FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py ai_service.py bridge_api.py team_management.py team_dashboard.html .
RUN mkdir -p /data
CMD ["python", "main.py"]
