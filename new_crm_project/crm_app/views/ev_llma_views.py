from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import render
import pandas as pd
import requests
import json
import os
from datetime import datetime
from django.conf import settings
import asyncio
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

INSTRUCTION_FILE = os.path.join(settings.MEDIA_ROOT, 'instructions.json')
METADATA_FILE = os.path.join(settings.MEDIA_ROOT, 'fields_metadata.json')

def get_instructions():
    static_instructions_template = """
    You are analyzing customer-agent conversations.

    For each question listed in the JSON structure above, provide an answer of 'Yes' or 'No', 'Agree' or 'Disagree', 'Positive' or 'Negative' based on the conversation .
    If you cannot determine the answer, classify the answer in only one word. Do not return anything outside the JSON format, and ensure all questions in the structure are answered.
    """

    try:
        dynamic_instructions = {}
        if os.path.exists(INSTRUCTION_FILE):
            with open(INSTRUCTION_FILE, 'r') as file:
                content = file.read().strip()
                if content:
                    dynamic_instructions = json.loads(content)  # Parse as string to avoid file pointer issues
                    logging.info(f"Successfully loaded dynamic instructions: ")
                else:
                    logging.warning(f"Instructions file '{INSTRUCTION_FILE}' is empty, using empty dict")
        else:
            logging.warning(f"Instructions file '{INSTRUCTION_FILE}' does not exist, using empty dict")

        fields_content = json.dumps(dynamic_instructions, indent=4)
        final_instruction = static_instructions_template + "\n\n" + fields_content
        return final_instruction

    except json.JSONDecodeError as e:
        logging.error(f"JSON Decode Error in get_instructions for file '{INSTRUCTION_FILE}': {e}. Preserving file contents and using empty dict as fallback.")
        # Do not overwrite the file; use empty dict as fallback
        fields_content = json.dumps({}, indent=4)
        return static_instructions_template + "\n\n" + fields_content
    except Exception as e:
        logging.error(f"Unexpected error in get_instructions for file '{INSTRUCTION_FILE}': {e}. Using empty dict as fallback.")
        return static_instructions_template + "\n\n{}"

def call_llama_api(conversation, final_instructions, model="llama3.2", api_url="http://192.168.255.172:11434/api/chat"):
    try:
        questions_json = json.dumps(final_instructions, indent=2)

        system_prompt = (
            "You are analyzing customer-agent conversations.\n"
            "You will receive a transcript and a JSON structure of fields mapped to their questions.\n"
            "For each question, respond with a one-word answer: 'Yes' or 'No', 'Agree' or 'Disagree', or 'Positive' or 'Negative'.\n"
            "Return a single JSON object where each field maps to an object of its questions and answers.\n"
            "Format strictly like this:\n"
            "{ \"Field Name\": { \"Question 1\": \"Answer\", \"Question 2\": \"Answer\" }, ... }\n"
            "Do not include anything before or after the JSON. Only return JSON.\n"
        )


        user_prompt = f"""Transcript:\n{conversation}\n\nQuestions JSON:\n{questions_json}"""

        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            "temperature": 0.2,
            "stream": False
        }

        response = requests.post(api_url, headers={"Content-Type": "application/json"}, json=payload, timeout=30)
        response.raise_for_status()

        content = response.json().get("message", {}).get("content", "").strip()

        # logging.info(f"[AQM] Full batched LLaMA response: {content}")

        parsed_response = json.loads(content)
        if isinstance(parsed_response, list):
            raise ValueError("Expected JSON object but got list. Check prompt or model output.")


        valid_response = ['yes', 'no', 'agree', 'disagree', 'positive', 'negative']
        for field, qas in parsed_response.items():
            for question, answer in qas.items():
                normalized = next((word.capitalize() for word in valid_response if word in answer.lower()), "No")
                parsed_response[field][question] = normalized
        return parsed_response
    
    except (requests.exceptions.RequestException, json.JSONDecodeError) as e:
        logging.error(f"LLaMA API error: {e}")
        return {}
    except Exception as e:
        logging.error(f"Unexpected error in call_llama_api: {e}")
        return {}



