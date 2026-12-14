from django.core.management.base import BaseCommand, CommandError

from accounts.models import AdministrativeUser
from core.enums import AdminRole


class Command(BaseCommand):
    help = "Create or update an administrative user with password, role, OTP email, and Layer-3 PIN."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--username", required=True)
        parser.add_argument("--email", required=True)
        parser.add_argument("--password", required=True)
        parser.add_argument("--pin", required=True)
        parser.add_argument(
            "--role",
            default=AdminRole.CREATOR_SUPERUSER,
            choices=AdminRole.values,
        )
        parser.add_argument("--otp-email", default="")

    def handle(self, *args, **options) -> None:
        username = options["username"].strip()
        email = options["email"].strip().lower()
        role = options["role"]
        otp_email = options["otp_email"].strip().lower()

        if role not in AdminRole.values:
            raise CommandError(f"Unsupported admin role: {role}")

        user, created = AdministrativeUser.objects.get_or_create(
            username=username,
            defaults={
                "email": email,
                "otp_email": otp_email,
                "role": role,
                "is_active": True,
                "is_staff": role in {AdminRole.CREATOR_SUPERUSER, AdminRole.SUPER_ADMIN},
                "is_superuser": role == AdminRole.CREATOR_SUPERUSER,
            },
        )
        user.email = email
        user.otp_email = otp_email
        user.role = role
        user.is_active = True
        user.is_staff = role in {AdminRole.CREATOR_SUPERUSER, AdminRole.SUPER_ADMIN}
        user.is_superuser = role == AdminRole.CREATOR_SUPERUSER
        user.set_password(options["password"])
        user.set_pin(options["pin"])
        user.save()

        verb = "Created" if created else "Updated"
        summary = (
            f"{verb} admin '{user.username}' ({user.role}) "
            f"with OTP email '{user.effective_otp_email}'."
        )
        self.stdout.write(self.style.SUCCESS(summary))
