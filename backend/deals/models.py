from django.conf import settings
from django.db import models
from django.db.models import F, Q

from dealhack.base import BaseModel, in_choices

USER = settings.AUTH_USER_MODEL


class DealPriceType(models.TextChoices):
    FIXED = 'fixed', 'Fixed'
    OPEN = 'open', 'Open'


class DealSbaStatus(models.TextChoices):
    UNKNOWN = 'unknown', 'Unknown'
    PREQUALIFIED = 'prequalified', 'Prequalified'
    NOT_ELIGIBLE = 'not_eligible', 'Not eligible'


class DealStage(models.TextChoices):
    INTAKE = 'intake', 'Intake'
    INTERVIEW = 'interview', 'Interview'
    CIM = 'cim', 'CIM'
    LISTING = 'listing', 'Listing'
    ADMIN = 'admin', 'Admin'
    LAUNCHED = 'launched', 'Launched'
    RELAUNCH = 'relaunch', 'Relaunch'


class Deal(BaseModel):
    PriceType = DealPriceType
    SbaStatus = DealSbaStatus
    Stage = DealStage

    organization = models.ForeignKey('accounts.Organization', on_delete=models.PROTECT, related_name='deals')
    broker = models.ForeignKey(USER, on_delete=models.PROTECT, related_name='deals')
    code = models.CharField(max_length=20, unique=True)
    company_name = models.CharField(max_length=200)
    website = models.CharField(max_length=255, blank=True)
    owner_name = models.CharField(max_length=150)
    owner_email = models.EmailField(max_length=254)
    owner_phone = models.CharField(max_length=40, null=True, blank=True)
    industry = models.CharField(max_length=100)
    description = models.TextField()
    broker_notes = models.TextField(null=True, blank=True)
    ai_soft_limit_usd = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    ai_hard_limit_usd = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    price_type = models.CharField(max_length=20, choices=PriceType.choices, null=True, blank=True)
    asking_price = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    reported_earnings = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    sba_status = models.CharField(max_length=20, choices=SbaStatus.choices, default=SbaStatus.UNKNOWN)
    code_name = models.CharField(max_length=80, null=True, blank=True)
    # A demonstration deal with made-up figures: its CIM says so on the cover and every page, and it cannot be launched.
    is_synthetic = models.BooleanField(default=False)
    descriptor = models.CharField(max_length=200, blank=True, default='')  # anonymous one-line description for listings
    anonymity_terms = models.JSONField(default=list, blank=True)
    # Research review (prototype researchReviewed): bound to a fingerprint of the research inputs.
    research_reviewed_hash = models.CharField(max_length=64, null=True, blank=True)
    research_reviewed_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    research_reviewed_at = models.DateTimeField(null=True, blank=True)
    # Automatic research when the deal is created (deals.auto_research): {'website': {'site', 'at', 'found'},
    # 'industry': {'industry', 'topics', 'at', 'found'}, 'topics': [...]}. A part recorded here is not run again.
    auto_research = models.JSONField(default=dict, blank=True)
    stage = models.CharField(max_length=20, choices=Stage.choices, default=Stage.INTAKE)

    class Meta:
        db_table = 'deals_deal'
        db_table_comment = 'The deal workspace. Every deal belongs to exactly one brand.'
        indexes = [
            models.Index(fields=['organization', 'stage'], name='deal_org_stage_idx'),
            models.Index(fields=['broker', 'stage'], name='deal_broker_stage_idx'),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(asking_price__isnull=True) | Q(asking_price__gt=0), name='deal_price_positive'),
            models.CheckConstraint(
                condition=Q(ai_soft_limit_usd__isnull=True) | Q(ai_hard_limit_usd__isnull=True)
                | Q(ai_hard_limit_usd__gte=F('ai_soft_limit_usd')),
                name='deal_ai_limits_ordered',
            ),
            in_choices('price_type', DealPriceType, 'deal_price_type_valid', nullable=True),
            in_choices('sba_status', DealSbaStatus, 'deal_sba_status_valid'),
            in_choices('stage', DealStage, 'deal_stage_valid'),
        ]

    def __str__(self):
        return f'{self.code} · {self.company_name}'


