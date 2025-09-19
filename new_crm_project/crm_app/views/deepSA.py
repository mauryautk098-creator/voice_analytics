import os
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt
from django.core.cache import cache
from datetime import datetime
from deepgram import Deepgram
from wordcloud import WordCloud
from collections import defaultdict
from ..models import AudioAnalysis, InsightCompliance, InsightSentiment
from ..utils import save_to_excel
from langdetect import detect
from asgiref.sync import sync_to_async
from io import BytesIO
from typing import List
import httpx, asyncio, base64, requests, logging, re, json, hashlib, shutil, time, ast


# Create logs directory if it doesn't exist
logs_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'logs')
os.makedirs(logs_dir, exist_ok=True)

# Create a log filename with timestamp
log_filename = os.path.join(logs_dir, f'deepSA_{datetime.now().strftime("%Y%m%d")}.log')
excel_results = []

# Configure logging to write to both console and file
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(log_filename, encoding='utf-8'),
        logging.StreamHandler()  # This keeps console output
    ]
)

DEEPGRAM_API_KEY = os.getenv('DEEPGRAM_API_KEY', '32c3c19c7f8f693d668f20c154e2afd9505e7ca2')
if not DEEPGRAM_API_KEY:
    raise ValueError("Deepgram API Key is missing. Set the 'DEEPGRAM_API_KEY' environment variable.")
deepgram = Deepgram(DEEPGRAM_API_KEY)

# Quality parameter weights
QUALITY_PARAMETERS = {
    "Call Opening": 20,
    "Issue Identification": 25,
    "Resolution Quality": 35,
    "Call Closure": 20
}

async def make_request(url, headers, payload, prediction_type, timeout=30):
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            response_json = response.json()
            return response_json.get("message", {}).get("content", f"No {prediction_type.lower()} received").strip()
        except httpx.TimeoutException:
            logging.error(f"Timeout during {prediction_type} prediction after {timeout} seconds")
            return f"{prediction_type} timeout", f"Request timed out after {timeout} seconds"
        except httpx.HTTPStatusError as e:
            logging.error(f"{prediction_type} service error: {e}. URL: {url}")
            raise
        except ValueError as e:
            logging.error(f"Error parsing JSON response for {prediction_type}: {str(e)}")
            raise
        except Exception as e:
            logging.error(f"Unexpected error during {prediction_type} prediction: {str(e)}")
            raise

def calculate_utterance_duration(start_time, end_time):
    return round(end_time - start_time, 2)

def get_translation_cache_key(diarized_transcripts):
    text = json.dumps(diarized_transcripts, sort_keys=True)
    hashed = hashlib.sha256(text.encode('utf-8')).hexdigest()
    print(f"translation key: {hashed}")

def generate_wordcloud(summary):
    wordcloud = WordCloud(width=800, height=400, background_color='white').generate(summary)
    buffered = BytesIO()
    wordcloud.to_image().save(buffered, format="PNG")
    base64_image = base64.b64encode(buffered.getvalue()).decode('utf-8')
    return base64_image

async def summarize_conversation(clean_transcript, chosen_llm_model_in_dg='LLAMA'):
    url = "http://192.168.255.172:11434/api/chat"
    headers = {"Content-Type": "application/json"}
    system_prompt ="""
        You are an expert at analyzing customer–agent conversations.

        Your job:
        - Write ONLY a **Conclusion (what happened overall)**.

        Important rules about call initiation:
        - If the transcript starts with "Customer: Hello" followed by the agent introducing themselves or their company, this means the **Agent initiated the call** (the Hello is just the customer answering).
        - If the agent speaks first, then clearly the **Agent initiated the call**.
        - Only if the transcript explicitly shows the customer dialing or initiating should you write "Customer initiated the call".
        - If unclear, write "Call initiator not clear".

        The Conclusion must include:
        - Who initiated the call (based strictly on the above rules).
        - The purpose of the conversation.
        - Key points from the customer.
        - Key points from the agent.
        - The final outcome.

        Rules:
        - Write the response in **English language ONLY**.
        - Never use Hindi or any other language.
        - Do not share the full transcript.

        """
    payload = {
        "model": "llama3.2" if chosen_llm_model_in_dg.upper() == "LLAMA" else "Qwen-7B",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Summarize the following conversation in ENGLISH language only.:\n\n{clean_transcript}"}
        ],
        "stream": False
    }
    return await make_request(url, headers, payload, "summary")

