from datetime import datetime

from django.shortcuts import render
import os
import time
import threading
import logging
import pandas as pd
import asyncio
from django.http import FileResponse, HttpResponseNotFound
from django.views.decorators.csrf import csrf_exempt
from django.core.files.storage import default_storage
from django.conf import settings
import azure.cognitiveservices.speech as speechsdk
from numpy.ma.core import negative
from ..utils import save_to_excel
from .deepSA import upload_audio as deepgram_upload_audio
from .ev_llma_views import process_excel
from django.http import JsonResponse

# Azure Speech Services credentials
speech_key = "a0471d8aca38459b8dbb0662e3827c8d"
service_region = "centralindia"


transcription_complete = threading.Event()

def conversation_transcriber_transcribed_cb(evt: speechsdk.SpeechRecognitionEventArgs, utterances_text,
                                            transcription_text):
    if evt.result.reason == speechsdk.ResultReason.RecognizedSpeech:
        utterances_text.append(f"Speaker {evt.result.speaker_id}: {evt.result.text}")
        transcription_text.append(evt.result.text)
    elif evt.result.reason == speechsdk.ResultReason.NoMatch:
        print(f'\tNOMATCH: Speech could not be TRANSCRIBED: {evt.result.no_match_details}')

def conversation_transcriber_session_stopped_cb(evt: speechsdk.SessionEventArgs):
    transcription_complete.set()

def transcribe_audio_file(audio_file_path, request, language="hi-IN"):
    utterances_text = []
    transcription_text = []
    global transcription_complete
    transcription_complete.clear()

    speech_config = speechsdk.SpeechConfig(subscription=speech_key, region=service_region)
    speech_config.speech_recognition_language = language
    speech_config.set_property(property_id=speechsdk.PropertyId.SpeechServiceResponse_DiarizeIntermediateResults,
                               value='true')

    audio_config = speechsdk.audio.AudioConfig(filename=audio_file_path)
    conversation_transcriber = speechsdk.transcription.ConversationTranscriber(speech_config=speech_config,
                                                                               audio_config=audio_config)

    conversation_transcriber.transcribed.connect(
        lambda evt: conversation_transcriber_transcribed_cb(evt, utterances_text, transcription_text))
    conversation_transcriber.session_stopped.connect(conversation_transcriber_session_stopped_cb)

    conversation_transcriber.start_transcribing_async()
    transcription_complete.wait()

    diarization_result = " ".join(utterances_text)
    full_transcription = " ".join(transcription_text)
    return diarization_result, full_transcription


def process_files_in_folder(audio_file_paths, request, voice_to_text_engine, language_code, model_name, selected_fields):
    # Lists to store results for each file
    results = []
    # results.clear()

    # Create a new event loop for this thread
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        for audio_file_path in audio_file_paths:
            file_name = os.path.basename(audio_file_path)
            start_time = time.time()
            try:
                if voice_to_text_engine == 'Deepgram':
                    logging.info(f"Processing {file_name} with Deepgram")
                    with open(audio_file_path, 'rb') as f:
                        audio_data = f.read()
                    # Run the async upload_audio function
                    result = loop.run_until_complete(deepgram_upload_audio([audio_data], request, language_code, [file_name], model_name, selected_fields))
                    diarization_result = " ".join(
                        f"Speaker {utt['speaker']}: {utt['transcript']}"
                        for utt in result['analysis_results']['diarized_transcription']
                    )
                    full_transcription = result['analysis_results'].get('full_transcription', diarization_result)

                else:
                    logging.info("Beginning process with Azure")
                    diarization_result, full_transcription = transcribe_audio_file(audio_file_path, request, language_code)

                # Calculate processing time
                processing_time = time.time() - start_time
                results.append({
                    'File Name': file_name,
                    'Diarization Result': diarization_result,
                    'Transcription': full_transcription,
                    'Processing Time (seconds)': processing_time
                })

            except Exception as e:
                logging.error(f"Error processing {file_name}: {str(e)}", exc_info=True)
                results.append({
                    'File Name': file_name,
                    'Diarization Result': f'Error: {str(e)}',
                    'Transcription': '',
                    'Processing Time (seconds)': 0
                })

        # Save results to Excel
        if results:
            print("second savetoexcel")
            save_to_excel(results, request, selected_fields)


    finally:
        # Clean up the event loop
        loop.close()

# def save_to_excel(results, request=None):
#     df = pd.DataFrame(results)
#     excel_files_in_dir = os.path.join(settings.MEDIA_ROOT, 'excel_files', 'transcribed')
#     timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
#     os.makedirs(excel_files_in_dir, exist_ok=True)
#     transcribed_filename = f'EV_vehicles_{timestamp}.xlsx'
#     transcribed_file_path = os.path.join(excel_files_in_dir, transcribed_filename)

#     logging.info("Hi I am in savetoexcel")
#     df.to_excel(transcribed_file_path, index=False)
#     logging.info(f"Transcribed Excel saved at: {transcribed_file_path}")

#     process_excel(transcribed_file_path, request)

#     request.session['transcribed_excel'] = transcribed_filename
#     request.session.modified = True
#     logging.info(f"Set transcribed_excel={transcribed_filename}, Session ID: {request.session.session_key}")

