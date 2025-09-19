import threading, requests, shutil, logging, base64, re, json, httpx, asyncio, os, time, hashlib
from fastapi import FastAPI, File, UploadFile, HTTPException
from fastapi.responses import JSONResponse
from django.http import JsonResponse
import azure.cognitiveservices.speech as speechsdk
from io import BytesIO
from django.core.cache import cache
from wordcloud import WordCloud
from collections import defaultdict
from asgiref.sync import sync_to_async
from langdetect import detect
from ..utils import save_to_excel
from ..models import AudioAnalysis, InsightCompliance, InsightSentiment
from asgiref.sync import sync_to_async

# Setup logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# FastAPI app instance
app = FastAPI()

# Azure Speech Services credentials
SPEECH_KEY = "a0471d8aca38459b8dbb0662e3827c8d"
SERVICE_REGION = "centralindia"

# LLaMA API details
LLAMA_API_URL = "http://192.168.255.172:11434/api/chat"
LLAMA_HEADERS = {"Content-Type": "application/json"}

# Global variables
original_diarization_results = []
normalized_diarization_results = []
transcription_complete = threading.Event()

# Quality parameter weights
QUALITY_PARAMETERS = {
    "Call Opening": 20,
    "Issue Identification": 25,
    "Resolution Quality": 35,
    "Call Closure": 20
}

excel_results = []

# Helper function to parse response
def parse_response(result, prediction_type):
    if not result:
        return "unknown", "No data received"
    lines = result.split("\n", 1)
    one_word = lines[0].strip() if lines else "unknown"
    details = lines[1].strip() if len(lines) > 1 else "No detailed explanation provided"
    return one_word, details

# Helper functions for transcription and processing
def conversation_transcriber_transcribed_cb(evt, utterances_text, transcription_text, total_speaking_time):
    detailed_json = json.loads(evt.result.json)
    words = []  # Initialize outside to avoid NameError
    if detailed_json.get("NBest"):
        words = detailed_json["NBest"][0].get("words", [])
    if evt.result.reason == speechsdk.ResultReason.RecognizedSpeech:
        start_time = evt.result.offset / 10_000_000  # Convert to seconds
        duration = evt.result.duration / 10_000_000  # Convert to seconds
        end_time = start_time + duration

        # Use consistent speaker labels
        speaker_id = evt.result.speaker_id
        speaker_label = f"Speaker {speaker_id}"

        utterances_text.append({
            "speaker": speaker_label,
            "transcript": evt.result.text,
            "start_time": round(start_time, 2),
            "end_time": round(end_time, 2),
            "duration": round(duration, 2),
            "words": words
        })
        transcription_text.append(evt.result.text)
        total_speaking_time["time"] += duration

def conversation_transcriber_session_stopped_cb(evt):
    transcription_complete.set()

def normalize_and_post_process(diarization_result, chosen_llm_model_in_azure):
    global normalized_diarization_results
    if not diarization_result:
        return []  # Always return a list

    # Programmatically map unique speakers to sequential integers (0, 1, etc.)
    unique_speakers = sorted(set(utt['speaker'] for utt in diarization_result))
    speaker_map = {unique_speakers[i]: f"Speaker {i}" for i in range(len(unique_speakers))}

    # Update labels verbatim (no LLM, preserves transcript)
    normalized_parts = []
    for utt in diarization_result:
        new_speaker = speaker_map.get(utt['speaker'], "Speaker 0")  # Default to 0 if unknown
        normalized_parts.append({
            "speaker": new_speaker,
            "transcript": utt['transcript'],
            "start_time": utt['start_time'],
            "end_time": utt['end_time'],
            "duration": utt['duration'],
            "words": utt.get("words", [])
        })

    return normalized_parts

async def translate_conversation(normalized_diarization_results, chosen_llm_model_in_azure):
    cache_key = get_translation_cache_key(normalized_diarization_results)
    cached_translation = cache.get(cache_key)
    if cached_translation:
        logging.info(f"[Translation] Cache HIT for {cache_key}")
        return cached_translation
    
    prompt = (
    "You are an expert hindi to english language translator. Translate the following conversation in ENGLISH."
    )
    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"
    logging.info(f"translate_conversation is using {model}")

    diarization_text = "\n".join([f"{utt['speaker']}: {utt['transcript']}" for utt in normalized_diarization_results])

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
            response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
            logging.info(f"API response status: {response.status_code}")
            response.raise_for_status()
            translation = response.json().get("message", {}).get("content", "").strip()
            cache.set(cache_key, translation, timeout=3600)
            return translation
    except requests.exceptions.HTTPError as e:
        logging.error(f"HTTPError in translate_conversation: {str(e)}")
        logging.error(f"Response content: {e.response.text}")
        raise
    except requests.exceptions.RequestException as e:
        logging.error(f"Request error in translate_conversation: {str(e)}")
        raise

