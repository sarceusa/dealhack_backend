import os
from celery import Celery
from celery.schedules import crontab
os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings')
app=Celery('dealhack')
app.config_from_object('django.conf:settings',namespace='CELERY')
app.autodiscover_tasks()
app.conf.beat_schedule={
    'dispatch-recoverable-jobs':{'task':'dealhack.dispatch_jobs','schedule':60.0},
    'listing-reminders':{'task':'collateral.listing_reminders','schedule':crontab(minute=15)},
    'fathom-sync':{'task':'deals.fathom_sync','schedule':300.0},  # each connection syncs at most every 10 minutes
}
