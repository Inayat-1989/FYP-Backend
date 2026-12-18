from django.db import migrations

from voting.models import GENESIS_BALLOT_HASH, compute_anonymous_ballot_hash

IMMUTABLE_TABLES = (
    "voting_anonymousballot",
    "voting_ballotissuance",
    "voting_votingparticipation",
    "audit_auditevent",
    "elections_electionevent",
    "elections_eligiblevotersnapshot",
)


def backfill_ballot_hash_chain(apps, schema_editor) -> None:
    AnonymousBallot = apps.get_model("voting", "AnonymousBallot")
    grouped: dict[tuple[str, str], list] = {}
    for ballot in AnonymousBallot.objects.order_by("cast_at", "id"):
        key = (str(ballot.election_id), str(ballot.election_constituency_id))
        grouped.setdefault(key, []).append(ballot)

    for ballots in grouped.values():
        prev_hash = GENESIS_BALLOT_HASH
        for seq, ballot in enumerate(ballots, start=1):
            b_hash = compute_anonymous_ballot_hash(
                previous_ballot_hash=prev_hash,
                chain_sequence=seq,
                election_id=str(ballot.election_id),
                election_constituency_id=str(ballot.election_constituency_id),
                assembly_type=ballot.assembly_type,
                election_candidate_id=str(ballot.election_candidate_id),
                token_hash=ballot.token_hash,
                receipt_code=ballot.receipt_code,
            )
            AnonymousBallot.objects.filter(pk=ballot.pk).update(
                chain_sequence=seq,
                previous_ballot_hash=prev_hash,
                ballot_hash=b_hash,
            )
            prev_hash = b_hash


def install_pg_immutability_triggers(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            """
            CREATE OR REPLACE FUNCTION evoting_forbid_immutable_mutation()
            RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'EVOTING_IMMUTABILITY_VIOLATION: % on immutable table % is strictly forbidden.',
                    TG_OP, TG_TABLE_NAME
                    USING ERRCODE = '42501';
            END;
            $$ LANGUAGE plpgsql;
            """,
        )
        for table in IMMUTABLE_TABLES:
            trigger_name = f"trg_{table}_immutable"
            cursor.execute(f"DROP TRIGGER IF EXISTS {trigger_name} ON {table};")
            cursor.execute(
                f"""
                CREATE TRIGGER {trigger_name}
                BEFORE UPDATE OR DELETE ON {table}
                FOR EACH ROW
                EXECUTE FUNCTION evoting_forbid_immutable_mutation();
                """,
            )


def uninstall_pg_immutability_triggers(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        for table in IMMUTABLE_TABLES:
            trigger_name = f"trg_{table}_immutable"
            cursor.execute(f"DROP TRIGGER IF EXISTS {trigger_name} ON {table};")
        cursor.execute("DROP FUNCTION IF EXISTS evoting_forbid_immutable_mutation();")


class Migration(migrations.Migration):
    dependencies = [
        ("voting", "0004_anonymousballot_ballot_hash_and_more"),
        ("audit", "0001_initial"),
        ("elections", "0002_election_deleted_at_election_deleted_by_and_more"),
    ]

    operations = [
        migrations.RunPython(backfill_ballot_hash_chain, migrations.RunPython.noop),
        migrations.RunPython(install_pg_immutability_triggers, uninstall_pg_immutability_triggers),
    ]
