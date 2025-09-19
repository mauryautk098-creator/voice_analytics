from django.contrib.auth.backends import ModelBackend
from django.contrib.auth import get_user_model
from crm_app.models import UserProfile

UserModel = get_user_model()

class EmployeeIDBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        print(f"[DEBUG] EmployeeIDBackend called with username={username}, password={password}")
        if username is None or password is None:
            return None
        try:
            profile = UserProfile.objects.get(emp_id=username)
            print(f"[DEBUG] Found profile: {profile}")
            user = profile.user
        except UserProfile.DoesNotExist:
            print("[DEBUG] No profile found with that emp_id")
            return None

        if user.check_password(password):
            print("[DEBUG] Password OK, returning user")
            return user
        print("[DEBUG] Password invalid")
        return None



# class EmailBackend(ModelBackend):
#     def authenticate(self, request, username=None, password=None, **kwargs):
#         UserModel = get_user_model()
#         try:
#             user = UserModel.objects.get(email=username)

#             if user.check_password(password):
#                 return user
#             return None
#         except UserModel.DoesNotExist:
#             return None

#     def get_user(self, user_id):
#         UserModel = get_user_model()
#         try:
#             return UserModel.objects.get(pk=user_id)
#         except UserModel.DoesNotExist:
#             return None