def call_qwen_api(conversation, api_url="http://192.168.255.172:11434/api/chat", model="Qwen-7B"):
    try:
        final_instruction = get_instructions()

        messages = [
            {"role": "system", "content": "You are a conversation analysis assistant."},
            {"role": "user", "content": f"Analyze this conversation:\n\n{conversation}\n\nInstructions:\n{final_instruction}"}
        ]

        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.8,
            "max_tokens": 300,
            "top_k": 20,
            "top_p": 0.9,
            "stream": False
        }
        headers = {"Content-Type": "application/json"}

        response = requests.post(api_url, headers=headers, json=payload, timeout=10)
        response.raise_for_status()
        response_data = response.json()
        content = response_data.get("message", {}).get("content", "")

        if not content:
            raise ValueError("No content returned from Qwen API.")

        parsed_content = json.loads(content.replace("\\", ""))
        return parsed_content

    except Exception as e:
        raise Exception(f"Qwen API error: {e}")

@csrf_exempt
def process_excel(file_path, request=None, selected_fields=None):
    try:
        chosen_llm_model = getattr(request, 'POST', {}).get('LLMEngine', 'LLAMA') if request else 'LLAMA'

        # Log the incoming request data for debugging
        if request:
            logging.info(f"Request POST data: {request.POST}")

        logging.info(f"Received selected_fields: {selected_fields}")

        # Extract selected_fields from request if not explicitly passed
        if not selected_fields and request:
            selected_fields = request.POST.getlist('selected_fields', [])
            logging.info(f"Extracted selected_fields from request: {selected_fields}")

        file = file_path if file_path else request.FILES.get('voiceFile[]') if request else None
        if not file or not file.endswith('.xlsx'):
            return JsonResponse({"error": "Valid .xlsx file is required"}, status=400)

        input_df = pd.read_excel(file)
        required_columns = ["File Name", "Transcription"]
        if not all(col in input_df.columns for col in required_columns):
            return JsonResponse({"error": f"Missing columns: {required_columns}"}, status=400)

        # Load instructions
        if os.path.exists(INSTRUCTION_FILE):
            with open(INSTRUCTION_FILE, "r") as f:
                all_instructions = json.load(f)
        else:
            return JsonResponse({"error": "Instructions file missing."}, status=400)

        final_instructions = {
            field: all_instructions[field]
            for field in selected_fields
            if field in all_instructions
        }

        output_data = []
        for _, row in input_df.iterrows():
            file_name = row["File Name"]
            transcription = row["Transcription"]

            try:
                if chosen_llm_model == "Qwen":
                    llama_response = call_qwen_api(transcription)
                else:
                    if isinstance(transcription, dict):
                        transcription = transcription.get('text', '')
                    llama_response = call_llama_api(transcription, final_instructions)

                row_data = {
                    "File Name": file_name,
                    "Transcription": transcription
                }

                for field, answers in llama_response.items():
                    row_data[field] = json.dumps(answers)

                output_data.append(row_data)

            except Exception as e:
                logging.error(f"Error in file {file_name}: {e}")
                fallback_data = {
                    "File Name": file_name,
                    "Transcription": transcription,
                    **{
                        field: json.dumps({question: "No" for question in questions})
                        for field, questions in final_instructions.items()
                    }
                }
                output_data.append(fallback_data)

        # Save output Excel
        output_df = pd.DataFrame(output_data)
        out_name = f"processed_output_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        out_dir = os.path.join(settings.MEDIA_ROOT, 'excel_files', 'questionnaires')
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, out_name)
        output_df.to_excel(out_path, index=False)

        aqm_data = {
            row["File Name"]: {
                k: json.loads(v) if k not in ["File Name", "Transcription"] else v
                for k, v in row.items()
            } for row in output_data
        }

        # ✅ Safely set session data
        if request and hasattr(request, 'session'):
            request.session['final_excel'] = out_name
            request.session['aqm_data'] = aqm_data
            request.session.modified = True
            request_id = request.POST.get('requestId', '')
            if request_id:
                request.session[f'aqm_data_{request_id}'] = request.session['aqm_data']
            print("request session modified")

        elif request:
            request.final_excel = out_name
            request.aqm_data_dict = aqm_data

    except Exception as e:
        logging.error(f"process_excel failed: {e}", exc_info=True)
        return {"error": str(e)}

