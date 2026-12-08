"""Shared building blocks for every DealHack table."""
import uuid

from django.db import models


class BaseModel(models.Model):
    """UUID primary key plus created/updated timestamps, as in the schema design."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


def in_choices(field, choices, name, nullable=False):
    """Database CHECK that a column only holds one of its choice values."""
    condition = models.Q(**{f'{field}__in': list(choices.values)})
    if nullable:
        condition |= models.Q(**{f'{field}__isnull': True})
    return models.CheckConstraint(condition=condition, name=name)