async def predict_sentiment(clean_transcript, chosen_llm_model_in_dg='LLAMA'):
    url = "http://192.168.255.172:11434/api/chat"
    headers = {"Content-Type": "application/json"}
    model = "llama3.2" if chosen_llm_model_in_dg.upper() == "LLAMA" else "Qwen-7B"
    logging.info(f"predict_sentiment is using {model}")
    system_prompt = """
        You are a sentiment analyzer for telephonic conversations.

        TASK:
        - Input is a conversation transcript with "Agent:" and "Customer:" lines.
        - Output the overall sentiment per speaker AND overall call sentiment.

        RESPONSE FORMAT:
        Return **only valid JSON** in the following structure:

        {
        "per_speaker": [
            {"speaker": "Agent", "sentiment": "POSITIVE|NEGATIVE|NEUTRAL", "explanation": "short reason"},
            {"speaker": "Customer", "sentiment": "POSITIVE|NEGATIVE|NEUTRAL", "explanation": "short reason"}
        ],
        "overall_sentiment": {
            "sentiment": "POSITIVE|NEGATIVE|NEUTRAL",
            "explanation": "short reason"
        }
        }

        RULES:
        - Use only one of POSITIVE, NEGATIVE, NEUTRAL for sentiment.
        - Do NOT include anything outside the JSON (no text, no markdown, no ```).
        - If unsure, choose NEUTRAL.
        """

   
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Conversation:\n{clean_transcript}\n\nReturn ONLY JSON in the specified format."}
        ],
        "stream": False
    }
    result = await make_request(url, headers, payload, "sentiment")
    try:
        response_json = json.loads(result)
        # logging.info(f"Sentiment raw response: {response_json}")
        file_path = os.path.join(settings.BASE_DIR, "clean_text.txt")
        logging.info(f"Saving transcript to: {file_path}")        
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(clean_transcript)
        if not clean_transcript:
            logging.warning("No transcript text to save")
        # Extract one-word sentiment from overall
        overall_one_word_sentiment = response_json.get("overall_sentiment", {}).get("sentiment", "NEUTRAL").upper()
        overall_sentiment_explanation = response_json.get("overall_sentiment", {}).get("explanation", "No explanation")
        valid_sentiments = {"POSITIVE", "NEGATIVE", "NEUTRAL"}
        if overall_one_word_sentiment not in valid_sentiments:
            overall_one_word_sentiment = "NEUTRAL"

        # Sentiment details = per speaker explanations
        sentiment_details = response_json.get("per_speaker", [])
        logging.info(f"one_word: {overall_one_word_sentiment} \n sentiment_details: {sentiment_details}")
        return {
            "overall_one_word_sentiment": overall_one_word_sentiment,
            "overall_sentiment_explanation": overall_sentiment_explanation,
            "sentiment_details": sentiment_details
        }

    except Exception:
        logging.error(f"Invalid LLM response for sentiment: {result}")
        return {
            "overall_one_word_sentiment": "NEUTRAL",
            "overall_sentiment_explanation": "No explanation",
            "sentiment_details": [{"speaker": "System", "sentiment": "NEUTRAL", "explanation": "Fallback"}]
        }

async def predict_call_intent(summary, chosen_llm_model_in_dg='LLAMA'):
    url = "http://192.168.255.172:11434/api/chat"
    headers = {"Content-Type": "application/json"}
    payload = {
        "model": "llama3.2" if chosen_llm_model_in_dg.upper() == "LLAMA" else "Qwen-7B",
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are an expert conversation analyst.\n"
                    "Identify the **primary intent (purpose) of the conversation** based on the summary.\n\n"
                    "Allowed one-word intents are ONLY from this controlled list:\n"
                    "Feedback, Complaint, Inquiry, Support, Purchase, Cancellation, Information, Followup\n\n"
                    "Return output strictly in this format:\n"
                    "Intent: <one word from the list>\n"
                    "Intent Details: <Explain why you chose that intent>\n\n"
                    "Rules:\n"
                    "- Use only one of these intents: Feedback, Complaint, Inquiry, Support, Purchase, Cancellation, Information, Followup.\n"
                    "- Do not wrap in < > or quotes.\n"
                    "- English only.\n"
                )
            },
            {
                "role": "user",
                "content": f"Analyze the following conversation for primary intent:\n\n{summary}"
            }
        ],

        "stream": False
    }
    result = await make_request(url, headers, payload, "intent")
    one_word_intent, intent_details = parse_response(result, "intent")
    return {"one_word_intent": one_word_intent, "intent_details": intent_details}

