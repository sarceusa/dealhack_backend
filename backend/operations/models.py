from django.conf import settings
from django.db import models
from django.db.models import F, Q

from dealhack.base import BaseModel, in_choices

USER = settings.AUTH_USER_MODEL


class JobStatus(models.TextChoices):
    QUEUED = 'queued', 'Queued'
    RUNNING = 'running', 'Running'
    SUCCEEDED = 'succeeded', 'Succeeded'
    FAILED = 'failed', 'Failed'
    BLOCKED = 'blocked', 'Blocked'


class Job(BaseModel):
    Status = JobStatus

    deal = models.ForeignKey('deals.Deal', on_delete=models.PROTECT, null=True, blank=True, related_name='jobs')
    kind = models.CharField(max_length=60)
    idempotency_key = models.CharField(max_length=200, unique=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    checkpoint = models.JSONField(default=dict, blank=True)
    attempts = models.IntegerField(default=0)
    max_attempts = models.IntegerField(default=3)
    error = models.TextField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'operations_job'
        db_table_comment = 'Background work with bounded retries.'
        indexes = [models.Index(fields=['status', 'created_at'], name='job_status_created_idx')]
        constraints = [
            models.CheckConstraint(condition=Q(attempts__lte=F('max_attempts')), name='attempts_bounded'),
            in_choices('status', JobStatus, 'job_status_valid'),
        ]

    def __str__(self):
        return f'{self.kind} ({self.status})'


class AiModelTier(models.TextChoices):
    LOCAL = 'local', 'Local'
    FREE = 'free', 'Free'
    ECONOMY = 'economy', 'Economy'
    PREMIUM = 'premium', 'Premium'


class AiModel(BaseModel):
    Tier = AiModelTier

    provider = models.CharField(max_length=60)
    name = models.CharField(max_length=100)
    tier = models.CharField(max_length=20, choices=Tier.choices)
    allows_confidential = models.BooleanField(default=False)
    policy_url = models.CharField(max_length=1000, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    # OM-07 / IMG-02: the model accepts images (the Principal Editor's look at the rendered CIM pages). Only such rows
    # are sent images.
    supports_images = models.BooleanField(default=False)
    # Prices per million tokens (verify live pricing before activating a model) and measured task scores 0..1.
    input_usd_per_mtok = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    output_usd_per_mtok = models.DecimalField(max_digits=10, decimal_places=4, default=0)
    benchmarks = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'operations_ai_model'
        db_table_comment = 'Approved models and their data policy.'
        constraints = [
            models.UniqueConstraint(fields=['provider', 'name'], name='ai_model_unique_name'),
            in_choices('tier', AiModelTier, 'ai_model_tier_valid'),
        ]

    def __str__(self):
        return f'{self.provider}/{self.name}'


class AiCall(BaseModel):
    job = models.ForeignKey(Job, on_delete=models.PROTECT, null=True, blank=True, related_name='ai_calls')
    deal = models.ForeignKey('deals.Deal', on_delete=models.PROTECT, null=True, blank=True, related_name='ai_calls')
    organization = models.ForeignKey('accounts.Organization', on_delete=models.PROTECT, null=True, blank=True, related_name='ai_calls')
    model = models.ForeignKey(AiModel, on_delete=models.PROTECT, related_name='calls')
    agent = models.CharField(max_length=60)
    task_type = models.CharField(max_length=60)
    is_development = models.BooleanField(default=False)
    input_tokens = models.IntegerField(default=0)
    output_tokens = models.IntegerField(default=0)
    cached_tokens = models.IntegerField(default=0)
    cost_usd = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    succeeded = models.BooleanField()
    routing_reason = models.TextField()

    class Meta:
        db_table = 'operations_ai_call'
        db_table_comment = 'Cost ledger per call.'
        indexes = [
            models.Index(fields=['deal', 'created_at'], name='ai_call_deal_created_idx'),
            models.Index(fields=['organization', 'created_at'], name='ai_call_org_created_idx'),
        ]

    def __str__(self):
        return f'{self.agent} {self.task_type} ${self.cost_usd}'


class EmailMessageStatus(models.TextChoices):
    QUEUED = 'queued', 'Queued'
    ACCEPTED = 'accepted', 'Accepted'
    DELIVERED = 'delivered', 'Delivered'
    FAILED = 'failed', 'Failed'


class EmailMessage(BaseModel):
    Status = EmailMessageStatus

    deal = models.ForeignKey('deals.Deal', on_delete=models.PROTECT, null=True, blank=True, related_name='emails')
    kind = models.CharField(max_length=60)
    dedupe_key = models.CharField(max_length=200, unique=True)
    recipients = models.JSONField()
    subject = models.CharField(max_length=255)
    cc = models.JSONField(default=list, blank=True)
    body_text = models.TextField(blank=True, default='')
    body_html = models.TextField(blank=True, default='')
    # Stored files sent with the message: [{"fileId": "<StoredFile id>", "name": "...", "mime": "..."}]
    attachments = models.JSONField(default=list, blank=True)
    attempts = models.IntegerField(default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    provider_message_id = models.CharField(max_length=200, null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(null=True, blank=True)

    class Meta:
        db_table = 'operations_email_message'
        db_table_comment = 'Provider acceptance is separate from delivery and opening.'
        constraints = [in_choices('status', EmailMessageStatus, 'email_status_valid')]

    def __str__(self):
        return self.subject


class ChatMessageRole(models.TextChoices):
    USER = 'user', 'User'
    ASSISTANT = 'assistant', 'Assistant'


class ChatMessage(BaseModel):
    Role = ChatMessageRole

    deal = models.ForeignKey('deals.Deal', on_delete=models.CASCADE, related_name='chat_messages')
    user = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    role = models.CharField(max_length=20, choices=Role.choices)
    content = models.TextField()
    audio_file = models.ForeignKey('deals.StoredFile', on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    cited_files = models.JSONField(default=list, blank=True)
    # Deal chat (D63): a change the assistant suggests sending, {'target': 'cim'|'listing', 'instruction': ...}.
    suggestion = models.JSONField(default=dict, blank=True)
    # Deal chat (D63): a change the assistant suggests sending, {'target': 'cim'|'listing', 'instruction': ...}.
    suggestion = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'operations_chat_message'
        db_table_comment = 'Deal-aware chat and broker voice notes.'
        constraints = [in_choices('role', ChatMessageRole, 'chat_role_valid')]

    def __str__(self):
        return self.content[:80]


class ChangeProposalScope(models.TextChoices):
    COMPANY = 'company', 'Company'
    INDUSTRY = 'industry', 'Industry'
    BRAND = 'brand', 'Brand'
    PLATFORM = 'platform', 'Platform'


class ChangeProposalStatus(models.TextChoices):
    PROPOSED = 'proposed', 'Proposed'
    APPROVED = 'approved', 'Approved'
    REJECTED = 'rejected', 'Rejected'
    DEPLOYED = 'deployed', 'Deployed'
    ROLLED_BACK = 'rolled_back', 'Rolled back'


class ChangeProposal(BaseModel):
    Scope = ChangeProposalScope
    Status = ChangeProposalStatus

    title = models.CharField(max_length=200)
    description = models.TextField()
    scope = models.CharField(max_length=20, choices=Scope.choices)
    organization = models.ForeignKey('accounts.Organization', on_delete=models.PROTECT, null=True, blank=True, related_name='change_proposals')
    occurrences = models.IntegerField(default=1)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    decided_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    commit_sha = models.CharField(max_length=64, null=True, blank=True)
    # Brand settings change waiting for the owner: {'brandChanges': {...}, 'appliedAt': iso}; applied on approval.
    payload = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'operations_change_proposal'
        db_table_comment = 'Permanent rule, prompt or code changes need owner approval.'
        constraints = [
            models.CheckConstraint(
                condition=~Q(status__in=['approved', 'deployed']) | Q(decided_by__isnull=False),
                name='deploy_needs_decision',
            ),
            in_choices('scope', ChangeProposalScope, 'change_scope_valid'),
            in_choices('status', ChangeProposalStatus, 'change_status_valid'),
        ]

    def __str__(self):
        return self.title


class AuditEvent(BaseModel):
    """Append-only. Links use PROTECT: SET_NULL would need an UPDATE, which the trigger rejects."""

    actor = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    organization = models.ForeignKey('accounts.Organization', on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    deal = models.ForeignKey('deals.Deal', on_delete=models.PROTECT, null=True, blank=True, related_name='audit_events')
    action = models.CharField(max_length=100)
    object_type = models.CharField(max_length=60)
    object_id = models.CharField(max_length=64)
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'operations_audit_event'
        db_table_comment = 'Append-only history.'
        indexes = [models.Index(fields=['deal', 'created_at'], name='audit_deal_created_idx')]

    def __str__(self):
        return f'{self.action} {self.object_type}:{self.object_id}'


class AiCacheEntry(BaseModel):
    """Reusable AI output keyed by task, model and an input fingerprint (COST-06)."""
    fingerprint = models.CharField(max_length=64, unique=True)
    task_type = models.CharField(max_length=60)
    model = models.ForeignKey(AiModel, on_delete=models.PROTECT, related_name='cache_entries')
    output = models.TextField()
    hits = models.IntegerField(default=0)

    class Meta:
        db_table = 'operations_ai_cache_entry'

    def __str__(self):
        return f'{self.task_type} {self.fingerprint[:10]}'


class Notification(BaseModel):
    """In-app notice for one user, created from audit events (operations/notifications.py)."""

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name='notifications')
    deal = models.ForeignKey('deals.Deal', on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    event = models.ForeignKey(AuditEvent, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    title = models.CharField(max_length=200)
    detail = models.TextField(blank=True, default='')
    tone = models.CharField(max_length=20, default='info')
    link = models.CharField(max_length=300, blank=True, default='')
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'operations_notification'
        indexes = [models.Index(fields=['user', 'read_at', 'created_at'], name='notification_user_idx')]

    def __str__(self):
        return self.title


class OwnerDecision(BaseModel):
    """Open client decisions (docs/DECISION_LOG.md 'Open' table and prototype OD-xx), decided in the owner console."""

    code = models.CharField(max_length=20, unique=True)
    question = models.TextField()
    impact = models.TextField(blank=True, default='')
    decision = models.TextField(blank=True, default='')
    decided_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'operations_owner_decision'
        ordering = ['created_at']

    def __str__(self):
        return self.code


class LaunchGate(BaseModel):
    """TST-04 (D67): the single launch-readiness record: the independent sign-offs and the live declaration."""
    signoffs = models.JSONField(default=dict, blank=True)  # key -> {by, at, note}
    declared_at = models.DateTimeField(null=True, blank=True)
    declared_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')

    class Meta:
        db_table = 'operations_launch_gate'
        db_table_comment = 'Launch exit gate: sign-offs and the live declaration (one row).'


class QaRun(BaseModel):
    """OPS-04 (D68): one run of the supervisor/QA checks: daily, after a deployment, or started by the owner."""
    trigger = models.CharField(max_length=20)  # daily | deploy | manual
    state = models.CharField(max_length=10)    # ok | warn | error
    checks = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = 'operations_qa_run'
        db_table_comment = 'Supervisor/QA check runs.'


class Incident(BaseModel):
    """OPS-03 (D68): failures with the same job kind and error signature, grouped; the developer agent diagnoses it once."""
    signature = models.CharField(max_length=40, unique=True)
    kind = models.CharField(max_length=60)
    title = models.CharField(max_length=200)
    sample_error = models.TextField()
    occurrences = models.IntegerField(default=0)
    job_ids = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=20, default='open')  # open | proposed | resolved
    proposal = models.ForeignKey(ChangeProposal, on_delete=models.SET_NULL, null=True, blank=True, related_name='incidents')
    diagnosed_at = models.DateTimeField(null=True, blank=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=300, null=True, blank=True)

    class Meta:
        db_table = 'operations_incident'
        db_table_comment = 'Grouped recurring failures and their proposed fix.'


class CallServiceSettings(BaseModel):
    """The company's call services (D83), set up once by the owner in the owner console: Zoom's Server-to-Server app
    and the Google and Microsoft OAuth apps brokers connect through. Secrets are encrypted and never sent back. One
    row; the server's .env values are used where a field is empty."""

    zoom_account_id = models.CharField(max_length=200, blank=True, default='')
    zoom_client_id = models.CharField(max_length=200, blank=True, default='')
    zoom_client_secret_encrypted = models.TextField(blank=True, default='')
    google_client_id = models.CharField(max_length=300, blank=True, default='')
    google_client_secret_encrypted = models.TextField(blank=True, default='')
    ms_client_id = models.CharField(max_length=200, blank=True, default='')
    ms_client_secret_encrypted = models.TextField(blank=True, default='')
    ms_tenant = models.CharField(max_length=200, blank=True, default='')
    # The last Test of each service ({service: {ok, message, at}}), cleared when its values change.
    tests = models.JSONField(default=dict, blank=True)
    updated_by = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        db_table = 'operations_call_service_settings'
        db_table_comment = "The company's Zoom, Google and Microsoft app settings for meetings a booking makes."