class StoredFileCategory(models.TextChoices):
    FIRST_CALL = 'first_call', 'First call'
    FINANCIAL = 'financial', 'Financial'
    SUPPORTING = 'supporting', 'Supporting'
    IMAGE = 'image', 'Image'
    INTERVIEW = 'interview', 'Interview'
    CIM_PPTX = 'cim_pptx', 'CIM PPTX'
    CIM_PDF = 'cim_pdf', 'CIM PDF'
    CIM_PAGE = 'cim_page', 'CIM page preview'
    CIM_SOURCES = 'cim_sources', 'CIM source manifest'
    CIM_REPORT = 'cim_report', 'CIM quality report'
    LISTING = 'listing', 'Listing'
    ADMIN_FORM = 'admin_form', 'Admin form'
    QA_PACK = 'qa_pack', 'Buyer Q&A pack'
    VOICE_NOTE = 'voice_note', 'Voice note'


class StoredFile(BaseModel):
    Category = StoredFileCategory

    deal = models.ForeignKey(Deal, on_delete=models.PROTECT, related_name='files')
    category = models.CharField(max_length=20, choices=Category.choices)
    original_name = models.CharField(max_length=255, null=True, blank=True)
    storage_key = models.CharField(max_length=500, null=True, blank=True, unique=True)
    mime_type = models.CharField(max_length=120, null=True, blank=True)
    size_bytes = models.BigIntegerField(null=True, blank=True)
    sha256 = models.CharField(max_length=64, null=True, blank=True)
    link_url = models.CharField(max_length=1000, null=True, blank=True)
    text_content = models.TextField(null=True, blank=True)
    source_platform = models.CharField(max_length=60, null=True, blank=True)
    license_name = models.CharField(max_length=120, null=True, blank=True)
    license_url = models.CharField(max_length=1000, null=True, blank=True)
    # Where an image appears in the CIM: 'cover', 'key:<page key>' (follows the page wherever it moves) or 'page:<n>'
    # (a page without a key) (IMG-01). Provenance stays in source_platform / license_name and is never printed in
    # buyer-facing material.
    cim_use = models.CharField(max_length=80, null=True, blank=True)
    # Where a picture came from when DealHack fetched it (free stock, D52): provider, photo id, photographer and links,
    # licence, date. Private; never printed in buyer-facing material.
    provenance = models.JSONField(default=dict, blank=True)
    uploaded_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    uploaded_by_seller = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'deals_stored_file'
        db_table_comment = 'Uploads, generated files, images and first-call material (file, link or transcript).'
        indexes = [models.Index(fields=['deal', 'category'], name='file_deal_category_idx')]
        constraints = [
            models.CheckConstraint(
                condition=Q(storage_key__isnull=False) | Q(link_url__isnull=False) | Q(text_content__isnull=False),
                name='file_has_content',
            ),
            in_choices('category', StoredFileCategory, 'file_category_valid'),
        ]

    def __str__(self):
        return self.original_name or self.link_url or f'{self.category} note'


class ResearchItemConfidence(models.TextChoices):
    LOW = 'low', 'Low'
    MEDIUM = 'medium', 'Medium'
    HIGH = 'high', 'High'