async def predict_emotions_for_speakers(diarized_transcripts, chosen_llm_model_in_dg='LLAMA'):
    emotions = []
    speaker_utterances = defaultdict(str)

    # Collect full utterances per speaker
    for utterance in diarized_transcripts:
        speaker = f"{utterance['speaker']}"
        speaker_utterances[speaker] += utterance['transcript'] + ' '

    if not speaker_utterances:
        return [{"speaker": "unknown", "emotions": "unknown", "emotion_details": "No emotions detected"}]
    
    prompt = (
        "You are an expert in emotion detection for customer service call analysis.\n"
        "Your task is to analyze the listed speakers and their utterances and output a STRICTLY VALID JSON object.\n\n"
        "For each speaker, follow EXACTLY this format:\n"
        "  \"Speaker N\": {\"emotion\": \"<one-word emotion in English>\", \"details\": \"<detailed justification in English>\"}\n\n"
        "Your response must:\n"
        "- Contain a top-level JSON object with all speakers.\n"
        "- Include an 'emotion' (one-word only) and a 'details' (complete sentence) for EACH speaker listed.\n"
        "- START with '{' and END with '}', with no extra text before or after.\n"
        "- Use only double quotes (\"), never single quotes (') in the JSON.\n"
        "- NOTE TO NOT use titles, labels, or explanation outside, before or after the JSON.\n"
        "- NOT skip any speaker. If a speaker has no clear emotion, return 'neutral' with a suitable explanation.\n"
        "- NOT use markdown, backticks, bullet points, or headings.\n\n"
        "Output strictly like this example (with real content):\n"
        "{\n"
        "  \"Agent\": {\"emotion\": \"relief\", \"details\": \"The speaker shows relief as the issue was resolved quickly.\"},\n"
        "  \"Customer\": {\"emotion\": \"anger\", \"details\": \"The speaker sounds angry due to repeated service failures.\"}\n"
        "}\n\n"
        "⚠️ If you skip any speaker or give invalid JSON, the system will raise an error.\n\n"
        "Now analyze the following:\n"
        "Speakers and their utterances:\n"
    )

    for speaker, utterance in speaker_utterances.items():
        prompt += f"{speaker}: {utterance.strip()}\n"

    url = "http://192.168.255.172:11434/api/chat"
    headers = {"Content-Type": "application/json"}
    model = "llama3.2" if chosen_llm_model_in_dg.upper() == "LLAMA" else "Qwen-7B"
    logging.info(f"[Emotion] Model: {model}, Speaker: {speaker}")

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": "Return the JSON now"}
        ],
        "stream": False
    }

    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            content = response.json().get("message", {}).get("content", "").strip()
            logging.info(f"[Emotion] Content: {content}")
            parsed = json.loads(content)

            logging.info(f"[Emotion] Parsed response: {parsed}")
            for speaker, details in parsed.items():
                emotion = details.get('emotion', 'Unknown')
                explanation  = details.get('details', 'No explanation provided!')
                emotions.append({
                    "speaker": speaker,
                    "emotions": emotion,
                    "emotion_details": explanation
                })
            logging.info(f"[Emotion] Batched response: {emotions}")

    except Exception as e:
        logging.error(f"[Emotion] Batched emotion prediction failed: {e}")
        
        for speaker in speaker_utterances:
            emotions.append({
                "speaker": speaker,
                "emotions": "unknown",
                "emotion_details": f"Batched emotion prediction failed: {str(e)}"
            })

    return emotions if emotions else [{"speaker": "Speaker 0", "emotions": "unknown", "emotion_details": "No emotions detected"}]

