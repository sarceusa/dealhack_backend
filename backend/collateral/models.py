from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Length
from django.db.models.lookups import LessThanOrEqual

from dealhack.base import BaseModel, in_choices
from operations.models import ChangeProposalScope

USER = settings.AUTH_USER_MODEL
FILE = 'deals.StoredFile'

# Approved, superseded and withdrawn versions are frozen by a PostgreSQL trigger.
LOCKED_STATUSES = ('approved', 'superseded', 'withdrawn')


def max_length_check(field, limit, name):
    return models.CheckConstraint(condition=Q(LessThanOrEqual(Length(field), limit)), name=name)


class CimVersionStatus(models.TextChoices):
    QUEUED = 'queued', 'Queued'
    GENERATING = 'generating', 'Generating'
    QA = 'qa', 'QA'
    READY = 'ready', 'Ready'
    APPROVED = 'approved', 'Approved'
    SUPERSEDED = 'superseded', 'Superseded'
    WITHDRAWN = 'withdrawn', 'Withdrawn'
    FAILED = 'failed', 'Failed'


class CimVersion(BaseModel):
    Status = CimVersionStatus

    deal = models.ForeignKey('deals.Deal', on_delete=models.PROTECT, related_name='cim_versions')
    number = models.IntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    financial_review = models.ForeignKey('deals.FinancialReview', on_delete=models.PROTECT, related_name='cim_versions')
    interview_version = models.ForeignKey('interviews.InterviewVersion', on_delete=models.PROTECT, related_name='cim_versions')
    template_key = models.CharField(max_length=60)
    source_hash = models.CharField(max_length=64)
    pages = models.JSONField(default=list, blank=True)
    # Placed images when this version was built ([[slot, file id, sha256], ...]); a later change makes an approved
    # version out of date (deals.validity).
    images = models.JSONField(default=list, blank=True)
    # Every rendered slide, in order: [{'file', 'page', 'kind', 'label'}] (D91), so the CIM page shows the cover, notice, contents
    # and each continuation slide too. Empty for versions rendered before it: they show one picture a page.
    slides = models.JSONField(default=list, blank=True)
    pptx_file = models.ForeignKey(FILE, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    pdf_file = models.ForeignKey(FILE, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    approved_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'collateral_cim_version'
        db_table_comment = 'Offering memorandum version. Approved content is locked.'
        constraints = [
            models.UniqueConstraint(fields=['deal', 'number'], name='cim_unique_number'),
            models.UniqueConstraint(fields=['deal'], condition=Q(status='approved'), name='one_approved_cim'),
            in_choices('status', CimVersionStatus, 'cim_status_valid'),
        ]

    def __str__(self):
        return f'{self.deal.code} CIM v{self.number}'


class ListingVersionStatus(models.TextChoices):
    DRAFT = 'draft', 'Draft'
    READY = 'ready', 'Ready'
    APPROVED = 'approved', 'Approved'
    SUPERSEDED = 'superseded', 'Superseded'


class ListingVersion(BaseModel):
    Status = ListingVersionStatus

    deal = models.ForeignKey('deals.Deal', on_delete=models.PROTECT, related_name='listing_versions')
    number = models.IntegerField()
    cim = models.ForeignKey(CimVersion, on_delete=models.PROTECT, related_name='listing_versions')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    marketplace = models.TextField()
    overview = models.JSONField()
    available_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'collateral_listing_version'
        db_table_comment = 'Marketplace text and Company Overview.'
        constraints = [
            models.UniqueConstraint(fields=['deal', 'number'], name='listing_unique_number'),
            models.UniqueConstraint(fields=['deal'], condition=Q(status='approved'), name='one_approved_listing'),
            models.CheckConstraint(
                condition=~Q(status='approved') | Q(LessThanOrEqual(Length('marketplace'), 4000)),
                name='marketplace_max_4000',
            ),
            in_choices('status', ListingVersionStatus, 'listing_status_valid'),
        ]

    def __str__(self):
        return f'{self.deal.code} listing v{self.number}'


class ListingInfoTier(models.TextChoices):
    SHOWCASE = 'showcase', 'Showcase'
    DIAMOND = 'diamond', 'Diamond'
    NEEDS_CONFIRMATION = 'needs_confirmation', 'Needs confirmation'


class ListingInfo(BaseModel):
    Tier = ListingInfoTier

    listing = models.OneToOneField(ListingVersion, on_delete=models.CASCADE, related_name='info')
    website_title = models.CharField(max_length=200)
    bbs_title = models.CharField(max_length=100)
    bbs_subtitle = models.CharField(max_length=100)
    tier = models.CharField(max_length=20, choices=Tier.choices)
    tier_reason = models.TextField()
    representation_line = models.CharField(max_length=200)
    channels = models.JSONField(default=list, blank=True)
    form_file = models.ForeignKey(FILE, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    # Administrative tier override: bound to the tier inputs it was made against (stale once they change).
    tier_override = models.CharField(max_length=20, choices=Tier.choices, null=True, blank=True)
    override_reason = models.TextField(null=True, blank=True)
    override_evidence = models.ForeignKey(FILE, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    override_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    override_at = models.DateTimeField(null=True, blank=True)
    override_inputs_hash = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = 'collateral_listing_info'
        db_table_comment = 'Listing Info for Admin.'
        constraints = [
            max_length_check('website_title', 140, 'website_title_max_140'),
            max_length_check('bbs_title', 70, 'bbs_title_max_70'),
            max_length_check('bbs_subtitle', 70, 'bbs_subtitle_max_70'),
            in_choices('tier', ListingInfoTier, 'listing_info_tier_valid'),
        ]

    def __str__(self):
        return self.website_title


class ReviewItemKind(models.TextChoices):
    REVISION = 'revision', 'Revision request'
    FINDING = 'finding', 'Finding'


class ReviewItemCheckType(models.TextChoices):
    FINANCIAL = 'financial', 'Financial'
    EDITORIAL = 'editorial', 'Editorial'
    VISUAL = 'visual', 'Visual'
    ANONYMITY = 'anonymity', 'Anonymity'
    FORMAT = 'format', 'Format'


class ReviewItemSeverity(models.TextChoices):
    CRITICAL = 'critical', 'Critical'
    MAJOR = 'major', 'Major'
    MINOR = 'minor', 'Minor'
    INFO = 'info', 'Info'


class ReviewItemStatus(models.TextChoices):
    OPEN = 'open', 'Open'
    FIXED = 'fixed', 'Fixed'
    WAIVED = 'waived', 'Waived'
    REJECTED = 'rejected', 'Rejected'


class ReviewItem(BaseModel):
    Kind = ReviewItemKind
    CheckType = ReviewItemCheckType
    Severity = ReviewItemSeverity
    Status = ReviewItemStatus

    deal = models.ForeignKey('deals.Deal', on_delete=models.PROTECT, related_name='review_items')
    cim = models.ForeignKey(CimVersion, on_delete=models.PROTECT, null=True, blank=True, related_name='review_items')
    listing = models.ForeignKey(ListingVersion, on_delete=models.PROTECT, null=True, blank=True, related_name='review_items')
    # INT-05: the Editor Agent's findings on a Seller Interview, each on one of its questions (interviews.editorial).
    # A question that is removed or replaced (Regenerate, version restore) leaves its finding without a question; such
    # a finding is no longer shown.
    interview = models.ForeignKey('interviews.Interview', on_delete=models.PROTECT, null=True, blank=True,
                                  related_name='review_items')
    question = models.ForeignKey('interviews.Question', on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name='review_items')
    page_number = models.IntegerField(null=True, blank=True)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    check_type = models.CharField(max_length=20, choices=CheckType.choices, null=True, blank=True)
    severity = models.CharField(max_length=20, choices=Severity.choices, null=True, blank=True)
    message = models.TextField()
    category = models.CharField(max_length=60, null=True, blank=True)
    # OWN-03: who a correction applies to (company, industry, brand or platform); suggested by cim.classify_scope,
    # changeable by the broker. Owner learning groups repeated corrections by it. Empty on older requests.
    scope = models.CharField(max_length=20, choices=ChangeProposalScope.choices, null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    created_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    waived_by = models.ForeignKey(USER, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    waiver_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = 'collateral_review_item'
        db_table_comment = 'Broker revision requests and editor / automated findings.'
        indexes = [models.Index(fields=['deal', 'status'], name='review_item_deal_status_idx')]
        constraints = [
            models.CheckConstraint(
                condition=~(Q(severity='critical') & Q(status__in=['waived', 'rejected'])),
                name='critical_not_waived',
            ),
            models.CheckConstraint(
                condition=~Q(kind='finding') | (Q(check_type__isnull=False) & Q(severity__isnull=False)),
                name='finding_has_check_and_severity',
            ),
            models.CheckConstraint(  # a review item is about one document at most: a CIM, a listing or an interview
                condition=(Q(cim__isnull=True) | (Q(listing__isnull=True) & Q(interview__isnull=True)))
                & (Q(listing__isnull=True) | Q(interview__isnull=True)),
                name='review_item_one_document',
            ),
            models.CheckConstraint(
                condition=Q(question__isnull=True) | Q(interview__isnull=False),
                name='review_item_question_has_interview',
            ),
            in_choices('kind', ReviewItemKind, 'review_item_kind_valid'),
            in_choices('check_type', ReviewItemCheckType, 'review_item_check_type_valid', nullable=True),
            in_choices('severity', ReviewItemSeverity, 'review_item_severity_valid', nullable=True),
            in_choices('status', ReviewItemStatus, 'review_item_status_valid'),
            in_choices('scope', ChangeProposalScope, 'review_item_scope_valid', nullable=True),
        ]

    def __str__(self):
        return self.message[:80]


class BuyerQaPack(BaseModel):
    deal = models.ForeignKey('deals.Deal', on_delete=models.PROTECT, related_name='buyer_qa_packs')
    number = models.IntegerField()
    items = models.JSONField()
    approved_at = models.DateTimeField(null=True, blank=True)
    file = models.ForeignKey(FILE, on_delete=models.PROTECT, null=True, blank=True, related_name='+')

    class Meta:
        db_table = 'collateral_buyer_qa_pack'
        constraints = [models.UniqueConstraint(fields=['deal', 'number'], name='buyer_qa_pack_unique_number')]

    def __str__(self):
        return f'{self.deal.code} buyer Q&A #{self.number}'


class Launch(BaseModel):
    deal = models.ForeignKey('deals.Deal', on_delete=models.PROTECT, related_name='launches')
    number = models.IntegerField(default=0)
    has_material_changes = models.BooleanField(default=False)
    change_notes = models.TextField(null=True, blank=True)
    listing = models.ForeignKey(ListingVersion, on_delete=models.PROTECT, null=True, blank=True, related_name='launches')
    cim = models.ForeignKey(CimVersion, on_delete=models.PROTECT, null=True, blank=True, related_name='launches')
    channels = models.JSONField(default=list, blank=True)
    renewal_instructions = models.TextField(blank=True, default='')
    # Relaunch plan (prototype G1.6.2 relaunchPlan): what changed, the new price, and source records it reopened.
    areas = models.JSONField(default=list, blank=True)
    new_asking_price = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    reopen = models.JSONField(default=list, blank=True)
    # Administrative launch events (acknowledgement, publication), each bound to the package it refers to.
    events = models.JSONField(default=list, blank=True)
    # Admin package preparations: [{at, by, trigger, hash, complete, missing, emailed, formFileId}] (newest last).
    packages = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = 'collateral_launch'
        db_table_comment = 'Number 0 is the first launch; later numbers are relaunches.'
        constraints = [models.UniqueConstraint(fields=['deal', 'number'], name='launch_unique_number')]

    def __str__(self):
        return f'{self.deal.code} launch #{self.number}'


class SlotPeriod(models.TextChoices):
    AM = 'am', 'AM'
    PM = 'pm', 'PM'


class SlotStatus(models.TextChoices):
    RESERVED = 'reserved', 'Reserved'
    CONFIRMED = 'confirmed', 'Confirmed'
    RELEASED = 'released', 'Released'


class Slot(BaseModel):
    Period = SlotPeriod
    Status = SlotStatus

    organization = models.ForeignKey('accounts.Organization', on_delete=models.PROTECT, related_name='slots')
    slot_date = models.DateField()
    period = models.CharField(max_length=20, choices=Period.choices)
    launch = models.ForeignKey(Launch, on_delete=models.PROTECT, null=True, blank=True, related_name='slots')
    status = models.CharField(max_length=20, choices=Status.choices)
    is_extra = models.BooleanField(default=False)  # an additional email blast; the launch's main slot has is_extra=False
    sheet_cell = models.CharField(max_length=20, null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'collateral_slot'
        db_table_comment = 'The unique constraint prevents double booking.'
        constraints = [
            models.UniqueConstraint(
                fields=['organization', 'slot_date', 'period'], condition=~Q(status='released'), name='no_double_booking',
            ),
            models.CheckConstraint(condition=~Q(status='confirmed') | Q(confirmed_at__isnull=False), name='confirmed_has_time'),
            in_choices('period', SlotPeriod, 'slot_period_valid'),
            in_choices('status', SlotStatus, 'slot_status_valid'),
        ]

    def __str__(self):
        return f'{self.organization} {self.slot_date} {self.period}'
