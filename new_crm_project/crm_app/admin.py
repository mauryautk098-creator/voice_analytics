from django.contrib import admin
from .models import Company, UserProfile, AudioAnalysis

@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ('company_id', 'company_name', 'created_at')
    search_fields = ('company_name',)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'company', 'role', 'email_verified')
    list_filter = ('role', 'company')


@admin.register(AudioAnalysis)
class AudioAnalysisAdmin(admin.ModelAdmin):
    list_display = ('audio_name', 'user', 'company', 'created_at')
    search_fields = ('audio_name',)
    list_filter = ('company',)