async def transcribe_audio_with_diarization(audio_data, language="en-IN", model_name="nova-3-general"):
    source = {'buffer': audio_data, 'mimetype': 'audio/wav'}
    response = await deepgram.transcription.prerecorded(
        source=source,
        options={
            'punctuate': True,
            'diarize': True,
            'utterances': True,
            'smart_format': True,
            'language': language,
            'model': model_name,
            "multi_channel": True
        }
    )

    diarized_transcripts = []
    speaker_durations = {}
    total_time = 0.0

    res_utt = response['results']['utterances']
    content =json.dumps(res_utt, indent=4, ensure_ascii=False)
    utt_path = os.path.join(settings.BASE_DIR, 'diarized.txt')
    with open(utt_path, 'w', encoding='utf-8') as f:
        f.write(content)

    # 🔹 Go through each utterance
    for utt in response['results']['utterances']:
        current_speaker = None
        current_words = []
        start_time = None
        end_time = None

        for w in utt.get("words", []):
            spk = w.get("speaker")

            if current_speaker is None:
                # first word of this segment
                current_speaker = spk
                start_time = w["start"]

            # If speaker changes mid-utterance → flush previous chunk
            if spk != current_speaker:
                transcript = " ".join([cw.get("punctuated_word", cw["word"]) for cw in current_words])
                duration = round(end_time - start_time, 2)

                diarized_transcripts.append({
                    "speaker": current_speaker,
                    "transcript": transcript.strip(),
                    "start_time": round(start_time, 2),
                    "end_time": round(end_time, 2),
                    "duration": duration,
                    "words": current_words
                })

                # accumulate speaker duration
                speaker_durations[current_speaker] = speaker_durations.get(current_speaker, 0) + duration

                # reset for new speaker
                current_speaker = spk
                current_words = []
                start_time = w["start"]

            current_words.append(w)
            end_time = w["end"]

        # 🔹 flush the last chunk
        if current_words:
            transcript = " ".join([cw.get("punctuated_word", cw["word"]) for cw in current_words])
            duration = round(end_time - start_time, 2)

            diarized_transcripts.append({
                "speaker": current_speaker,
                "transcript": transcript.strip(),
                "start_time": round(start_time, 2),
                "end_time": round(end_time, 2),
                "duration": duration,
                "words": current_words
            })

            speaker_durations[current_speaker] = speaker_durations.get(current_speaker, 0) + duration
            total_time = max(total_time, end_time)

    # 🔹 Map speakers → Agent / Customer
    if len(speaker_durations) == 2:
        sorted_speakers = sorted(speaker_durations.items(), key=lambda x: x[1], reverse=True)
        agent_speaker = sorted_speakers[0][0]      # longest speaking = Agent
        customer_speaker = sorted_speakers[1][0]   # second longest = Customer
        speaker_map = {
            agent_speaker: "Agent",
            customer_speaker: "Customer"
        }
    else:
        # fallback (rare case with >2 speakers)
        speaker_map = {spk: str(spk) for spk in speaker_durations.keys()}

    # 🔹 Apply mapping to diarized_transcripts
    for utt in diarized_transcripts:
        utt["speaker"] = speaker_map.get(utt["speaker"], str(utt['speaker']))

    # 🔹 Map speaker_durations too
    mapped_speaker_durations = {
        speaker_map.get(k,  str(k)): round(v, 2)
        for k, v in speaker_durations.items()
    }
    print("mapped_speaker_durations", mapped_speaker_durations)

    total_speaking_time = round(sum(speaker_durations.values()), 2)
    total_silent_time = round(total_time - total_speaking_time, 2)
    

    return {
        "total_time": round(total_time, 2),
        "total_speaking_time": total_speaking_time,
        "total_silent_time": total_silent_time,
        "speaker_durations": mapped_speaker_durations,
        "diarized_transcription": diarized_transcripts
    }

def parse_response(result, prediction_type):
    if not result:
        return "unknown", "No data received"
    if isinstance(result, tuple):
        return result[0], result[1]
    lines = result.split("\n", 1)
    one_word = lines[0].strip() if lines else "unknown"
    details = lines[1].strip() if len(lines) > 1 else "No detailed explanation provided"
    return one_word, details

async def translate_conversation(diarized_transcripts, chosen_llm_model_in_dg='LLAMA'):
    cache_key = get_translation_cache_key(diarized_transcripts)
    cached_translation = cache.get(cache_key)
    if cached_translation:
        logging.info(f"[Translation] Cache HIT for {cache_key}")
        return cached_translation
    
    prompt = (
    "You are an expert hindi to english language translator. Translate the following conversation in ENGLISH."
    )
    model = "llama3.2" if chosen_llm_model_in_dg == "LLAMA" else "Qwen-7B"
    logging.info(f"translate_conversation is using {model}")

    diarization_text = "\n".join([f"{utt['speaker']}: {utt['transcript']}" for utt in diarized_transcripts])
    url = "http://192.168.255.172:11434/api/chat"
    headers = {"Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": diarization_text}
        ],
        "stream": False
    }

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(url, headers=headers, json=payload)
            logging.info(f"API response status: {response.status_code}")
            response.raise_for_status()
            translation = response.json().get("message", {}).get("content", "").strip()
            with open('translation.txt', 'w') as f:
                print("saving the translation")
                f.write(translation)
                print("saved the translation")
            cache.set(cache_key, translation, timeout=3600)
            return translation
    except requests.exceptions.HTTPError as e:
        logging.error(f"HTTPError in translate_conversation: {str(e)}")
        logging.error(f"Response content: {e.response.text}")
        raise
    except requests.exceptions.RequestException as e:
        logging.error(f"Request error in translate_conversation: {str(e)}")
        raise

