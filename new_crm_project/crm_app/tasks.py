import os
from celery import shared_task
import asyncio, logging, json, time
from crm_app.views.deepSA import upload_audio
from django.contrib.auth.models import User
from django.conf import settings

from crm_app.views.llama_call_score import transcribe_audio_file, process_azure_audio
from django.contrib.auth.models import User
from .models import AudioAnalysis


logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

INSTRUCTION_FILE = os.path.join(settings.BASE_DIR, 'crm_app', 'instructions.json')

@shared_task
def process_audio_in_background(audio_data_list, language_code, file_name_list, model_name, user_id, selected_fields=None):
    try:
        from django.contrib.auth.models import User
        user = User.objects.get(id=user_id)

        selected_fields_str = ','.join(selected_fields or [])

        class DummySession(dict):
            def __init__(self):
                super().__init__()
                self.modified = False
                self._session_key = f"dummy_{int(time.time())}"

            @property
            def session_key(self):
                return self._session_key


        class DummyRequest:
            def __init__(self, user):
                self.user = user
                self.session = DummySession()
                self.POST = {
                    'LLMEngine': 'LLAMA',
                    'selectedFields': selected_fields_str, 
                    'requestId': ''
                }

        dummy_request = DummyRequest(user)

        print(f"Received selected_fields in Celery task: {selected_fields_str}")
        print(f"DummyRequest.POST['selectedFields']: {dummy_request.POST['selectedFields']}")

        print(f"Running upload_audio with: {file_name_list}, model={model_name}, lang={language_code}, fields={selected_fields}")
        result = asyncio.run(upload_audio(audio_data_list, dummy_request, language_code, file_name_list, model_name, selected_fields))

        return result

    except Exception as e:
        import logging
        logging.error(f"Error in process_audio_in_background: {str(e)}", exc_info=True)
        return None




@shared_task()
def process_audio_in_background_azure(audio_path, audio_name, user_id, start_time, selected_fields=None):
    try:
        user = User.objects.get(id=user_id)
        selected_fields_str = ','.join(selected_fields or [])

        class DummyRequest:
            def __init__(self, user):
                self.user = user
                self.POST = {
                    'LLMEngine': 'LLAMA',
                    'selectedFields': selected_fields_str, 
                    'requestId': ''
                }

        dummy_request = DummyRequest(user)
        print(f"Received selected_fields in Celery task: {selected_fields_str}")
        print(f"DummyRequest.POST['selectedFields']: {dummy_request.POST['selectedFields']}")

        print(f"Running upload_audio with: {audio_name}, fields={selected_fields}")
        data = transcribe_audio_file(audio_path, dummy_request)
        if data:
            print(f"returning transcribe_audio_file data")
        result = asyncio.run(process_azure_audio(data, dummy_request, audio_path, audio_name, start_time, selected_fields=selected_fields))

        return result

    except Exception as e:
        return f"Azure processing failed: {str(e)}"
    

#  $env:DJANGO_SETTINGS_MODULE="new_crm_project.settings"; celery -A new_crm_project worker --loglevel=info --pool=solo
