from django.apps import AppConfig


class PatientPortalConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "patient_portal"

    def ready(self):
        import patient_portal.checks  # noqa: F401
        from django.db.backends.signals import connection_created
        from django.db.models.signals import post_migrate, post_save
        from prolog_surveys.models import SurveyResponse

        from patient_portal.setting_changes import install_after_migrate, watch_connection
        from patient_portal.survey_record_mapping import on_response_saved

        # A submitted response to a survey version with a record mapping writes
        # what it gives into the patient's record (survey_record_mapping).
        post_save.connect(on_response_saved, sender=SurveyResponse, dispatch_uid='survey_record_mapping')

        # Every change to an organization's settings or access is logged by
        # database triggers; these install them and tell them who (setting_changes).
        connection_created.connect(watch_connection, dispatch_uid='setting_change_context')
        post_migrate.connect(install_after_migrate, sender=self, dispatch_uid='setting_change_triggers')
