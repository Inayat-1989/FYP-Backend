from celery import shared_task

from imports.models import DataImport
from imports.services import validate_data_import


@shared_task(name="imports.validate_data_import")
def validate_data_import_task(data_import_id: str) -> str:
    data_import = DataImport.objects.get(id=data_import_id)
    validate_data_import(data_import)
    return data_import.status
