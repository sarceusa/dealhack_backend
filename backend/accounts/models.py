from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models

from dealhack.base import BaseModel, in_choices


class Organization(BaseModel):
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=60, unique=True)
    logo_key = models.CharField(max_length=500, null=True, blank=True)
    writing_rules = models.JSONField(default=dict, blank=True)
    listing_rules = models.JSONField(default=dict, blank=True)
    email_recipients = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    calendar_sheet_id = models.CharField(max_length=200, null=True, blank=True)
    calendar_tab = models.CharField(max_length=100, null=True, blank=True)
    calendar_rules = models.JSONField(default=dict, blank=True)
    budget_rules = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'accounts_organization'
        db_table_comment = 'A brokerage brand (Website Closers, SellerForce, DealPipe, ...).'
        ordering = ['name']

    def __str__(self):
        return self.name


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra):
        if not email:
            raise ValueError('An email address is required')
        user = self.model(email=self.normalize_email(email), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault('is_staff', False)
        extra.setdefault('is_superuser', False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault('is_staff', True)
        extra.setdefault('is_superuser', True)
        extra.setdefault('is_owner', True)
        if extra['is_staff'] is not True or extra['is_superuser'] is not True:
            raise ValueError('A superuser needs is_staff=True and is_superuser=True')
        return self._create_user(email, password, **extra)


class User(BaseModel, AbstractBaseUser, PermissionsMixin):
    """Staff login by email. Sellers do not get accounts; they use interview invitations.

    PermissionsMixin adds is_superuser, groups and user_permissions, which the Django admin needs.
    """

    email = models.EmailField(max_length=254, unique=True)
    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=40, null=True, blank=True)
    is_owner = models.BooleanField(default=False)
    is_staff = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    mfa_enabled = models.BooleanField(default=False)
    # Preferences (prototype renderSettings): display time zone and how notifications arrive.
    timezone = models.CharField(max_length=64, default='UTC')
    notify_pref = models.CharField(max_length=20, default='email_app')  # email_app | app | none
    mfa_secret_encrypted = models.TextField(null=True, blank=True, editable=False)
    # A new key being set up while 2FA is on: it replaces the active one only once a code from it is entered.
    mfa_pending_secret_encrypted = models.TextField(null=True, blank=True, editable=False)

    objects = UserManager()

    USERNAME_FIELD = 'email'
    EMAIL_FIELD = 'email'
    REQUIRED_FIELDS = ['full_name']

    class Meta:
        db_table = 'accounts_user'
        db_table_comment = 'Staff login. Sellers do not get accounts; they use invitations.'

    def __str__(self):
        return self.email

    def get_full_name(self):
        return self.full_name

    def get_short_name(self):
        return self.full_name.split(' ')[0] if self.full_name else self.email


class MembershipRole(models.TextChoices):
    BROKER = 'broker', 'Broker'
    ADMIN = 'admin', 'Admin'


class Membership(BaseModel):
    Role = MembershipRole

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='memberships')
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name='memberships')
    role = models.CharField(max_length=20, choices=Role.choices)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = 'accounts_membership'
        db_table_comment = "A user's role inside one brand."
        constraints = [
            models.UniqueConstraint(fields=['user', 'organization', 'role'], name='membership_unique_role'),
            in_choices('role', MembershipRole, 'membership_role_valid'),
        ]

    def __str__(self):
        return f'{self.user} · {self.organization} · {self.role}'
