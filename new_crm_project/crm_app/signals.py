from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth.models import User
from .models import UserProfile, Company

@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, **kwargs):
    if created:
        default_company = Company.objects.first()
        UserProfile.objects.create(
            user=instance,
            company=default_company,  
        )