def get_translation_cache_key(normalized_diarization_results):
    text = json.dumps(normalized_diarization_results, sort_keys=True)
    hashed = hashlib.sha256(text.encode('utf-8')).hexdigest()
    print(f"translation key: {hashed}")

async def generate_summary(translation, chosen_llm_model_in_azure):
    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"
    logging.info(f"generate_summary is using {model}")

    payload = { 
        "model": model,
        "messages": [
            {"role": "system", "content": "You are an expert summarizer specialized in telephonic conversations."},
            {"role": "user", "content": f"Summarize the following conversation in ENGLISH only.:\n\n{translation}"}
        ],
        "stream": False
    }
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
        response.raise_for_status()
        return response.json().get("message", {}).get("content", "").strip()

async def generate_sentiment(summary, chosen_llm_model_in_azure):
    prompt = (
        "Classify the sentiment as 'POSITIVE', 'NEGATIVE' or 'NEUTRAL' with a brief explanation. DO NOT return responses in bullet points, headings, or bold text. Return the overall sentiment of the call. Always return both the required data.\n"
        "You have to always provide the explanation."
    )
    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"
    logging.info(f"generate_sentiment is using {model}")

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"{summary}"}
        ],
        "stream": False
    }
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
        response.raise_for_status()
        result = response.json().get("message", {}).get("content", "").strip()
        one_word_sentiment, sentiment_details = parse_response(result, "sentiment")
        valid_sentiments = {"POSITIVE", "NEGATIVE", "NEUTRAL"}
        if one_word_sentiment.upper() not in valid_sentiments:
            one_word_sentiment = "NEUTRAL"
        return {"one_word_sentiment": one_word_sentiment.upper(), "sentiment_details": sentiment_details}

async def generate_intent(summary, chosen_llm_model_in_azure):
    prompt = (
        "Analyze the primary intent of the conversation between a BPO customer-agent conversation, focusing on the customer's concerns, the agent's responses "
        "Analyze the primary intent of the conversation in one word for one word intent without bold text. Respond with a short phrase and brief explanation for intent details."
    )
    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"
    logging.info(f"generate_intent is using {model}")

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": summary}
        ],
        "stream": False
    }
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
        response.raise_for_status()
        result = response.json().get("message", {}).get("content", "").strip()
        one_word_intent, intent_details = parse_response(result, "intent")
        return {"one_word_intent": one_word_intent, "intent_details": intent_details}
    
async def generate_emotions_for_speakers(normalized_diarization_results, chosen_llm_model_in_azure):
    emotions = []

    # Concatenate utterances for each speaker
    speaker_utterances = defaultdict(str)
    for utterance in normalized_diarization_results:
        speaker = utterance['speaker']
        speaker_utterances[speaker] += utterance['transcript'] + " "

    # Build one prompt with ALL speakers together
    speakers_text = ""
    for speaker, combined_utterance in speaker_utterances.items():
        if combined_utterance.strip():
            speakers_text += f"{speaker}: {combined_utterance.strip()}\n"

    if not speakers_text.strip():
        logging.warning("[Emotion] No utterances found for any speaker, skipping.")
        return emotions

    prompt = (
        "You are an expert in emotion detection for customer service calls.\n"
        "Your task is to analyze each speaker's overall emotional tone across all their utterances.\n\n"
        "Return STRICTLY a JSON object where each key is the speaker name (e.g., 'Speaker 0'), and each value is another object:\n"
        "{\n"
        "  \"Speaker 0\": {\"emotion\": \"relief\", \"details\": \"The speaker is relieved...\"},\n"
        "  \"Speaker 1\": {\"emotion\": \"anger\", \"details\": \"The speaker expresses frustration...\"}\n"
        "}\n\n"
        "Rules:\n"
        "- Emotion must be ONE WORD in English (e.g., relief, anger, gratitude).\n"
        "- Details must be a full English explanation.\n"
        "- Do NOT include extra text, backticks, markdown, or labels outside the JSON.\n\n"
        "Speakers and their utterances:\n"
        f"{speakers_text}\n"
    )

    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"
    logging.info(f"generate_emotions_for_speakers is using {model}")

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt}
        ],
        "stream": False
    }

    try:
        async with httpx.AsyncClient(timeout=120) as client:
            response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
            response.raise_for_status()
            content = response.json().get("message", {}).get("content", "").strip()
            logging.info(f"[Emotion] Raw content: {content}")

            parsed = json.loads(content)
            logging.info(f"[Emotion] Parsed response: {parsed}")

            for speaker, details in parsed.items():
                emotion = details.get("emotion", "unknown")
                explanation = details.get("details", "No explanation provided!")
                emotions.append({
                    "speaker": speaker,
                    "emotions": emotion,
                    "emotion_details": explanation
                })

    except Exception as e:
        logging.error(f"[Emotion] Emotion prediction failed: {e}")
        for speaker in speaker_utterances:
            emotions.append({
                "speaker": speaker,
                "emotions": "unknown",
                "emotion_details": f"Prediction failed: {str(e)}"
            })

    return emotions


