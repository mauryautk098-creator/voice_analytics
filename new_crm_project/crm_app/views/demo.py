@csrf_exempt
def storeUploadFile(request):
    if request.method == 'POST':
        try:
            from langdetect import detect
            request_id = request.POST.get('requestId')
            files = request.FILES.getlist('excelFile[]')
            chosen_llm_model = request.POST.get('LLMEngine', 'LLAMA')
            voice_to_text_engine = request.POST.get('voiceToTextEngine', 'Deepgram')
            selected_language = request.POST.get('selectedLanguage', 'English')

            selected_fields = request.POST.get('selectedFields', '')
            if selected_fields:
                selected_fields = selected_fields.split(',')
            else:
                selected_fields = []

            logging.info(f"Received selected_fields in storeUploadFile: {selected_fields}")
            logging.info(f"Voice to text engine: {voice_to_text_engine}")

            # Language Code Logic
            if selected_language == "Hindi":
                language_code = "hi"
            else:
                language_code = "en-IN"  # default
                try:
                    test_file = None
                    for f in files:
                        if f.name.endswith(('.wav', '.mp3', '.m4a')):
                            test_file = f
                            break

                    if test_file:
                        audio_sample_path = default_storage.save(f"temp_samples/{test_file.name}", test_file)
                        audio_sample_full_path = default_storage.path(audio_sample_path)

                        detected_text = ""
                        if voice_to_text_engine == "Deepgram":
                            from .deepSA import transcribe_audio_with_diarization
                            with open(audio_sample_full_path, 'rb') as audio_f:
                                audio_data = audio_f.read()
                            result = asyncio.run(transcribe_audio_with_diarization(audio_data, "en"))
                            sample_text = " ".join(utt['transcript'] for utt in result.get("diarized_transcription", [])[:3])
                            detected_text = sample_text

                        elif voice_to_text_engine == "Azure":
                            from .llama_call_score import transcribe_audio_file
                            result = transcribe_audio_file(audio_sample_full_path, request, "en-IN")
                            sample_text = " ".join(utt['transcript'] for utt in result.get("diarized_transcription", [])[:3])
                            detected_text = sample_text

                        if detected_text:
                            lang = detect(detected_text)
                            language_code = "hi-Latn" if lang == "hi" else "en-IN"

                        default_storage.delete(audio_sample_path)

                except Exception as e:
                    logging.warning(f"Language detection failed, using default en-IN. Error: {str(e)}")
                    language_code = "en-IN"

            audio_file_paths = []
            audio_objects = []
            results = []

            for file in files:
                if not file.name.endswith(('.wav', '.mp3', '.m4a')):
                    return HttpResponse("Invalid file format!", status=404)

                base_name, file_extension = file.name.rsplit('.', 1)
                current_time = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
                new_file_name = (
                    f"{base_name}_"
                    f"{voice_to_text_engine}_"
                    f"{selected_language}_"
                    f"{chosen_llm_model}_"
                    f"{current_time}.{file_extension}"
                )

                file_path = default_storage.save(f'audio_files/{new_file_name}', file)
                audio_file_path = default_storage.path(file_path)
                audio_file_paths.append(audio_file_path)

                data = {}
                if voice_to_text_engine == 'Deepgram':
                    logging.info(f"Processing {new_file_name} with Deepgram")
                    with open(audio_file_path, 'rb') as f:
                        audio_data = f.read()
                    result = asyncio.run(upload_audio([audio_data], request, language_code, [new_file_name]))
                    data = json.dumps(result)
                    audio_obj = AudioAnalysis.objects.get(audio_name=new_file_name, user=request.user, company=request.user.userprofile.company)
                    audio_objects.append((new_file_name, audio_obj))

                elif voice_to_text_engine == 'Azure':
                    logging.info(f"Processing {new_file_name} with Azure")
                    result = transcribe_audio_file(audio_file_path, request, language_code)
                    print("Azure Result Object:", json.dumps(result, indent=2))

                    audio_obj = AudioAnalysis.objects.get(audio_name=new_file_name)
                    audio_objects.append((new_file_name, audio_obj))

                    diarized_text = " ".join(
                        f"{utt['speaker']}: {utt['transcript']}"
                        for utt in result['diarized_transcription']
                    )
                    results.append({
                        'File Name': new_file_name,
                        'Diarization Result': diarized_text,
                        'Transcription': result.get('full_transcription', diarized_text),
                        'Processing Time (seconds)': 0
                    })

                else:
                    logging.error(f"Invalid voice_to_text_engine: {voice_to_text_engine}")
                    return JsonResponse({'error': 'Invalid voice_to_text_engine'}, status=400)

            if voice_to_text_engine == 'Deepgram':
                process_files_in_folder(audio_file_paths, request, voice_to_text_engine, language_code)
            elif voice_to_text_engine == 'Azure' and results:
                save_to_excel(results, request)

            aqm_data_dict = request.session.get('aqm_data', {})
            logging.info(f"AQM data retrieved: {aqm_data_dict}")

            for file_name, audio_obj in audio_objects:
                logging.info(f"Checking AQM data for {file_name}")
                if file_name in aqm_data_dict:
                    audio_obj.aqm_data = json.dumps(aqm_data_dict[file_name])
                    audio_obj.save()
                    logging.info(f"Stored aqm_data in AudioAnalysis for {file_name}")

            request.session.modified = True
            request.session[f'transcribed_excel_{request_id}'] = request.session.get('transcribed_excel')
            request.session[f'final_excel_{request_id}'] = request.session.get('final_excel')
            request.session[f'aqm_data_{request_id}'] = request.session.get('aqm_data', {})

            if audio_objects:
                last_file_name = audio_objects[-1][0]
                return JsonResponse({
                    "aud_name": last_file_name,
                    "final_excel": request.session.get('final_excel', ''),
                    "aqm_data": aqm_data_dict.get(last_file_name, {}),
                    "request_id": request_id
                }, status=200)
            else:
                return JsonResponse({
                    "error": "No audio objects were processed",
                    "request_id": request_id
                }, status=400)

        except Exception as e:
            logging.error(f"Error in storeUploadFile: {str(e)}", exc_info=True)
            return HttpResponse(f"Something went wrong: {e}", status=500)

    return HttpResponse("Method not allowed", status=405)
