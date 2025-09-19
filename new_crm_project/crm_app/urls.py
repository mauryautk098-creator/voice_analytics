from django.urls import path
from .views.audit_views import *
from .views.ev_llma_views import *
from .views.lll_views import *
from .views.admin_views import *
from .views import *
from .views.audit_views import *

urlpatterns = [

    #dashboard - landing page
    path('', dashboard, name="dashboard"),

    #Django routes
    path('index/', index, name="index"),
    path('audioanalysis/', audio_analysis, name="audio-analysis"),
    path('get-aqm-data/', get_aqm_data, name='get-aqm-data'),
    path('upload-file/', upload_file, name="upload-file"),
    path('store-upload-file/', storeUploadFile, name="store-upload-file"),

    #FastAPI routes
    path('upload-for-aqm/', aqm, name="upload-for-aqm"),
    path('call-llama-api/', call_llama_api, name="call-llama-api"),
    path('process-excel/', process_excel, name="process-excel"),


    path('upload-lll-audio/', upload_lll_audio, name="upload-lll-audio"),

    path('download-files/', download_files, name='download_files'),  # New route
    path('download-file/<str:file_name>/', download_file, name='download_file'),

    #Instructions urls
    path('instructions/', instructionsView, name="instructions"),
    path('save-instructions/', save_instructions, name='save_instructions'),
    path('load-instructions/', load_instructions, name='load_instructions'),


    path('logout/', custom_logout, name='custom_logout'),
    path('signup/', custom_signup, name='custom_signup'),
    path('login/', custom_login , name="custom_login" ), 
    
    path('user-profile/', user_profile, name='profile'),
    path('user/', user2, name='profiles'),


    path('save-metadata/', save_metadata, name='save_metadata'),
    path('load-metadata/', load_metadata, name='load_metadata'),

    # admin apis
    path('api/admin/users/', list_company_users),
    path('api/admin/users/<int:id>/', update_delete_user),
    path('api/admin/audio/', list_company_audio),
    path('api/admin/audio/<int:id>/', delete_audio),

    path('analysis-status/<str:filename>/', get_audio_analysis_status, name='analysis_status'),
    path('task-status/<str:task_id>/', get_task_status, name='task_status'),
    path('task-status/<str:task_id>/', check_azure_task_status, name='task_status_azure'),

    path('reset_password/', reset_password, name='reset_password'),


]