async def calculate_quality_score(normalized_diarization_results, chosen_llm_model_in_azure='LLAMA'):
    parameter_prompts = {
        "Call Opening": "Evaluate how well the agent greeted and introduced themselves. Consider tone, professionalism, and rapport building.",
        "Issue Identification": "Evaluate how effectively the agent identified the customer's issue. Consider listening, empathy, and clarity.",
        "Resolution Quality": "Evaluate how well the agent resolved the issue. Consider problem-solving, clarity, and helpfulness.",
        "Call Closure": "Evaluate how well the agent closed the call. Consider confirmation, politeness, and ensuring satisfaction."
    }

    # Convert transcript into formatted conversation
    document_text = "\n".join([f"{utt['speaker']}: {utt['transcript']}" for utt in normalized_diarization_results])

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
        "Do not add any extra data or extra line before and after the JSON object. Do not write anything like Note, Disclaimer, To be noted.\n"
        "Keep the brackets in order. DO not miss any syntax. You are returning a valid JSON object."
        "Only return the JSON object. Do not wrap the JSON object inside triple backtick"
    )

    eval_criteria = "\n".join([f"{param}: {desc}" for param, desc in parameter_prompts.items()])

    full_prompt = (
        f"Transcript:\n{document_text}\n\n"
        f"Evaluation Criteria:\n{eval_criteria}\n\n"
        f"Now return the JSON result."
    )

    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"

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
            response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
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


def generate_wordcloud(summary):
    wordcloud = WordCloud(width=800, height=400, background_color='white').generate(summary)
    buffered = BytesIO()
    wordcloud.to_image().save(buffered, format="PNG")
    base64_image = base64.b64encode(buffered.getvalue()).decode('utf-8')
    return base64_image

