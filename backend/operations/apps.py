from django.apps import AppConfig


class OperationsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'operations'

    def ready(self):
        # Job handlers register themselves on import.
        from dealhack.tasks import register_handlers

        register_handlers()
        from . import notifications  # noqa: F401  (registers the audit-event receiver)
