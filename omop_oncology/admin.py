from django.contrib import admin
from .models import Episode, EpisodeEvent, CancerModifier, StemTable, Histology


@admin.register(Episode)
class EpisodeAdmin(admin.ModelAdmin):
    list_display = ('episode_id', 'person', 'episode_concept', 'episode_start_date', 'episode_end_date')
    list_filter = ('episode_concept', 'episode_type_concept')
    search_fields = ('episode_id', 'person__person_id')
    date_hierarchy = 'episode_start_date'

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if obj.start_date_unknown and 'episode_start_date' in form.changed_data:
            from omop_core.services.episode_service import mark_start_unknown
            from omop_core.services.patient_record_service import refresh_patient_record

            mark_start_unknown(obj, False)
            refresh_patient_record(obj.person)


@admin.register(EpisodeEvent)
class EpisodeEventAdmin(admin.ModelAdmin):
    list_display = ('episode_id', 'event_id', 'episode_event_field_concept')
    search_fields = ('episode_id', 'event_id')


@admin.register(CancerModifier)
class CancerModifierAdmin(admin.ModelAdmin):
    list_display = ('cancer_modifier_id', 'person', 'cancer_modifier_concept')
    list_filter = ('cancer_modifier_concept',)
    search_fields = ('cancer_modifier_id', 'person__person_id')


@admin.register(StemTable)
class StemTableAdmin(admin.ModelAdmin):
    list_display = ('id', 'person', 'domain_id', 'concept', 'start_date')
    list_filter = ('domain_id', 'concept')
    search_fields = ('id', 'person__person_id')
    date_hierarchy = 'start_date'


@admin.register(Histology)
class HistologyAdmin(admin.ModelAdmin):
    list_display = ('histology_id', 'person', 'concept', 'histology_date')
    list_filter = ('concept', 'histology_type_concept')
    search_fields = ('histology_id', 'person__person_id')
    date_hierarchy = 'histology_date'