async def analyze_call_compliance(normalized_diarization_results, translation, chosen_llm_model_in_azure='LLAMA'):
    prompt = (
    "You are an AI Call Compliance Evaluator. The following conversation may be in Hindi, English, or Hinglish (a mix of both).\n\n"
    "Evaluate the agent's performance based on these 15 compliance questions:\n"
    "1. Did the agent greet the customer properly?\n"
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

    document_text = "\n".join([f"{utt['speaker']}: {utt['transcript']}" for utt in normalized_diarization_results])

    try:
        cleaned_text = re.sub(r'\W+', '', document_text)
        if len(cleaned_text) < 20:
            logging.warning("[Compliance] Transcript too short for language detection. Skipping translation.")
            detected_lang = 'en'  # Default to English
        else:
            detected_lang = detect(document_text)
        logging.info(f"[Compliance] Detected language: {detected_lang}")

        if detected_lang not in ['en', 'en-IN']:
            logging.info("[Compliance] Detected non-English language. using existing translation")
            document_text = translation

        else:
            logging.info("[Compliance] English detected. Proceeding without translation.")
    except Exception as e:
        logging.warning(f"[Compliance] Language detection failed: {e}. Proceeding without translation.")

    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"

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
        response = await client.post(LLAMA_API_URL, headers=headers, json=payload)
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


def transcribe_audio_file(audio_file_path, request, language="hi-IN"):

    global original_diarization_results, normalized_diarization_results
    chosen_llm_model_in_azure = request.POST.get('LLMEngine', 'LLAMA')
    logging.info(f"Transcription started with model {chosen_llm_model_in_azure} in {language}")

    utterances_text = []
    transcription_text = []
    total_speaking_time = {"time": 0}
    transcription_complete.clear()
    speaker_durations = {}

    speech_config = speechsdk.SpeechConfig(subscription=SPEECH_KEY, region=SERVICE_REGION)
    speech_config.speech_recognition_language = language

    speech_config.output_format = speechsdk.OutputFormat.Detailed
    speech_config.request_word_level_timestamps()
    audio_config = speechsdk.audio.AudioConfig(filename=audio_file_path)

    conversation_transcriber = speechsdk.transcription.ConversationTranscriber(
        speech_config=speech_config, audio_config=audio_config
    )

    conversation_transcriber.transcribed.connect(
        lambda evt: conversation_transcriber_transcribed_cb(
            evt, utterances_text, transcription_text, total_speaking_time
        )
    )
    conversation_transcriber.session_stopped.connect(conversation_transcriber_session_stopped_cb)
    conversation_transcriber.start_transcribing_async()
    transcription_complete.wait()

    original_diarization_results = utterances_text

    speaker_durations = defaultdict(float)
    total_duration = 0.0
    for utt in utterances_text:
        speaker_durations[utt['speaker']] += utt['duration']
        total_duration = max(total_duration, utt['end_time'])

    normalized_diarization_results = normalize_and_post_process(utterances_text, chosen_llm_model_in_azure)
    formatted_speaker_durations = {key: f"{value:.2f}" for key, value in speaker_durations.items()}

    return {
        "normalized_diarization_results": normalized_diarization_results,
        "original_diarization_results": utterances_text,
        "transcription_text": transcription_text,
        "total_duration": round(total_duration, 2),
        "total_speaking_time": round(sum(speaker_durations.values()), 2),
        "speaker_durations": formatted_speaker_durations,
        "chosen_llm_model": chosen_llm_model_in_azure
    }


async def process_azure_audio(data, request, audio_file_path, audio_name, process_start_time, selected_fields):
    model = data["chosen_llm_model"]
    normalized_diarization_results = data["normalized_diarization_results"]
    speaker_durations = data["speaker_durations"]

    # Type check to ensure normalized_diarization_results is a list
    if not isinstance(normalized_diarization_results, list):
        logging.error(f"normalized_diarization_results is not a list: {type(normalized_diarization_results)} - value: {normalized_diarization_results}")
        raise ValueError("Diarization normalization failed; expected a list of utterances.")

    translation = await translate_conversation(normalized_diarization_results, model)

    try:
        summary, sentiment_result, intent_result, emotions, quality_score, compliance_data = await asyncio.gather(
            generate_summary(translation, model),
            generate_sentiment(translation, model),
            generate_intent(translation, model),
            generate_emotions_for_speakers(normalized_diarization_results, model),
            calculate_quality_score(normalized_diarization_results, model),
            analyze_call_compliance(normalized_diarization_results, translation, model)
        )
    except Exception as e:
        import traceback
        logging.error(f"[LLM asyncio.gather] One or more tasks failed: {str(e)}\n{traceback.format_exc()}")
        return None  

    base64_image = generate_wordcloud(summary)
    total_duration = data["total_duration"]
    total_speaking_time = data["total_speaking_time"]
    silent_time = total_duration - total_speaking_time

    try:
        user_company = await sync_to_async(lambda: getattr(request.user.userprofile, 'company', None))()

        audio_obj = await sync_to_async(AudioAnalysis.objects.create)(
        audio_name=audio_name,
        json_data=json.dumps({
            "diarized_transcription": normalized_diarization_results,
            "summary": summary,
            "wordcloud_image": base64_image,
            "speaker_durations": speaker_durations,
            "total_call_time": total_duration,
            "total_speaking_time": total_speaking_time,
            "total_silent_time": silent_time,
            "sentiment": sentiment_result,
            "intent": intent_result,
            "emotions": emotions,
            "quality_score": quality_score,
            "call_compliance": compliance_data
        }),
        user=request.user,
        company=user_company
    )
    except Exception as e:
        print(f"DB error: {e}")
        raise

    await sync_to_async(InsightCompliance.objects.create)(
        audio_analysis=audio_obj,
        compliance_json=json.dumps({
            "call_compliance": compliance_data
        }),
        company=audio_obj.company
    )

    await sync_to_async(InsightSentiment.objects.create)(
        audio_analysis=audio_obj,
        sentiment=sentiment_result["one_word_sentiment"],
        company=audio_obj.company
    )

    # Excel result row
    excel_results.append({
        'File Name': audio_name,
        'Diarization Result': normalized_diarization_results,
        'Transcription': original_diarization_results,
        'Processing Time (seconds)': time.time() - process_start_time
    })

    # Save to Excel once all files processed
    if excel_results:
        logging.info("[Azure] Saving Excel from background")
        # selected_fields = request.POST.get('selectedFields', '').split(',') if request else []
        await sync_to_async(save_to_excel)(excel_results, request, selected_fields)

    return {
        "audio_obj_id": audio_obj.id,
        "summary": summary,
        "sentiment": sentiment_result,
        "intent": intent_result,
        "emotions": emotions,
        "quality_score": quality_score,
        "call_compliance": compliance_data
    }

# FastAPI endpoints
@app.post("/transcribe_AZURE/")
async def transcribe_audio(file: UploadFile = File(...)):
    try:
        file_location = f"temp_audio/{file.filename}"
        os.makedirs(os.path.dirname(file_location), exist_ok=True)
        with open(file_location, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        from types import SimpleNamespace
        request = SimpleNamespace(POST={'LLMEngine': 'LLAMA'})
        response = transcribe_audio_file(file_location, request)
        return JSONResponse(content=response)

    except Exception as e:
        logging.error(e)
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if os.path.exists(file_location):
            os.remove(file_location)

import threading, requests, shutil, logging, base64, re, json, httpx, asyncio, os, time, hashlib
from fastapi import FastAPI, File, UploadFile, HTTPException
from fastapi.responses import JSONResponse
from django.http import JsonResponse
import azure.cognitiveservices.speech as speechsdk
from io import BytesIO
from django.core.cache import cache
from wordcloud import WordCloud
from collections import defaultdict
from asgiref.sync import sync_to_async
from langdetect import detect
from ..utils import save_to_excel
from ..models import AudioAnalysis, InsightCompliance, InsightSentiment
from asgiref.sync import sync_to_async

# Setup logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# FastAPI app instance
app = FastAPI()

# Azure Speech Services credentials
SPEECH_KEY = "a0471d8aca38459b8dbb0662e3827c8d"
SERVICE_REGION = "centralindia"

# LLaMA API details
LLAMA_API_URL = "http://192.168.255.172:11434/api/chat"
LLAMA_HEADERS = {"Content-Type": "application/json"}

# Global variables
original_diarization_results = []
normalized_diarization_results = []
transcription_complete = threading.Event()

# Quality parameter weights
QUALITY_PARAMETERS = {
    "Call Opening": 20,
    "Issue Identification": 25,
    "Resolution Quality": 35,
    "Call Closure": 20
}

excel_results = []

# Helper function to parse response
def parse_response(result, prediction_type):
    if not result:
        return "unknown", "No data received"
    lines = result.split("\n", 1)
    one_word = lines[0].strip() if lines else "unknown"
    details = lines[1].strip() if len(lines) > 1 else "No detailed explanation provided"
    return one_word, details

# Helper functions for transcription and processing
def conversation_transcriber_transcribed_cb(evt, utterances_text, transcription_text, total_speaking_time):
    detailed_json = json.loads(evt.result.json)
    words = []  # Initialize outside to avoid NameError
    if detailed_json.get("NBest"):
        words = detailed_json["NBest"][0].get("words", [])
    if evt.result.reason == speechsdk.ResultReason.RecognizedSpeech:
        start_time = evt.result.offset / 10_000_000  # Convert to seconds
        duration = evt.result.duration / 10_000_000  # Convert to seconds
        end_time = start_time + duration

        # Use consistent speaker labels
        speaker_id = evt.result.speaker_id
        speaker_label = f"Speaker {speaker_id}"

        utterances_text.append({
            "speaker": speaker_label,
            "transcript": evt.result.text,
            "start_time": round(start_time, 2),
            "end_time": round(end_time, 2),
            "duration": round(duration, 2),
            "words": words
        })
        transcription_text.append(evt.result.text)
        total_speaking_time["time"] += duration

def conversation_transcriber_session_stopped_cb(evt):
    transcription_complete.set()

def normalize_and_post_process(diarization_result, chosen_llm_model_in_azure):
    global normalized_diarization_results
    if not diarization_result:
        return []  # Always return a list

    # Programmatically map unique speakers to sequential integers (0, 1, etc.)
    unique_speakers = sorted(set(utt['speaker'] for utt in diarization_result))
    speaker_map = {unique_speakers[i]: f"Speaker {i}" for i in range(len(unique_speakers))}

    # Update labels verbatim (no LLM, preserves transcript)
    normalized_parts = []
    for utt in diarization_result:
        new_speaker = speaker_map.get(utt['speaker'], "Speaker 0")  # Default to 0 if unknown
        normalized_parts.append({
            "speaker": new_speaker,
            "transcript": utt['transcript'],
            "start_time": utt['start_time'],
            "end_time": utt['end_time'],
            "duration": utt['duration'],
            "words": utt.get("words", [])
        })

    return normalized_parts

async def translate_conversation(normalized_diarization_results, chosen_llm_model_in_azure):
    cache_key = get_translation_cache_key(normalized_diarization_results)
    cached_translation = cache.get(cache_key)
    if cached_translation:
        logging.info(f"[Translation] Cache HIT for {cache_key}")
        return cached_translation
    
    prompt = (
    "You are an expert hindi to english language translator. Translate the following conversation in ENGLISH."
    )
    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"
    logging.info(f"translate_conversation is using {model}")

    diarization_text = "\n".join([f"{utt['speaker']}: {utt['transcript']}" for utt in normalized_diarization_results])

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
            response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
            logging.info(f"API response status: {response.status_code}")
            response.raise_for_status()
            translation = response.json().get("message", {}).get("content", "").strip()
            cache.set(cache_key, translation, timeout=3600)
            return translation
    except requests.exceptions.HTTPError as e:
        logging.error(f"HTTPError in translate_conversation: {str(e)}")
        logging.error(f"Response content: {e.response.text}")
        raise
    except requests.exceptions.RequestException as e:
        logging.error(f"Request error in translate_conversation: {str(e)}")
        raise

def get_translation_cache_key(normalized_diarization_results):
    text = json.dumps(normalized_diarization_results, sort_keys=True)
    hashed = hashlib.sha256(text.encode('utf-8')).hexdigest()
    print(f"translation key: {hashed}")

async def generate_summary(translation, chosen_llm_model_in_azure):
    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"
    logging.info(f"generate_summary is using {model}")

    payload = { 
        "model": model,
        "messages": [
            {"role": "system", "content": "You are an expert summarizer specialized in telephonic conversations."},
            {"role": "user", "content": f"Summarize the following conversation in ENGLISH only.:\n\n{translation}"}
        ],
        "stream": False
    }
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
        response.raise_for_status()
        return response.json().get("message", {}).get("content", "").strip()

async def generate_sentiment(summary, chosen_llm_model_in_azure):
    prompt = (
        "Classify the sentiment as 'POSITIVE', 'NEGATIVE' or 'NEUTRAL' with a brief explanation. DO NOT return responses in bullet points, headings, or bold text. Return the overall sentiment of the call. Always return both the required data.\n"
        "You have to always provide the explanation."
    )
    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"
    logging.info(f"generate_sentiment is using {model}")

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"{summary}"}
        ],
        "stream": False
    }
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
        response.raise_for_status()
        result = response.json().get("message", {}).get("content", "").strip()
        one_word_sentiment, sentiment_details = parse_response(result, "sentiment")
        valid_sentiments = {"POSITIVE", "NEGATIVE", "NEUTRAL"}
        if one_word_sentiment.upper() not in valid_sentiments:
            one_word_sentiment = "NEUTRAL"
        return {"one_word_sentiment": one_word_sentiment.upper(), "sentiment_details": sentiment_details}

