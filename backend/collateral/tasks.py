from celery import shared_task


@shared_task(name='collateral.listing_reminders')
def listing_reminders():
    from .listings import remind_stale

    return remind_stale()