class ResearchItem(BaseModel):
    Confidence = ResearchItemConfidence

    deal = models.ForeignKey(Deal, on_delete=models.CASCADE, related_name='research_items')
    topic = models.CharField(max_length=20, default='website')
    statement = models.TextField()
    source_url = models.CharField(max_length=1000, null=True, blank=True)
    source_file = models.ForeignKey('StoredFile', on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    added_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    quote = models.TextField(null=True, blank=True)
    retrieved_at = models.DateTimeField(null=True, blank=True)
    confidence = models.CharField(max_length=20, choices=Confidence.choices, default='medium')
    verified_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'deals_research_item'
        db_table_comment = 'A researched statement and where it came from. Internal only.'
        constraints = [
            in_choices('confidence', ResearchItemConfidence, 'research_confidence_valid'),
            models.CheckConstraint(condition=Q(verified_at__isnull=True) | Q(verified_by__isnull=False), name='research_verified_by_someone'),
        ]

    def __str__(self):
        return self.statement[:80]


class FinancialReviewStatus(models.TextChoices):
    DRAFT = 'draft', 'Draft'
    NEEDS_RESOLUTION = 'needs_resolution', 'Needs resolution'
    APPROVED = 'approved', 'Approved'
    SUPERSEDED = 'superseded', 'Superseded'


class FinancialReview(BaseModel):
    Status = FinancialReviewStatus

    deal = models.ForeignKey(Deal, on_delete=models.PROTECT, related_name='financial_reviews')
    version = models.IntegerField()
    currency = models.CharField(max_length=3, default='USD')
    fx_rate = models.DecimalField(max_digits=18, decimal_places=8, null=True, blank=True)
    fx_as_of = models.DateField(null=True, blank=True)
    fx_source = models.CharField(max_length=200, null=True, blank=True)
    newer_business = models.BooleanField(default=False)
    newer_business_note = models.TextField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    approved_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_hash = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = 'deals_financial_review'
        db_table_comment = 'One version of the financials. CIM production needs an approved one.'
        constraints = [
            models.UniqueConstraint(fields=['deal', 'version'], name='financial_review_unique_version'),
            in_choices('status', FinancialReviewStatus, 'financial_review_status_valid'),
        ]

    def __str__(self):
        return f'{self.deal.code} financials v{self.version}'


class FinancialLineLineType(models.TextChoices):
    REPORTED = 'reported', 'Reported'
    ADJUSTMENT = 'adjustment', 'Adjustment'


class FinancialLinePeriodKind(models.TextChoices):
    FISCAL_YEAR = 'fiscal_year', 'Fiscal year'
    TTM = 'ttm', 'TTM'
    YTD = 'ytd', 'YTD'
    PROJECTION = 'projection', 'Projection'


class FinancialLineAppliesTo(models.TextChoices):
    SDE = 'sde', 'SDE'
    EBITDA = 'ebitda', 'EBITDA'
    BOTH = 'both', 'Both'


class FinancialLine(BaseModel):
    LineType = FinancialLineLineType
    PeriodKind = FinancialLinePeriodKind
    AppliesTo = FinancialLineAppliesTo

    review = models.ForeignKey(FinancialReview, on_delete=models.CASCADE, related_name='lines')
    line_type = models.CharField(max_length=20, choices=LineType.choices, default=LineType.REPORTED)
    period_label = models.CharField(max_length=20)
    period_kind = models.CharField(max_length=20, choices=PeriodKind.choices)
    start_date = models.DateField()
    end_date = models.DateField()
    metric = models.CharField(max_length=60)
    description = models.CharField(max_length=255, null=True, blank=True)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    applies_to = models.CharField(max_length=20, choices=AppliesTo.choices, null=True, blank=True)
    source_file = models.ForeignKey(StoredFile, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    source_ref = models.CharField(max_length=120, null=True, blank=True)
    is_accepted = models.BooleanField(default=False)
    is_material_conflict = models.BooleanField(default=False)
    resolution_note = models.TextField(null=True, blank=True)
    resolved_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'deals_financial_line'
        db_table_comment = 'Reported figures and add-backs, each with its period and source.'
        indexes = [models.Index(fields=['review', 'period_label', 'metric'], name='fin_line_period_metric_idx')]
        constraints = [
            models.CheckConstraint(condition=Q(end_date__gte=F('start_date')), name='fin_line_period_dates'),
            models.CheckConstraint(
                condition=Q(resolved_at__isnull=True)
                | (Q(resolution_note__isnull=False) & ~Q(resolution_note='') & Q(resolved_by__isnull=False)),
                name='fin_line_resolution_needs_note',
            ),
            models.CheckConstraint(
                condition=~Q(line_type='adjustment') | Q(applies_to__isnull=False),
                name='fin_line_adjustment_applies_to',
            ),
            in_choices('line_type', FinancialLineLineType, 'fin_line_type_valid'),
            in_choices('period_kind', FinancialLinePeriodKind, 'fin_line_period_kind_valid'),
            in_choices('applies_to', FinancialLineAppliesTo, 'fin_line_applies_to_valid', nullable=True),
        ]

    def __str__(self):
        return f'{self.period_label} {self.metric} {self.amount}'


class FathomConnection(BaseModel):
    """A broker's own Fathom account (Preferences > Connections): their API key, kept encrypted, and the webhook
    DealHack set up in it. A key sees only that broker's calls, so each broker connects their own."""

    user = models.OneToOneField(USER, on_delete=models.CASCADE, related_name='fathom')
    key_encrypted = models.TextField()
    webhook_id = models.CharField(max_length=100, null=True, blank=True)
    webhook_secret_encrypted = models.TextField(null=True, blank=True)
    auto_create = models.BooleanField(default=False)  # a new seller call with no matching deal becomes a deal folder
    # The broker's own email domains (their brokerage, the Fathom recorder's): people there are colleagues, never the seller.
    team_domains = models.JSONField(default=list, blank=True)
    # A sync cut off at MAX_PAGES: {'since', 'started', 'cursor'}; the next run continues from the cursor.
    sync_state = models.JSONField(default=dict, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, null=True, blank=True)

    class Meta:
        db_table = 'deals_fathom_connection'
        db_table_comment = "A broker's own Fathom connection: encrypted API key and webhook."


class CallRecordState(models.TextChoices):
    NEW = 'new', 'New'  # no deal yet: waits on the Meetings page
    FILED = 'filed', 'Filed to a deal'
    DISMISSED = 'dismissed', 'Not a seller call'


class CallRecord(BaseModel):
    """One Fathom call of a broker: its details, summary and transcript, and the deal it was filed to."""
    State = CallRecordState

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name='calls')
    deal = models.ForeignKey(Deal, on_delete=models.SET_NULL, null=True, blank=True, related_name='calls')
    recording_id = models.BigIntegerField()
    title = models.CharField(max_length=300)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    invitees = models.JSONField(default=list, blank=True)
    summary = models.TextField(null=True, blank=True)
    transcript = models.TextField(null=True, blank=True)
    share_url = models.CharField(max_length=1000, null=True, blank=True)
    state = models.CharField(max_length=20, choices=CallRecordState.choices, default=CallRecordState.NEW)

    class Meta:
        db_table = 'deals_call_record'
        db_table_comment = "A broker's Fathom call and the deal it was filed to."
        constraints = [
            models.UniqueConstraint(fields=['user', 'recording_id'], name='call_unique_per_user'),
            in_choices('state', CallRecordState, 'call_state_valid'),
        ]
        indexes = [models.Index(fields=['user', 'state', 'started_at'], name='call_user_state_idx')]

    def __str__(self):
        return self.title


class CallConnection(BaseModel):
    """A broker's own Google or Microsoft account (Preferences > Calls & calendars, D81), so a booking can create a
    Google Meet or Teams meeting on their calendar. The tokens are kept encrypted and never sent to the client. Zoom
    has no row: it is the company's account, set up once in the server settings."""

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name='call_connections')
    provider = models.CharField(max_length=20)  # google | microsoft
    account_email = models.CharField(max_length=254, blank=True, default='')
    access_token_encrypted = models.TextField()
    refresh_token_encrypted = models.TextField(blank=True, default='')
    expires_at = models.DateTimeField()
    last_error = models.CharField(max_length=300, blank=True, default='')

    class Meta:
        db_table = 'deals_call_connection'
        db_table_comment = "Brokers' own Google or Microsoft accounts, used to create meetings with a call link."
        constraints = [models.UniqueConstraint(fields=['user', 'provider'], name='call_connection_user_provider')]