async def generate_intent(summary, chosen_llm_model_in_azure):
    prompt = (
        "Analyze the primary intent of the conversation between a BPO customer-agent conversation, focusing on the customer's concerns, the agent's responses "
        "Analyze the primary intent of the conversation in one word for one word intent without bold text. Respond with a short phrase and brief explanation for intent details."
    )
    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"
    logging.info(f"generate_intent is using {model}")

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": summary}
        ],
        "stream": False
    }
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
        response.raise_for_status()
        result = response.json().get("message", {}).get("content", "").strip()
        one_word_intent, intent_details = parse_response(result, "intent")
        return {"one_word_intent": one_word_intent, "intent_details": intent_details}
    
async def generate_emotions_for_speakers(normalized_diarization_results, chosen_llm_model_in_azure):
    emotions = []

    # Concatenate utterances for each speaker
    speaker_utterances = defaultdict(str)
    for utterance in normalized_diarization_results:
        speaker = utterance['speaker']
        speaker_utterances[speaker] += utterance['transcript'] + " "

    # Build one prompt with ALL speakers together
    speakers_text = ""
    for speaker, combined_utterance in speaker_utterances.items():
        if combined_utterance.strip():
            speakers_text += f"{speaker}: {combined_utterance.strip()}\n"

    if not speakers_text.strip():
        logging.warning("[Emotion] No utterances found for any speaker, skipping.")
        return emotions

    prompt = (
        "You are an expert in emotion detection for customer service calls.\n"
        "Your task is to analyze each speaker's overall emotional tone across all their utterances.\n\n"
        "Return STRICTLY a JSON object where each key is the speaker name (e.g., 'Speaker 0'), and each value is another object:\n"
        "{\n"
        "  \"Speaker 0\": {\"emotion\": \"relief\", \"details\": \"The speaker is relieved...\"},\n"
        "  \"Speaker 1\": {\"emotion\": \"anger\", \"details\": \"The speaker expresses frustration...\"}\n"
        "}\n\n"
        "Rules:\n"
        "- Emotion must be ONE WORD in English (e.g., relief, anger, gratitude).\n"
        "- Details must be a full English explanation.\n"
        "- Do NOT include extra text, backticks, markdown, or labels outside the JSON.\n\n"
        "Speakers and their utterances:\n"
        f"{speakers_text}\n"
    )

    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"
    logging.info(f"generate_emotions_for_speakers is using {model}")

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt}
        ],
        "stream": False
    }

    try:
        async with httpx.AsyncClient(timeout=120) as client:
            response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
            response.raise_for_status()
            content = response.json().get("message", {}).get("content", "").strip()
            logging.info(f"[Emotion] Raw content: {content}")

            parsed = json.loads(content)
            logging.info(f"[Emotion] Parsed response: {parsed}")

            for speaker, details in parsed.items():
                emotion = details.get("emotion", "unknown")
                explanation = details.get("details", "No explanation provided!")
                emotions.append({
                    "speaker": speaker,
                    "emotions": emotion,
                    "emotion_details": explanation
                })

    except Exception as e:
        logging.error(f"[Emotion] Emotion prediction failed: {e}")
        for speaker in speaker_utterances:
            emotions.append({
                "speaker": speaker,
                "emotions": "unknown",
                "emotion_details": f"Prediction failed: {str(e)}"
            })

    return emotions


