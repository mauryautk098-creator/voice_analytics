# models.py
from django.db import models
from django.contrib.auth.models import User

class Company(models.Model):
    company_id = models.AutoField(primary_key=True)
    company_name = models.CharField(max_length=255, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.company_name

class UserProfile(models.Model):
    ROLE_CHOICES = [
        ('user', 'User'),
        ('admin', 'Admin'),
        ('superadmin', 'Superadmin'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='users', null=True, blank=True)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='user')

    # API fields
    emp_id = models.CharField(max_length=20, unique=True, blank=True, null=True)  # Maps to EmployeeID
    designation = models.CharField(max_length=100, blank=True)  # Maps to Designation
    phone_number = models.CharField(max_length=15, blank=True, null=True)  # Maps to mobile
    date_of_joining = models.DateField(blank=True, null=True)  # Maps to DOJ
    client_name = models.CharField(max_length=100, blank=True, null=True)
    process = models.CharField(max_length=100, blank=True, null=True)
    sub_process = models.CharField(max_length=100, blank=True, null=True)
    primary_language = models.CharField(max_length=50, blank=True, null=True)
    secondary_language = models.CharField(max_length=50, blank=True, null=True)
    profile_photo = models.ImageField(upload_to='profile_photos/', null=True, blank=True)
    email_verified = models.BooleanField(default=False)

    def __str__(self):
        company_name = self.company.company_name if self.company else "No Company"
        return f'{self.user.username} ({self.role}) - {company_name}'


class AudioAnalysis(models.Model):
    id = models.AutoField(primary_key = True)
    audio_name = models.CharField(max_length=255)
    json_data = models.TextField()
    aqm_data = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='audio_analysis')
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='audio_files', null=True, blank=True)
    objects = models.Manager()

    def __str__(self):
        return self.audio_name

class InsightCompliance(models.Model):
    id = models.AutoField(primary_key=True)
    audio_analysis = models.ForeignKey(AudioAnalysis, on_delete=models.CASCADE, related_name='insight_compliances')
    compliance_json = models.CharField(max_length=255, null=True, blank=True)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='insight_compliances', null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'insight_compliance'

    def __str__(self):
        return f"InsightCompliance {self.id} - AudioAnalysis {self.audio_analysis.id}"


class InsightSentiment(models.Model):
    id = models.AutoField(primary_key=True)
    audio_analysis = models.ForeignKey(AudioAnalysis, on_delete=models.CASCADE, related_name='insight_sentiments')
    sentiment = models.CharField(max_length=45, null=True, blank=True)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='insight_sentiments', null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'insight_sentiment'

    def __str__(self):
        return f"InsightSentiment {self.id} - AudioAnalysis {self.audio_analysis.id}"

