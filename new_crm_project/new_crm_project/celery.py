import os
from celery import Celery

os.environ.setdefault("DJNAGO_SETTINGS_MODULE", "new_crm_project.settings")

app = Celery("new_crm_project")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


# $env:DJANGO_SETTINGS_MODULE="new_crm_project.settings"; celery -A new_crm_project worker --loglevel=info --pool=solo