async def calculate_quality_score(normalized_diarization_results, chosen_llm_model_in_azure='LLAMA'):
    parameter_prompts = {
        "Call Opening": "Evaluate how well the agent greeted and introduced themselves. Consider tone, professionalism, and rapport building.",
        "Issue Identification": "Evaluate how effectively the agent identified the customer's issue. Consider listening, empathy, and clarity.",
        "Resolution Quality": "Evaluate how well the agent resolved the issue. Consider problem-solving, clarity, and helpfulness.",
        "Call Closure": "Evaluate how well the agent closed the call. Consider confirmation, politeness, and ensuring satisfaction."
    }

    # Convert transcript into formatted conversation
    document_text = "\n".join([f"{utt['speaker']}: {utt['transcript']}" for utt in normalized_diarization_results])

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
        "Do not add any extra data or extra line before and after the JSON object. Do not write anything like Note, Disclaimer, To be noted.\n"
        "Keep the brackets in order. DO not miss any syntax. You are returning a valid JSON object."
        "Only return the JSON object. Do not wrap the JSON object inside triple backtick"
    )

    eval_criteria = "\n".join([f"{param}: {desc}" for param, desc in parameter_prompts.items()])

    full_prompt = (
        f"Transcript:\n{document_text}\n\n"
        f"Evaluation Criteria:\n{eval_criteria}\n\n"
        f"Now return the JSON result."
    )

    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"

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
            response = await client.post(LLAMA_API_URL, headers=LLAMA_HEADERS, json=payload)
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


