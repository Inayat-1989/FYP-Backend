import uuid

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models
from django.utils import timezone


class NonDeletableQuerySet(models.QuerySet):
    """QuerySet that blocks bulk deletion of protected electoral records."""

    def delete(self):
        raise PermissionDenied("Deletion of protected electoral records is strictly forbidden.")


class NonDeletableManager(models.Manager.from_queryset(NonDeletableQuerySet)):
    """Default manager blocking bulk deletes on protected models."""


class SoftDeletableQuerySet(NonDeletableQuerySet):
    """QuerySet for soft-deletable models (blocks hard delete; supports active/deleted filtering)."""

    def active(self):
        return self.filter(is_deleted=False)

    def deleted(self):
        return self.filter(is_deleted=True)


class SoftDeletableManager(models.Manager.from_queryset(SoftDeletableQuerySet)):
    """Default manager returning only active (non-soft-deleted) records while still blocking hard deletes."""

    def get_queryset(self):
        return super().get_queryset().filter(is_deleted=False)


class ImmutableQuerySet(NonDeletableQuerySet):
    """QuerySet that blocks both bulk updates and bulk deletions."""

    def update(self, **kwargs):
        raise PermissionDenied("Modification of immutable electoral records is strictly forbidden.")


class ImmutableManager(models.Manager.from_queryset(ImmutableQuerySet)):
    """Default manager blocking bulk updates and bulk deletes on immutable models."""


class NonDeletableModel(models.Model):
    """Abstract base preventing record deletion (Voter, NadraCitizen, Election, etc.)."""

    objects = NonDeletableManager()

    class Meta:
        abstract = True

    def delete(self, *args, **kwargs):
        raise PermissionDenied(
            f"{self.__class__.__name__} records are protected and cannot be deleted.",
        )


class ImmutableModel(NonDeletableModel):
    """Abstract base preventing both updates and deletions (AnonymousBallot, AuditEvent)."""

    objects = ImmutableManager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs) -> None:
        if not self._state.adding:
            raise PermissionDenied(
                f"{self.__class__.__name__} records are immutable and cannot be updated.",
            )
        super().save(*args, **kwargs)


class UUIDTimeStampedModel(models.Model):
    """Abstract base model with UUID primary key and audit timestamps."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class AuditTrackedModel(UUIDTimeStampedModel):
    """Abstract base model adding created_by and updated_by actor tracking."""

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="%(app_label)s_%(class)s_created",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="%(app_label)s_%(class)s_updated",
    )

    class Meta:
        abstract = True


class SoftDeletableAuditModel(NonDeletableModel, AuditTrackedModel):
    """Tier-C master/draft model supporting traceable soft-delete + optimistic version while blocking hard delete."""

    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="%(app_label)s_%(class)s_deleted",
    )
    deletion_reason = models.TextField(blank=True)
    version = models.PositiveIntegerField(default=1)

    objects = SoftDeletableManager()
    all_objects = NonDeletableManager()

    class Meta:
        abstract = True

    def soft_delete(self, *, actor, reason: str) -> None:
        cleaned_reason = (reason or "").strip()
        if not cleaned_reason:
            raise ValidationError("A deletion reason is required to soft-delete an electoral record.")
        if self.is_deleted:
            return
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.deleted_by = actor
        self.deletion_reason = cleaned_reason
        self.updated_by = actor
        self.version = (self.version or 1) + 1
        self.save(
            update_fields=[
                "is_deleted",
                "deleted_at",
                "deleted_by",
                "deletion_reason",
                "updated_by",
                "version",
                "updated_at",
            ],
        )
