from django.db import models

from dealhack.base import BaseModel, in_choices


class InterviewKind(models.TextChoices):
    INITIAL = 'initial', 'Initial'
    FOLLOWUP = 'followup', 'Follow-up'


class InterviewStatus(models.TextChoices):
    GENERATED = 'generated', 'Generated'
    EDITED = 'edited', 'Edited'
    APPROVED = 'approved', 'Approved'
    SENT = 'sent', 'Sent'
    IN_PROGRESS = 'in_progress', 'In progress'
    SUBMITTED = 'submitted', 'Submitted'


class Interview(BaseModel):
    Kind = InterviewKind
    Status = InterviewStatus

    deal = models.ForeignKey('deals.Deal', on_delete=models.PROTECT, related_name='interviews')
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.INITIAL)
    sequence = models.IntegerField(default=1)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.GENERATED)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    # Increases on every broker save, import, approval and seller submission; the editor reloads on change.
    version = models.IntegerField(default=1)
    # Seller invitation. Only a hash of the link token is stored.
    invite_email = models.EmailField(max_length=254, null=True, blank=True)
    invite_token_hash = models.CharField(max_length=64, null=True, blank=True, unique=True, editable=False)
    invite_expires_at = models.DateTimeField(null=True, blank=True)
    invite_revoked_at = models.DateTimeField(null=True, blank=True)
    invite_opened_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'interviews_interview'
        db_table_comment = 'Initial or follow-up Seller Interview.'
        constraints = [
            models.UniqueConstraint(fields=['deal', 'kind', 'sequence'], name='interview_unique_sequence'),
            in_choices('kind', InterviewKind, 'interview_kind_valid'),
            in_choices('status', InterviewStatus, 'interview_status_valid'),
        ]

    def __str__(self):
        return f'{self.deal.code} {self.kind} #{self.sequence}'


class QuestionAnswerState(models.TextChoices):
    OPEN = 'open', 'Open'
    PREFILLED = 'prefilled', 'Prefilled'
    CONFIRMED = 'confirmed', 'Confirmed'
    NOT_APPLICABLE = 'not_applicable', 'Not applicable'


class Question(BaseModel):
    AnswerState = QuestionAnswerState

    interview = models.ForeignKey(Interview, on_delete=models.CASCADE, related_name='questions')
    section_title = models.CharField(max_length=200)
    section_position = models.IntegerField()
    position = models.IntegerField()
    prompt = models.TextField()
    answer = models.TextField(null=True, blank=True)
    answer_state = models.CharField(max_length=20, choices=AnswerState.choices, default=AnswerState.OPEN)
    prefill_source = models.TextField(null=True, blank=True)
    is_required = models.BooleanField(default=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    na_reason = models.TextField(null=True, blank=True)
    row_version = models.IntegerField(default=1)
    # Phase 4: whether the seller may answer "Not applicable", and the block kind. A note is guidance shown to the
    # seller with nothing to answer; a table asks for rows under the given column headings (answer = JSON rows).
    allow_na = models.BooleanField(default=True)
    kind = models.CharField(max_length=10, default='question')
    columns = models.JSONField(default=list, blank=True)
    # Track A: the picture of an image block, and block settings: chartType (chart), anchorId (the row a block
    # added outside the broker's editor follows), addedBy ('seller').
    attachment = models.ForeignKey('deals.StoredFile', null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='interview_blocks')
    settings = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'interviews_question'
        db_table_comment = 'One question and its current answer. row_version protects autosave from overwrites.'
        ordering = ['section_position', 'position']
        constraints = [in_choices('answer_state', QuestionAnswerState, 'question_answer_state_valid')]

    def __str__(self):
        return self.prompt[:80]


class InterviewVersion(BaseModel):
    interview = models.ForeignKey(Interview, on_delete=models.CASCADE, related_name='versions')
    number = models.IntegerField()
    snapshot = models.JSONField()
    word_file = models.ForeignKey('deals.StoredFile', on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    note = models.CharField(max_length=500, blank=True, default='')  # why this version exists (correction, restore)

    class Meta:
        db_table = 'interviews_interview_version'
        db_table_comment = 'Frozen snapshot (generated, sent, submitted).'
        constraints = [models.UniqueConstraint(fields=['interview', 'number'], name='interview_version_unique_number')]

    def __str__(self):
        return f'{self.interview} v{self.number}'


class SuggestionStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    APPROVED = 'approved', 'Approved'
    DECLINED = 'declined', 'Declined'


class InterviewSuggestion(BaseModel):
    """Extra information a seller adds; the broker approves it into the interview or declines it."""
    Status = SuggestionStatus

    interview = models.ForeignKey(Interview, on_delete=models.CASCADE, related_name='suggestions')
    text = models.TextField()
    answer = models.TextField(blank=True, default='')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    from_seller = models.BooleanField(default=True)
    decided_by = models.ForeignKey('accounts.User', on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'interviews_suggestion'
        ordering = ['created_at']
        constraints = [in_choices('status', SuggestionStatus, 'suggestion_status_valid')]

    def __str__(self):
        return self.text[:80]


class QuestionTemplate(BaseModel):
    """Reusable question from the historical questionnaire library (reference only, never copied blindly)."""
    industry_key = models.CharField(max_length=80, db_index=True)
    section_title = models.CharField(max_length=200)
    section_position = models.IntegerField(default=0)
    position = models.IntegerField(default=0)
    prompt = models.TextField()
    source_file = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        db_table = 'interviews_question_template'
        ordering = ['industry_key', 'section_position', 'position']
        constraints = [models.UniqueConstraint(fields=['industry_key', 'section_title', 'prompt'], name='question_template_unique')]

    def __str__(self):
        return f'{self.industry_key}: {self.prompt[:60]}'