def generate_wordcloud(summary):
    wordcloud = WordCloud(width=800, height=400, background_color='white').generate(summary)
    buffered = BytesIO()
    wordcloud.to_image().save(buffered, format="PNG")
    base64_image = base64.b64encode(buffered.getvalue()).decode('utf-8')
    return base64_image

async def analyze_call_compliance(normalized_diarization_results, translation, chosen_llm_model_in_azure='LLAMA'):
    prompt = (
    "You are an AI Call Compliance Evaluator. The following conversation may be in Hindi, English, or Hinglish (a mix of both).\n\n"
    "Evaluate the agent's performance based on these 15 compliance questions:\n"
    "1. Did the agent greet the customer properly?\n"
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

    document_text = "\n".join([f"{utt['speaker']}: {utt['transcript']}" for utt in normalized_diarization_results])

    try:
        cleaned_text = re.sub(r'\W+', '', document_text)
        if len(cleaned_text) < 20:
            logging.warning("[Compliance] Transcript too short for language detection. Skipping translation.")
            detected_lang = 'en'  # Default to English
        else:
            detected_lang = detect(document_text)
        logging.info(f"[Compliance] Detected language: {detected_lang}")

        if detected_lang not in ['en', 'en-IN']:
            logging.info("[Compliance] Detected non-English language. using existing translation")
            document_text = translation

        else:
            logging.info("[Compliance] English detected. Proceeding without translation.")
    except Exception as e:
        logging.warning(f"[Compliance] Language detection failed: {e}. Proceeding without translation.")

    model = "llama3.2" if chosen_llm_model_in_azure == "LLAMA" else "Qwen-7B"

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
        response = await client.post(LLAMA_API_URL, headers=headers, json=payload)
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


def transcribe_audio_file(audio_file_path, request, language="hi-IN"):

    global original_diarization_results, normalized_diarization_results
    chosen_llm_model_in_azure = request.POST.get('LLMEngine', 'LLAMA')
    logging.info(f"Transcription started with model {chosen_llm_model_in_azure} in {language}")

    utterances_text = []
    transcription_text = []
    total_speaking_time = {"time": 0}
    transcription_complete.clear()
    speaker_durations = {}

    speech_config = speechsdk.SpeechConfig(subscription=SPEECH_KEY, region=SERVICE_REGION)
    speech_config.speech_recognition_language = language

    speech_config.output_format = speechsdk.OutputFormat.Detailed
    speech_config.request_word_level_timestamps()
    audio_config = speechsdk.audio.AudioConfig(filename=audio_file_path)

    conversation_transcriber = speechsdk.transcription.ConversationTranscriber(
        speech_config=speech_config, audio_config=audio_config
    )

    conversation_transcriber.transcribed.connect(
        lambda evt: conversation_transcriber_transcribed_cb(
            evt, utterances_text, transcription_text, total_speaking_time
        )
    )
    conversation_transcriber.session_stopped.connect(conversation_transcriber_session_stopped_cb)
    conversation_transcriber.start_transcribing_async()
    transcription_complete.wait()

    original_diarization_results = utterances_text

    speaker_durations = defaultdict(float)
    total_duration = 0.0
    for utt in utterances_text:
        speaker_durations[utt['speaker']] += utt['duration']
        total_duration = max(total_duration, utt['end_time'])

    normalized_diarization_results = normalize_and_post_process(utterances_text, chosen_llm_model_in_azure)
    formatted_speaker_durations = {key: f"{value:.2f}" for key, value in speaker_durations.items()}

    return {
        "normalized_diarization_results": normalized_diarization_results,
        "original_diarization_results": utterances_text,
        "transcription_text": transcription_text,
        "total_duration": round(total_duration, 2),
        "total_speaking_time": round(sum(speaker_durations.values()), 2),
        "speaker_durations": formatted_speaker_durations,
        "chosen_llm_model": chosen_llm_model_in_azure
    }


async def process_azure_audio(data, request, audio_file_path, audio_name, process_start_time, selected_fields):
    model = data["chosen_llm_model"]
    normalized_diarization_results = data["normalized_diarization_results"]
    speaker_durations = data["speaker_durations"]

    # Type check to ensure normalized_diarization_results is a list
    if not isinstance(normalized_diarization_results, list):
        logging.error(f"normalized_diarization_results is not a list: {type(normalized_diarization_results)} - value: {normalized_diarization_results}")
        raise ValueError("Diarization normalization failed; expected a list of utterances.")

    translation = await translate_conversation(normalized_diarization_results, model)

    try:
        summary, sentiment_result, intent_result, emotions, quality_score, compliance_data = await asyncio.gather(
            generate_summary(translation, model),
            generate_sentiment(translation, model),
            generate_intent(translation, model),
            generate_emotions_for_speakers(normalized_diarization_results, model),
            calculate_quality_score(normalized_diarization_results, model),
            analyze_call_compliance(normalized_diarization_results, translation, model)
        )
    except Exception as e:
        import traceback
        logging.error(f"[LLM asyncio.gather] One or more tasks failed: {str(e)}\n{traceback.format_exc()}")
        return None  

    base64_image = generate_wordcloud(summary)
    total_duration = data["total_duration"]
    total_speaking_time = data["total_speaking_time"]
    silent_time = total_duration - total_speaking_time

    try:
        user_company = await sync_to_async(lambda: getattr(request.user.userprofile, 'company', None))()

        audio_obj = await sync_to_async(AudioAnalysis.objects.create)(
        audio_name=audio_name,
        json_data=json.dumps({
            "diarized_transcription": normalized_diarization_results,
            "summary": summary,
            "wordcloud_image": base64_image,
            "speaker_durations": speaker_durations,
            "total_call_time": total_duration,
            "total_speaking_time": total_speaking_time,
            "total_silent_time": silent_time,
            "sentiment": sentiment_result,
            "intent": intent_result,
            "emotions": emotions,
            "quality_score": quality_score,
            "call_compliance": compliance_data
        }),
        user=request.user,
        company=user_company
    )
    except Exception as e:
        print(f"DB error: {e}")
        raise

    await sync_to_async(InsightCompliance.objects.create)(
        audio_analysis=audio_obj,
        compliance_json=json.dumps({
            "call_compliance": compliance_data
        }),
        company=audio_obj.company
    )

    await sync_to_async(InsightSentiment.objects.create)(
        audio_analysis=audio_obj,
        sentiment=sentiment_result["one_word_sentiment"],
        company=audio_obj.company
    )

    # Excel result row
    excel_results.append({
        'File Name': audio_name,
        'Diarization Result': normalized_diarization_results,
        'Transcription': original_diarization_results,
        'Processing Time (seconds)': time.time() - process_start_time
    })

    # Save to Excel once all files processed
    if excel_results:
        logging.info("[Azure] Saving Excel from background")
        # selected_fields = request.POST.get('selectedFields', '').split(',') if request else []
        await sync_to_async(save_to_excel)(excel_results, request, selected_fields)

    return {
        "audio_obj_id": audio_obj.id,
        "summary": summary,
        "sentiment": sentiment_result,
        "intent": intent_result,
        "emotions": emotions,
        "quality_score": quality_score,
        "call_compliance": compliance_data
    }

# FastAPI endpoints
@app.post("/transcribe_AZURE/")
async def transcribe_audio(file: UploadFile = File(...)):
    try:
        file_location = f"temp_audio/{file.filename}"
        os.makedirs(os.path.dirname(file_location), exist_ok=True)
        with open(file_location, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        from types import SimpleNamespace
        request = SimpleNamespace(POST={'LLMEngine': 'LLAMA'})
        response = transcribe_audio_file(file_location, request)
        return JSONResponse(content=response)

    except Exception as e:
        logging.error(e)
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if os.path.exists(file_location):
            os.remove(file_location)