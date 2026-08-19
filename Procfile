web: gunicorn smart_job_ingestion.wsgi:application --workers 2 --timeout 60
release: python manage.py migrate