@csrf_exempt
async def upload_audio(audio_files_data: List[bytes], request, language="en", file_names: List[str] = None, model_name="nova-3-general", selected_fields=None):
    start_time = time.time()
    folder_name = f"audio_uploads_{datetime.now().strftime('%Y%m%d%H%M%S')}"
    os.makedirs(folder_name, exist_ok=True)
    file_name_list = []
    chosen_llm_model_in_dg = request.POST.get('LLMEngine', 'LLAMA')

    if file_names is None:
        file_names = [f"audio_{i}.wav" for i in range(len(audio_files_data))]

    if len(file_names) != len(audio_files_data):
        raise ValueError("Number of file names must match the number of audio files")

    async def process_file(audio_data: bytes, file_name: str, model_name, selected_fields):
       
        logging.info(f"Chosen model {chosen_llm_model_in_dg}")
        logging.info(f"Chosen language {language}")

        file_path = os.path.join(folder_name, file_name)
        with open(file_path, "wb") as f:
            f.write(audio_data)
        file_name_list.append(file_name)

        @sync_to_async
        def get_or_create_audio_analysis():
            audio_obj, created = AudioAnalysis.objects.get_or_create(
                audio_name=file_name,
                defaults={
                    'json_data': '{}',
                    'user': request.user,
                    'company': getattr(getattr(request, "profile", None), "company", None)
                }
            )
            return audio_obj, created

        audio_obj, created = await get_or_create_audio_analysis()

        diarization_result = await transcribe_audio_with_diarization(audio_data, language, model_name)
        diarized_transcripts = diarization_result['diarized_transcription']
        total_time = diarization_result['total_time']
        total_speaking_time = diarization_result['total_speaking_time']
        total_silent_time = diarization_result['total_silent_time']
        speaker_durations = diarization_result['speaker_durations']
        clean_transcript = "\n".join(f"{utt['speaker']}: {utt['transcript']}" for utt in diarized_transcripts)
        

        translation = await translate_conversation(diarized_transcripts, chosen_llm_model_in_dg)
        
        # Run LLM insight tasks in parallel
        summary, sentiment_result, intent_result, emotions, quality_score, compliance_data, longest_silence, overtalk = await asyncio.gather(
            summarize_conversation(clean_transcript, chosen_llm_model_in_dg),
            predict_sentiment(clean_transcript, chosen_llm_model_in_dg),
            predict_call_intent(translation, chosen_llm_model_in_dg),
            predict_emotions_for_speakers(diarized_transcripts, chosen_llm_model_in_dg),
            calculate_quality_score(clean_transcript, chosen_llm_model_in_dg),
            analyze_call_compliance(clean_transcript, translation, chosen_llm_model_in_dg),
            detect_longest_silence(diarized_transcripts),
            analyze_overtalk(diarized_transcripts),
        )

        call_flow = await analyze_call_flow(diarized_transcripts, summary, chosen_llm_model_in_dg="LLAMA")

        
        wordcloud_image = generate_wordcloud(summary)
     

        analysis_results = {
            'total_call_time': round(total_time, 2),
            'total_speaking_time': total_speaking_time,
            'total_silent_time': total_silent_time,
            'speaker_durations': {f"{key}": round(value, 2) for key, value in speaker_durations.items()},
            'conversational_dynamics': {
                'longest_silence': longest_silence
            },
            'overtalk_analysis': overtalk,
            'call_flow_analysis': call_flow,
            'diarized_transcription': diarized_transcripts,
            'summary': summary,
            'overall_one_word_sentiment': sentiment_result['overall_one_word_sentiment'],
            'overall_sentiment_explanation': sentiment_result['overall_sentiment_explanation'],
            'sentiment_details': sentiment_result['sentiment_details'],
            'one_word_intent': intent_result['one_word_intent'],
            'intent_details': intent_result['intent_details'],
            'emotions': emotions,
            'quality_score': quality_score,
            'call_compliance': compliance_data,
            'wordcloud_image': wordcloud_image
        }
        logging.info(f"analysis_results before saving: {analysis_results['emotions']}")
        
        @sync_to_async
        def update_audio_analysis():
            audio_obj.json_data = json.dumps(analysis_results)
            audio_obj.save()
            return audio_obj

        await update_audio_analysis()

        @sync_to_async
        def create_insight_compliance():
            InsightCompliance.objects.create(
                audio_analysis=audio_obj,
                compliance_json=json.dumps(analysis_results['call_compliance']),
                company=audio_obj.company
            )

        await create_insight_compliance()

        @sync_to_async
        def create_insight_sentiment():
            InsightSentiment.objects.create(
                audio_analysis=audio_obj,
                sentiment=sentiment_result['overall_one_word_sentiment'],
                company=audio_obj.company
            )

        await create_insight_sentiment()

        # Excel result row
        excel_results.append({
            'File Name': file_name,
            'Diarization Result': " ".join(f"{utt['speaker']}: {utt['transcript']}" for utt in diarized_transcripts),
            'Transcription': translation,
            'Processing Time (seconds)': time.time() - start_time
        })

        # Save to Excel once all files processed
        if excel_results:
            logging.info("[DeepSA] Saving Excel from background")
            # selected_fields = request.POST.get('selectedFields', '').split(',') if request else []
            await sync_to_async(save_to_excel)(excel_results, request, selected_fields)

        # After Excel saved, read session AQM data
        if hasattr(request, 'session'):
            aqm_data_dict = request.session.get('aqm_data', {})
        else:
            aqm_data_dict = getattr(request, 'aqm_data_dict', {})

        @sync_to_async
        def save_aqm_data():
            if file_name in aqm_data_dict:
                audio_obj.aqm_data = json.dumps(aqm_data_dict[file_name])
                audio_obj.save()
                logging.info(f"[DeepSA] AQM saved to audio_obj for {file_name}")
            else:
                logging.warning(f"[DeepSA] No AQM data found in session for {file_name}")

        await save_aqm_data()

        return analysis_results

    try:
        tasks = [process_file(audio_data, file_name, model_name, selected_fields) for audio_data, file_name in zip(audio_files_data, file_names)]
        results = await asyncio.gather(*tasks)
        print("i'm here")

        # If only one file, return the single result for backward compatibility
        if len(results) == 1:
            return {
                "analysis_results": results[0],
                "file_name_list": file_name_list,
                "date_of_upload": datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            }
        else:
            return {
                "analysis_results": results,  # list of dicts, one per file
                "file_name_list": file_name_list,
                "date_of_upload": datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            }

    except Exception as e:
        logging.error(f"Upload audio failed: {str(e)}")
        raise

    finally:
        shutil.rmtree(folder_name, ignore_errors=True)