class MeetingBooking(BaseModel):
    """A call the broker booked with a seller on the Meetings page (D69); the seller gets an .ics invitation."""
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name='meeting_bookings')
    deal = models.ForeignKey(Deal, on_delete=models.SET_NULL, null=True, blank=True, related_name='meeting_bookings')
    title = models.CharField(max_length=200)
    attendee_name = models.CharField(max_length=200, blank=True, default='')
    attendee_email = models.EmailField(max_length=254)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    link = models.CharField(max_length=1000, blank=True, default='')
    notes = models.TextField(blank=True, default='')
    status = models.CharField(max_length=20, default='scheduled')  # scheduled | cancelled
    uid = models.CharField(max_length=120, unique=True)
    sequence = models.IntegerField(default=0)
    invited_at = models.DateTimeField(null=True, blank=True)
    # Fathom's recording of this meeting, once it arrives (D71): matched by the seller's email and the start time.
    call = models.OneToOneField(CallRecord, on_delete=models.SET_NULL, null=True, blank=True, related_name='booking')
    # The call service that made the meeting (D81): zoom, google, microsoft, or link (pasted by the broker).
    provider = models.CharField(max_length=20, default='link')
    external_id = models.CharField(max_length=200, blank=True, default='')
    # D108: a Zoom meeting also put on the broker's connected Google or Outlook calendar, which invites the seller ('' when
    # DealHack emails the invitation); Google Meet and Teams bookings leave it empty (their meeting is the calendar event).
    calendar = models.CharField(max_length=20, blank=True, default='')
    calendar_event_id = models.CharField(max_length=200, blank=True, default='')

    class Meta:
        db_table = 'deals_meeting_booking'
        db_table_comment = 'Calls booked with sellers from the Meetings page.'
        indexes = [models.Index(fields=['user', 'starts_at'], name='booking_user_start_idx')]
