import uuid

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import models


class NonDeletableQuerySet(models.QuerySet):
    """QuerySet that blocks bulk deletion of protected electoral records."""

    def delete(self):
        raise PermissionDenied("Deletion of protected electoral records is strictly forbidden.")


class NonDeletableManager(models.Manager.from_queryset(NonDeletableQuerySet)):
    """Default manager blocking bulk deletes on protected models."""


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