async def calculate_quality_score(clean_transcript, chosen_llm_model_in_dg='LLAMA'):
    parameter_prompts = {
        "Call Opening": "Evaluate how well the agent greeted and introduced themselves. Consider tone, professionalism, and rapport building.",
        "Issue Identification": "Evaluate how effectively the agent identified the customer's issue. Consider listening, empathy, and clarity.",
        "Resolution Quality": "Evaluate how well the agent resolved the issue. Consider problem-solving, clarity, and helpfulness.",
        "Call Closure": "Evaluate how well the agent closed the call. Consider confirmation, politeness, and ensuring satisfaction."
    }

    # Build a batched prompt
    system_prompt = (
        "You are a BPO call quality analyst. Based on the following transcript and criteria, evaluate the agent's performance.\n"
        "For each category, give:\n"
        "- A numeric score between 0 and 100\n"
        "- A short explanation\n\n"
        "Return only a JSON object with this format:\n"
        "{\n"
        "  \"Call Opening\": {\"score\": 80, \"explanation\": \"...\"},\n"
        "  \"Issue Identification\": {\"score\": 65, \"explanation\": \"...\"},\n"
        "  ...\n"
        "}\n"
        "NOTE THAT Do not add any extra data or extra line before and after the JSON object. Do not write anything like Note, Disclaimer, To be noted, Batched LLM response:.\n"
        "Keep the brackets in order. DO not miss any syntax. You are returning a valid JSON object."
        "Only return the JSON object. Do not wrap the JSON object inside triple backtick"
    )

    eval_criteria = "\n".join([f"{param}: {desc}" for param, desc in parameter_prompts.items()])

    full_prompt = (
        f"Transcript:\n{clean_transcript}\n\n"
        f"Evaluation Criteria:\n{eval_criteria}\n\n"
        f"Now return the JSON result."
    )

    model = "llama3.2" if chosen_llm_model_in_dg == "LLAMA" else "Qwen-7B"
    url = "http://192.168.255.172:11434/api/chat"
    headers = {"Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": full_prompt}
        ],
        "stream": False
    }

    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            content = response.json().get("message", {}).get("content", "").strip()
            logging.info(f"[Quality Score] Batched LLM response: {content}")

            # Remove triple backticks and any leading/trailing whitespace in the response
            content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)

            parsed = json.loads(content)

            # Normalize and validate results
            final_scores = {}
            for param, data in parsed.items():
                score = int(data.get("score", 0))
                explanation = data.get("explanation", "").strip()
                score = max(0, min(score, 100))  # Clamp between 0–100

                final_scores[param] = {
                    "score": score,
                    "weight": QUALITY_PARAMETERS.get(param, 25),  
                    "explanation": explanation
                }

            total_score = sum(
                item["score"] * (item["weight"] / 100.0) for item in final_scores.values()
            )

            return {"scores": final_scores, "total_score": round(total_score, 2)}

    except Exception as e:
        logging.error(f"[Quality Score] Batched LLM call failed: {str(e)}")
        return {
            "scores": {
                param: {"score": 0, "weight": QUALITY_PARAMETERS[param], "explanation": "Error"}
                for param in QUALITY_PARAMETERS
            },
            "total_score": 0.0
        }

