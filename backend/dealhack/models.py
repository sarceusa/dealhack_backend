"""The 50 client-supplied listing reference examples (read-only).

All workflow tables live in the accounts, deals, interviews, collateral and operations apps.
"""
from django.db import models


class ListingReference(models.Model):
    reference_id = models.CharField(max_length=20, primary_key=True)
    example_number = models.PositiveSmallIntegerField()
    email_subject = models.CharField(max_length=250, blank=True)
    source_file = models.CharField(max_length=250)
    source_sha256 = models.CharField(max_length=64)
    data = models.JSONField()
    imported_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['example_number']

    def __str__(self):
        return self.reference_id


class ApprovedCopyExample(models.Model):
    """Owner-approved Marketplace Content and Company Overview, used as writing references (read-only)."""
    source_file = models.CharField(max_length=255, unique=True)
    source_sha256 = models.CharField(max_length=64)
    deal_label = models.CharField(max_length=200)
    version_label = models.CharField(max_length=120, blank=True)
    is_relaunch = models.BooleanField(default=False)
    marketplace = models.TextField(blank=True)
    marketplace_chars = models.IntegerField(default=0)
    overview = models.JSONField(default=dict)
    code_name = models.CharField(max_length=120, blank=True)
    imported_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['deal_label', 'version_label']

    def __str__(self):
        return f'{self.deal_label} {self.version_label}'