@csrf_exempt
def upload_lll_audio(request):
    if request.method == "POST":
        request_id = request.POST.get('requestId')

        uploaded_lll_audio = os.path.join(settings.MEDIA_ROOT, "lll_audio")
        os.makedirs(uploaded_lll_audio, exist_ok=True)

        # Force session creation
        if not request.session.session_key:
            request.session.save()
        logging.info(f"Upload started, Session ID: {request.session.session_key}")

        files = request.FILES.getlist("voiceFile[]")
        chosen_llm_model = request.POST.get('LLMEngine', 'LLAMA')
        voice_to_text_engine = request.POST.get('voiceToTextEngine', 'Azure')
        selected_language = request.POST.get('selectedLanguage', 'English')
        selected_fields = request.POST.get('selectedFields', '').split(',')

        if chosen_llm_model.upper() == 'Qwen':
            return JsonResponse({"error": "Qwen is currently under setup, please go with Llama."}, status=400)

        print("above deepgram select")
        if voice_to_text_engine == "Deepgram":
            if selected_language == "English":
                model_name = "nova-3-general"
                language_code = "en-IN"
            else:
                model_name = "nova-2-general"
                language_code = "hi-Latn"
        else:
            language_code = "en" if selected_language == "English" else "hi-IN"

        print("empty list")
        my_audio_file_path = []
        for file in files:
            base_name, file_extension = file.name.rsplit('.', 1)
            current_time = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
            new_file_name = (
                f"{base_name}_"
                f"{voice_to_text_engine}_"
                f"{selected_language}_"
                f"{chosen_llm_model}_"
                f"{current_time}.{file_extension}"
            )
            relative_path = os.path.join("lll_audio", new_file_name)
            default_storage.save(relative_path, file)

            full_path = os.path.join(settings.MEDIA_ROOT, relative_path)
            my_audio_file_path.append(full_path)
            print("my_audio_file_path", my_audio_file_path)

        try:
            process_files_in_folder(my_audio_file_path, request, voice_to_text_engine, language_code, model_name, selected_fields)
            transcribed_excel = request.session.get('transcribed_excel', '')
            request.session[f'transcribed_excel_{request_id}'] = transcribed_excel
            request.session[f'final_excel_{request_id}'] = request.session.get('final_excel', '')
            request.session.modified = True
            logging.info(f"Set transcribed_excel={transcribed_excel}, Session ID: {request.session.session_key}")
            return JsonResponse({
                "status": "success",
                "redirect": "/download-files/",
                "transcribed_excel": transcribed_excel,
                "request_id": request_id
            })
        except Exception as e:
            logging.error(f"Error in upload_lll_audio: {str(e)}", exc_info=True)
            return JsonResponse({"error": f"Upload failed: {str(e)}"}, status=500)

    return JsonResponse({"error": "Method not allowed."}, status=405)


def download_transcribed_excel(request):
    request_id = request.GET.get('request_id', '')
    logging.info(f"Download transcribed, Session ID: {request.session.session_key}, Session contents: {request.session.items()}")
    filename = request.session.get(f'transcribed_excel_{request_id}')
    print("Transcribed session data:", filename)
    if not filename:
        return HttpResponseNotFound("No transcribed file found in session.")

    file_path = os.path.join(settings.MEDIA_ROOT, 'excel_files', 'transcribed', filename)
    if os.path.exists(file_path):
        return FileResponse(open(file_path, "rb"), as_attachment=True, filename=filename)  # No session clearing
    return HttpResponseNotFound(f"Transcribed file not found at: {file_path}")

def download_final_excel(request):
    request_id = request.GET.get('request_id', '')
    logging.info(f"Download final, Session ID: {request.session.session_key}, Session contents: {request.session.items()}")
    filename = request.session.get(f'final_excel_{request_id}')
    print("Final session data:", filename)
    if not filename:
        return HttpResponseNotFound("No final file found in session.")

    file_path = os.path.join(settings.MEDIA_ROOT, 'excel_files', 'questionnaires', filename)
    if os.path.exists(file_path):
        return FileResponse(open(file_path, "rb"), as_attachment=True, filename=filename)  # No session clearing
    return HttpResponseNotFound(f"Final file not found at: {file_path}")


def download_files(request):
    current_year = datetime.now().year
    next_year = current_year + 1
    request_id = request.GET.get('request_id', '')
    # Retrieve session data
    transcribed_excel = request.session.get(f'transcribed_excel_{request_id}', '')
    final_excel = request.session.get(f'final_excel_{request_id}', '')

    print(f"Rendering download_files with transcribed_excel={transcribed_excel}, final_excel={final_excel}")

    return render(request, 'profile/download_files.html', {
        'current_year': current_year,
        'next_year': next_year,
        'transcribed_excel': transcribed_excel,
        'final_excel': final_excel,
        'request_id': request_id
    })


def download_file(request, file_name):
    media_root = settings.MEDIA_ROOT

    if file_name.startswith('EV_vehicles_'):
        file_path = os.path.join(media_root, 'excel_files', 'transcribed', file_name)
    else:
        file_path = os.path.join(media_root, 'excel_files', 'questionnaires', file_name)

    if os.path.exists(file_path):
        return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=file_name)
    return JsonResponse({"error": "File not found."}, status=404)