async def analyze_call_compliance(document_text, translation, chosen_llm_model_in_dg='LLAMA'):
    prompt = (
    "You are an AI Call Compliance Evaluator. The following conversation may be in Hindi, English, or Hinglish (a mix of both).\n\n"
    "Evaluate the agent's performance based on these 15 compliance questions:\n"
    "1. Did the agent greet the customer properly in the beginning of the call?\n"
    "2. Did the agent actively listen to the customer without interrupting?\n"
    "3. Did the agent successfully convey the purpose of the call?\n"
    "4. Did the customer feel satisfied with the call at the end?\n"
    "5. Did the agent pitch about the product correctly?\n"
    "6. Was the opening loud and clear?\n"
    "7. Was the opening done within 5 seconds of call start?\n"
    "8. Was the agent name clearly audible?\n"
    "9. Was opening missed by the agent?\n"
    "10. Did the advisor ask for hold permission before placing the call on hold?\n"
    "11. Was hold unnecessarily used?\n"
    "12. Was hold required but not used when needed?\n"
    "13. Was the summarization done correctly and completely?\n"
    "14. Did the agent ask the customer for further assistance before ending the call?\n"
    "15. Was the closing done post-resolution and loud and clear?\n\n"
    "For each question, respond with only 'Complied' or 'Violated'.\n"
    "Format your answer as:\n"
    "1. Complied\n"
    "2. Violated\n"
    "... and so on."
)

    try:
        detected_lang = detect(document_text)
        logging.info(f"[Compliance] Detected language: {detected_lang}")

        if detected_lang not in ['en', 'en-IN']:
            logging.info("[Compliance] Detected non-English language. using existing translation")
            document_text = translation

        else:
            logging.info("[Compliance] English detected. Proceeding without translation.")
    except Exception as e:
        logging.warning(f"[Compliance] Language detection failed: {e}. Proceeding without translation.")

    model = "llama3.2" if chosen_llm_model_in_dg == "LLAMA" else "Qwen-7B"
    url = "http://192.168.255.172:11434/api/chat"
    headers = {"Content-Type": "application/json"}
    logging.info(f"[Compliance] Model: {model}")

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": document_text}
        ],
        "stream": False
    }

    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        output = response.json().get("message", {}).get("content", "").strip()

    # === Extract compliance percentage ===
    complied_answers = len(re.findall(r'\bComplied\b', output))
    total_questions = 15
    compliance_percentage = (complied_answers / total_questions) * 100
    logging.info(f"[Compliance] response: {complied_answers}\n {compliance_percentage}")
    # === Extract violation breakdown ===
    violation_map = {
        1: "Greeting and Introduction",
        2: "Greeting and Introduction",
        3: "Greeting and Introduction",
        4: "Other",
        5: "Other",
        6: "Other",
        7: "Other",
        8: "Other",
        9: "Improper Language",
        10: "Other",
        11: "Lack of Politeness",
        12: "Lack of Politeness",
        13: "Other",
        14: "Other",
        15: "Lack of Politeness"
    }

    category_counts = defaultdict(int)
    total_violations = 0

    for match in re.finditer(r"(\d+)\.\s*(Violated)", output, re.IGNORECASE):
        q_num = int(match.group(1))
        category = violation_map.get(q_num, "Other")
        category_counts[category] += 1
        total_violations += 1

    breakdown = {}
    for category in ["Greeting and Introduction", "Lack of Politeness", "Improper Language"]:
        if category in category_counts:
            breakdown[category] = round((category_counts[category] / total_violations) * 100, 1)

    known_total = sum(category_counts[c] for c in breakdown)
    if total_violations > known_total:
        breakdown["Other"] = round(((total_violations - known_total) / total_violations) * 100, 1)

    return {
        "compliance_percentage": round(compliance_percentage, 1),
        "violation_breakdown": breakdown
    }

async def detect_longest_silence(diarized_transcripts, min_silence = 2.0):
    longest_silence = {'duration': 0, 'timestamp_start': None, 'timestamp_end': None}

    diarized_transcripts = sorted(diarized_transcripts, key=lambda x: x['start_time'])

    for i in range(len(diarized_transcripts) - 1):
        current_end = diarized_transcripts[i]['end_time']
        next_start = diarized_transcripts[i+1]['start_time']

        gap = next_start - current_end

        if gap >= min_silence and gap > longest_silence['duration']:
            longest_silence = {
                'duration': float(f"{gap:.2f}"),
                'timestamp_start': current_end,
                'timestamp_end': next_start
            }

    return longest_silence

def format_timestamp(seconds: float) -> str:
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    millis = int((seconds - int(seconds)) * 1000)
    return f"{minutes:02d}:{secs:02d}:{millis:02d}"