def root(request):
    return render(request, 'profile/error.html', {"error": "Welcome to the Excel Processing API! Upload an Excel file to process conversations."})

def download(request):
    current_year = datetime.now().year
    next_year = current_year + 1
    return render(request, 'profile/download_files.html', {'current_year': current_year, 'next_year': next_year})

def instructionsView(request):
    current_year = datetime.now().year
    next_year = current_year + 1
    return render(request, 'profile/instructions.html', {'current_year': current_year, 'next_year': next_year})

@csrf_exempt
def save_instructions(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body.decode('utf-8'))
            with open(INSTRUCTION_FILE, 'w') as file:
                json.dump(data, file, indent=4)
            return JsonResponse({"status": 200, "message": "Instructions saved successfully"})
        except json.JSONDecodeError as e:
            logging.error(f"JSON Decode Error in save_instructions: {e}")
            return JsonResponse({"error": f"Invalid JSON format: {str(e)}"}, status=400)
        except Exception as e:
            logging.error(f"Unexpected Error in save_instructions: {e}")
            return JsonResponse({"error": str(e)}, status=500)
    return JsonResponse({"error": "Method not allowed"}, status=405)

@csrf_exempt
def load_instructions(request):
    try:
        if os.path.exists(INSTRUCTION_FILE):
            with open(INSTRUCTION_FILE, 'r') as file:
                content = file.read().strip()
                if content:
                    data = json.loads(content)
                    logging.info(f"Loaded instructions: {data}")
                    return JsonResponse(data)
                else:
                    logging.info("Instructions file is empty")
                    return JsonResponse({})
        else:
            logging.info("Instructions file does not exist")
            return JsonResponse({})
    except json.JSONDecodeError as e:
        logging.error(f"JSON Decode Error in load_instructions: {e}")
        return JsonResponse({}, status=200)  # Return empty JSON instead of error
    except Exception as e:
        logging.error(f"Unexpected Error in load_instructions: {e}")
        return JsonResponse({"error": str(e)}, status=500)

@csrf_exempt
def save_metadata(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body.decode('utf-8'))
            with open(METADATA_FILE, 'w') as file:
                json.dump(data, file, indent=4)
            return JsonResponse({"status": 200, "message": "Metadata saved successfully"})
        except json.JSONDecodeError as e:
            logging.error(f"JSON Decode Error in save_metadata: {e}")
            return JsonResponse({"error": f"Invalid JSON format: {str(e)}"}, status=400)
        except Exception as e:
            logging.error(f"Unexpected Error in save_metadata: {e}")
            return JsonResponse({"error": str(e)}, status=500)
    return JsonResponse({"error": "Method not allowed"}, status=405)

@csrf_exempt
def load_metadata(request):
    try:
        if os.path.exists(METADATA_FILE):
            with open(METADATA_FILE, 'r') as file:
                content = file.read().strip()
                if content:
                    data = json.loads(content)
                    # logging.info(f"Loaded metadata: {data}")
                    return JsonResponse(data)
                else:
                    logging.info("Metadata file is empty")
                    return JsonResponse({"fields": []})
        else:
            logging.info("Metadata file does not exist")
            return JsonResponse({"fields": []})
    except json.JSONDecodeError as e:
        logging.error(f"JSON Decode Error in load_metadata: {e}")
        return JsonResponse({"fields": []}, status=200)  # Return empty array instead of error
    except Exception as e:
        logging.error(f"Unexpected Error in load_metadata: {e}")
        return JsonResponse({"error": str(e)}, status=500)