async def analyze_overtalk(diarized_transcripts_over, agent_label="agent", customer_label="customer"):
    # file_path_over = os.path.join(settings.BASE_DIR, "clean_transcripts.txt")
    # with open(file_path_over, "w", encoding="utf-8") as f:
    #     json.dump(diarized_transcripts_over, f, indent=4, ensure_ascii=False)



    # with open(file_path_over, "r", encoding="utf-8") as f:
    #     print("opening diarized_transcripts")
    #     diarized_transcripts_over = ast.literal_eval(f.read())
 
    if not diarized_transcripts_over:
            return {
            "total_interruptions": 0,
            "agent_interruptions": 0,
            "customer_interruptions": 0,
            "segments": [],
            "overtalk_ratio": 0.0,
            "flag": "None"
        }

    speaking_time = sum(seg["end_time"] - seg["start_time"] for seg in diarized_transcripts_over)
    print("total_dur:", speaking_time)

    interruptions = []
    agent_interruptions = 0
    customer_interruptions = 0
    overlap_duration = 0.0

    for i in range(len(diarized_transcripts_over) - 1):
        seg1 = diarized_transcripts_over[i]
        seg2 = diarized_transcripts_over[i + 1]

        spk1 = seg1['speaker'].lower()
        spk2 = seg2['speaker'].lower()

        # Check overlap
        if seg2["start_time"] <= seg1["end_time"] :
            overlap_start = seg2["start_time"]
            overlap_end = min(seg1["end_time"], seg2["end_time"])
            overlap_time = overlap_end - overlap_start

            if overlap_time >= 0:  # small threshold to avoid micro overlaps
                overlap_duration += overlap_time
                timestamp = format_timestamp(overlap_start)

                interrupter = spk2.lower()
                interruptions.append({"timestamp": timestamp, "speakers": interrupter})

                if interrupter == agent_label:
                    agent_interruptions += 1
                elif interrupter == customer_label:
                    customer_interruptions += 1
                    
    total_interruptions = len(interruptions)
    overtalk_percentage =  round((overlap_duration / speaking_time) * 100, 2) if speaking_time > 0 else 0.0

    # Set flag levels
    if total_interruptions == 0:
        flag = "None"
    elif overtalk_percentage < 5:
        flag = "Low"
    elif overtalk_percentage < 15:
        flag = "Moderate"
    else:
        flag = "High"

    return {
       
            "total_interruptions": total_interruptions,
            "agent_interruptions": agent_interruptions,
            "customer_interruptions": customer_interruptions,
            "segments": interruptions,
            "overtalk_percentage": overtalk_percentage,
            "flag": flag
        
    }
     

CALL_TYPE_TO_STAGES = {
    "inquiry": ["greeting", "inquiry", "resolution", "closing"],
    "complaint": ["greeting", "complaint", "resolution", "closing"],
    "support": ["greeting", "problem_statement", "troubleshooting", "resolution", "closing"],
    "purchase": ["greeting", "product_discussion", "confirmation", "payment", "closing"],
    "feedback": ["greeting", "feedback", "closing"],
    "general": ["greeting", "query", "resolution", "closing"],  # fallback
}

async def analyze_call_flow(diarized_transcripts, summary, expected_stages=None, chosen_llm_model_in_dg="LLAMA"):
    intent_result  = await predict_call_intent(summary, chosen_llm_model_in_dg)
    call_type = intent_result.get('one_word_intent', 'general').lower()

    if expected_stages is None:
        expected_stages = CALL_TYPE_TO_STAGES.get(call_type, CALL_TYPE_TO_STAGES["general"])

    url = "http://192.168.255.172:11434/api/chat"
    headers = {"Content-Type": "application/json"}

    call_type_payload = {
        "model": "llama3.2" if chosen_llm_model_in_dg.upper() == "LLAMA" else "Qwen-7B",
        "messages": [
            {
                "role": "system",
                "content": f"""
                        TASK:
                        - Analyze the following call transcript (with speaker labels).
                        - Identify which of these stages occurred: {expected_stages}.
                        - Return ONLY a JSON list of detected stages in chronological order.

                        Transcript:
                        {diarized_transcripts}

                        Rules:
                        - Output ONLY a valid JSON list, e.g. ["greeting","complaint","resolution","closing"].
                        - No extra text or formatting.
                """
            }
        ],
        "stream": False,
    }

    result_flow = await make_request(url, headers, call_type_payload, prediction_type="call_flow")

    try:
        response_json = json.loads(result_flow)
    except json.JSONDecodeError:
        logging.error("Json decode error in call flow response")
        try:
            response_json = json.loads(result_flow[result_flow.find("["):result_flow.rfind("]")+1])
        except Exception:
            response_json = []

    detected_stages = response_json if isinstance(response_json, list) else []
    missing_stages = [stage for stage in expected_stages if stage not in detected_stages]
    adherence_score = len(detected_stages) / len(expected_stages) if expected_stages else 0.0

    # ✅ Sequence correctness check
    flow_sequence_correct = True
    expected_index = 0
    for stage in detected_stages:
        while expected_index < len(expected_stages) and expected_stages[expected_index] != stage:
            expected_index += 1
        if expected_index == len(expected_stages):
            flow_sequence_correct = False
            break
        expected_index += 1

    return {
        "call_type": call_type,
        "intent_details": intent_result.get("intent_details"),
        "expected_stages": expected_stages,
        "detected_stages": detected_stages,
        "missing_stages": missing_stages,
        "adherence_score": round(adherence_score, 2),
        "flow_sequence_correct": flow_sequence_correct,
    }






    




# is vs =