import os
import json, random, smtplib, time, asyncio, logging, hashlib
from datetime import datetime, timedelta
from django.http import HttpResponse, JsonResponse
from django.core.files.storage import default_storage
from django.shortcuts import render, redirect
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib import messages
from django.db import transaction, IntegrityError
from django.contrib.auth.models import User
from django.core.files import File
from django.utils import timezone
from django.core.paginator import Paginator
from ..models import AudioAnalysis , UserProfile,Company
# from .deepSA import upload_audio
from ..forms import LoginForm, UserSignupForm
from ..models import UserProfile, Company, InsightCompliance, InsightSentiment
from .llama_call_score import transcribe_audio_file, process_azure_audio
# from .lll_views import save_to_excel
from ..tasks import process_audio_in_background, process_audio_in_background_azure
from celery.result import AsyncResult
import requests
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.hashers import check_password


logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

@login_required(login_url='custom_login')
def dashboard(request):
    print("Logged in user:", request.user.username)

    user_company = request.user.userprofile.company
    total_calls = AudioAnalysis.objects.filter(company=user_company).count()

    today = timezone.now().date()
    today_calls = AudioAnalysis.objects.filter(
        company=user_company,
        created_at__date=today
    ).count()

    audios_list = AudioAnalysis.objects.filter(company=user_company).order_by('-created_at')
    paginator = Paginator(audios_list, 5)  # Show 5 audios per page
    page_number = request.GET.get('page')
    audios = paginator.get_page(page_number)

    # Calculate Overall Compliance Rate (average across all InsightCompliance records)
    all_insight_compliances = InsightCompliance.objects.filter(company=user_company)
    overall_compliance_count = all_insight_compliances.count()
    overall_compliance_rate = 0.0
    if overall_compliance_count > 0:
        total_compliance = 0.0
        for ic in all_insight_compliances:
            if ic.compliance_json:
                compliance_data = json.loads(ic.compliance_json)
                total_compliance += float(compliance_data.get("compliance_percentage", 0.0))
        overall_compliance_rate = round(total_compliance / overall_compliance_count, 1)

    # Calculate Today's Compliance Rate and Violation Breakdown from compliance_json
    today_insight_compliances = InsightCompliance.objects.filter(
        company=user_company,
        created_at__date=today
    )
    compliance_count = today_insight_compliances.count()
    compliance_rate = 0.0
    violation_breakdown = {
        "Greeting and Introduction": 0.0,
        "Lack of Politeness": 0.0,
        "Improper Language": 0.0,
        "Other": 0.0
    }
    total_compliance_today = 0.0
    if compliance_count > 0:
        total_compliance = 0.0
        for ic in today_insight_compliances:
            if ic.compliance_json:
                compliance_data = json.loads(ic.compliance_json)
                total_compliance += float(compliance_data.get("compliance_percentage", 0.0))
                total_compliance_today = round((total_compliance / compliance_count), 1)
                breakdown = compliance_data.get("violation_breakdown", {})
                for category in violation_breakdown.keys():
                    violation_breakdown[category] += breakdown.get(category, 0.0)
        compliance_rate = round(total_compliance / compliance_count, 1)
        for category in violation_breakdown:
            violation_breakdown[category] = round(violation_breakdown[category] / compliance_count, 1) if compliance_count > 0 else 0.0

    # Replace spaces and special characters in violation_breakdown keys
    template_friendly_breakdown = {}
    for category, value in violation_breakdown.items():
        new_key = category.replace(' & ', '_').replace(' ', '_')
        template_friendly_breakdown[new_key] = value

    # Calculate Sentiment Distribution for today's calls
    today_insight_sentiments = InsightSentiment.objects.filter(
        company=user_company,
        created_at__date=today
    )
    sentiment_count = today_insight_sentiments.count()
    sentiment_distribution = {
        "POSITIVE": 0,
        "NEGATIVE": 0,
        "NEUTRAL": 0,
    }
    for sentiment in today_insight_sentiments:
        sentiment_key = sentiment.sentiment.upper()
        if sentiment_key in sentiment_distribution:
            sentiment_distribution[sentiment_key] += 1
    # Convert counts to percentages
    sentiment_distribution_percent = {
        key: round((value / sentiment_count) * 100, 1) if sentiment_count > 0 else 0.0
        for key, value in sentiment_distribution.items()
    }

    # Calculate average quality scores for the last 7 days
    last_7_days_scores = []
    last_7_days_dates = []
    for i in range(6, -1, -1):  # From 6 days ago to today
        date = today - timedelta(days=i)
        last_7_days_dates.append(date.strftime('%b %d'))  # Format: "May 20"
        audios_on_date = AudioAnalysis.objects.filter(
            company=user_company,
            created_at__date=date
        )
        scores = []
        for audio in audios_on_date:
            if audio.json_data:
                json_data = json.loads(audio.json_data)
                quality_score = json_data.get('quality_score', {}).get('total_score', 0.0)
                scores.append(float(quality_score))
        avg_score = round(sum(scores) / len(scores), 1) if scores else 0.0
        last_7_days_scores.append(avg_score)

        current_year = datetime.now().year
        next_year = current_year + 1

    context = {
        'audios': audios,
        'MEDIA_URL': settings.MEDIA_URL,
        'total_calls': total_calls,
        'today_calls': today_calls,
        'overall_compliance_rate': overall_compliance_rate,
        'compliance_count_today': total_compliance_today,
        'compliance_rate': compliance_rate,
        'violation_breakdown': template_friendly_breakdown,
        'sentiment_distribution': sentiment_distribution_percent,
        'last_7_days_dates': last_7_days_dates,
        'last_7_days_scores': last_7_days_scores,
        'current_year': current_year,
        'next_year': next_year,
    }

    return render(request, 'profile/dashboard.html', context)

@login_required(login_url='custom_login')
def index(request):
    audios = AudioAnalysis.objects.all().order_by('-created_at')
    current_year = datetime.now().year
    next_year = current_year + 1
    print("request.user", request)
    return render(request, 'profile/index.html', {
        'audios': audios,
        'current_year': current_year,
        'next_year': next_year,
        'MEDIA_URL': settings.MEDIA_URL
    })

def upload_file(request):
    current_year = datetime.now().year
    next_year = current_year + 1
    return render(request, 'profile/upload_file.html', {
        'current_year': current_year,
        'next_year': next_year
    })

def audio_analysis(request):
    if request.method == 'GET':
        try:
            audio_name = request.GET.get('audio_name')
            query = AudioAnalysis.objects.filter(audio_name=audio_name).values('json_data', 'aqm_data').last()

            if query:
                analysis_data = json.loads(query['json_data'])
                aqm_data = json.loads(query['aqm_data']) if query['aqm_data'] else request.session.get('aqm_data', {})
                # logging.info(f"Passing aqm_data for {audio_name}: {aqm_data}")
                response_data = {
                    "analysis_results": analysis_data,
                    "aqm_data": aqm_data
                }
                return JsonResponse(response_data)
            else:
                return HttpResponse("File is not found", status=404)
        except Exception as e:
            return JsonResponse({'error': str(e)}, status=500)
    return JsonResponse({'error': 'Method not allowed'}, status=405)

def get_audio_analysis_status(request, filename):
    try:
        obj = AudioAnalysis.objects.get(audio_name=filename)
        return JsonResponse({"status": obj.processing_status})
    except AudioAnalysis.DoesNotExist:
        return JsonResponse({"status": "not_found"})

@csrf_exempt
def storeUploadFile(request):
    if request.method == 'POST':
        try:
            start_time = time.time()
            request_id = request.POST.get('requestId')
            files = request.FILES.getlist('excelFile[]')
            chosen_llm_model = request.POST.get('LLMEngine', 'LLAMA')
            voice_to_text_engine = request.POST.get('voiceToTextEngine', 'Deepgram')
            selected_language = request.POST.get('selectedLanguage', 'English')
            
            selected_fields = request.POST.get('selectedFields', '')
            logging.info(f"Received selectedFields in storeUploadFile: {selected_fields}")
            if selected_fields:
                selected_fields = selected_fields.split(',')
            else:
                selected_fields = []
            logging.info(f"Parsed selected_fields: {selected_fields}")

            request.session['selected_fields'] = selected_fields  # Save to session
            request.session.modified = True

            if voice_to_text_engine == "Deepgram":
                if selected_language == "English":
                    model_name = "nova-3-general"
                    language_code = "en-IN"
                else:
                    model_name = "nova-2-general"
                    language_code = "hi-Latn"
            else:
                language_code = "en" if selected_language == "English" else "hi"

            audio_file_paths = []
            audio_objects = []  # Store (file_name, audio_obj) pairs
            excel_results = []  # For Excel generation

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

                # Process transcription based on engine
                data = {}
                if voice_to_text_engine == 'Deepgram':
                    # logging.info(f"Processing {new_file_name} with Deepgram")
                    with open(audio_file_path, 'rb') as f:
                        audio_data = f.read()
                    task = process_audio_in_background.delay([audio_data], language_code, [new_file_name], model_name, request.user.id, selected_fields)
                    print('just after task')
                    audio_objects.append((new_file_name, None))
                    return JsonResponse({
                        "message": "Upload started in background.",
                        "task_id": task.id
                    })
                elif voice_to_text_engine == 'Azure':
                    logging.info(f"Processing {new_file_name} with Azure")
                    logging.info(f"Audio file path: {audio_file_path}")

                    logging.info("Azure processing initiated")
                    task = process_audio_in_background_azure.delay(audio_file_path, new_file_name, request.user.id, start_time, selected_fields)
                    audio_objects.append((new_file_name, None))
                    return JsonResponse({
                        "message": "Upload started in background.",
                        "task_id": task.id
                    })
                else:
                    logging.error(f"Invalid voice_to_text_engine: {voice_to_text_engine}")
                    return JsonResponse({'error': 'Invalid voice_to_text_engine'}, status=400)


            aqm_data_dict = request.session.get('aqm_data', {})
            logging.info(f"AQM data retrieved: {aqm_data_dict}")
            
            request.session.modified = True
            logging.info(
                f"Session data: transcribed_excel={request.session.get('transcribed_excel')}, final_excel={request.session.get('final_excel')}, aqm_data keys={list(aqm_data_dict.keys())}"
            )

            request.session[f'transcribed_excel_{request_id}'] = request.session.get('transcribed_excel')
            request.session[f'final_excel_{request_id}'] = request.session.get('final_excel')
            file_processing_time = time.time() - start_time
            print(f"Processing time: {file_processing_time}")
            if audio_objects:
                last_file_name = audio_objects[-1][0]
                return JsonResponse({
                    "aud_name": last_file_name,
                    "final_excel": request.session.get('final_excel', ''),
                    "aqm_data": {},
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

def get_task_status(request, task_id):
    result = AsyncResult(task_id)
    response_data = {
        'task_id': task_id,
        'status': result.status
    }

    if result.status == 'SUCCESS':
        response_data['result'] = result.result
    elif result.status == 'FAILURE':
        response_data['error'] = str(result.result)

    return JsonResponse(response_data)

@csrf_exempt
def check_azure_task_status(request):
    task_id = request.GET.get('task_id')
    if not task_id:
        return JsonResponse({"status": "error", "message": "Missing task ID"}, status=400)

    result = AsyncResult(task_id)
    if result.ready():
        return JsonResponse({"status": "completed", "result": result.result})
    return JsonResponse({"status": "processing"})

def aqm(request):
    current_year = datetime.now().year
    next_year = current_year + 1
    return render(request, 'profile/upload-for-aqm.html', {
        'current_year': current_year,
        'next_year': next_year
    })

@csrf_exempt
def get_aqm_data(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            audio_name = data.get('audio_name')
            request_id = data.get('requestId', '')
            aqm_data_dict = request.session.get(f'aqm_data_{request_id}', request.session.get('aqm_data', {}))
            logging.info(f"Retrieved AQM data from session for request_id={request_id}: {aqm_data_dict}")
            if not aqm_data_dict:
                return JsonResponse({'error': 'No AQM data found in session'}, status=404)
            aqm_data = aqm_data_dict.get(audio_name)
            if not aqm_data:
                return JsonResponse({'error': f'No AQM data found for audio: {audio_name}'}, status=404)

            formatted_aqm_data = []
            for field, questions in aqm_data.items():
                if field not in ["File Name", "Transcription"]:
                    for question, answer in questions.items():
                        formatted_aqm_data.append({
                            "field": field,
                            "question": question,
                            "answer": answer
                        })

            return JsonResponse({'aqm_data': formatted_aqm_data})
        except Exception as e:
            logging.error(f"Error in get_aqm_data: {e}")
            return JsonResponse({'error': str(e)}, status=500)
    return JsonResponse({'error': 'Method not allowed'}, status=405)

# RELATED TO AUTHENTICATION PART
def is_admin(user):
    return user.is_authenticated and hasattr(user, 'is_admin') and user.is_admin


# Configure logging
logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler('debug.log'),
        logging.StreamHandler()
    ]
)

# Employee ID API URL
API_URL = "https://demo.cogentlab.com/tms/api/aqm-singup"

def send_otp(mobile_number: str, otp: str) -> int:
    message = (
        f"Your OTP is {otp}. Please do not share it with anyone. "
        "Thanks, Cogent E Services Pvt Ltd."
    )
    url = (
        "http://site.ping4sms.com/sendsms/"
        "?token=7d6a8fd620b4b19bad7adedd6b69dc6d"
        "&credit=2"
        "&sender=COGENT"
        f"&message={requests.utils.quote(message)}"
        f"&number={mobile_number}"
        "&templateid=1207162270187985439"
    )
    response = requests.post(url)

    if response.status_code == 200:
        print("OTP sent successfully.")
        print(response.json())
    else:
        print("Failed to send OTP:", response.text)
    return otp

def custom_signup(request):
    if request.user.is_authenticated:
        return redirect('dashboard')

    try:
        form = UserSignupForm(request.POST or None, request.FILES or None)
    except Exception as e:
        logging.error(f"Error initializing UserSignupForm: {str(e)}")
        messages.error(request, "An error occurred while loading the form. Please try again.")
        return render(request, 'profile/signup_new.html', {'form': UserSignupForm()})

    # Handle AJAX request for sending OTP
    if request.method == 'POST' and request.POST.get('action') == 'send_otp':
        employee_id = request.POST.get('employee_id', '').strip()
        logging.debug("Send OTP button clicked for employee_id: %s", employee_id)
        if not employee_id:
            logging.error("Employee ID is required")
            return JsonResponse({
                'success': False,
                'message': 'Employee ID is required'
            }, status=400)
        
        try:
            logging.debug("Sending request to API for employee_id: %s", employee_id)
            # Validate Employee ID from external API
            param = {"employeeID": employee_id}
            headers = {'Content-Type': 'application/json'}
            response = requests.post(API_URL, json=param, headers=headers, timeout=10)
            
            if response.status_code != 200:
                logging.error("API request failed with status code: %s", response.status_code)
                return JsonResponse({
                    'success': False,
                    'message': 'Failed to validate Employee ID. Please try again.'
                }, status=500)
            

            try:
                api_data = response.json()
            except ValueError:
                logging.error("Invalid JSON response from API: %s", response.text)
                return JsonResponse({
                    'success': False,
                    'message': 'Invalid response from server. Please try again.'
                }, status=500)

            logging.debug("API Response for Employee ID %s: %s", employee_id, api_data)
            data = api_data.get('data')
            if not data or not isinstance(data, list) or not data[0]:
                logging.error("Invalid or empty data in API response for Employee ID: %s", employee_id)
                return JsonResponse({
                    'success': False,
                    'message': 'Invalid Employee ID'
                }, status=400)

            api_emp_id = str(data[0].get('EmployeeID', '')).strip()
            logging.debug("API Employee ID: %s", api_emp_id)
            if not api_emp_id or api_emp_id == '0' or api_emp_id != employee_id:
                logging.error("Invalid Employee ID: %s", employee_id)
                return JsonResponse({
                    'success': False,
                    'message': 'Invalid Employee ID'
                }, status=400)

            # Check if user already exists
            api_email = str(data[0].get('ofc_emailid', '')).lower()
            logging.debug("API Email: %s", api_email)
            if api_email and User.objects.filter(email=api_email).exists():
                logging.error("Employee already registered: %s", api_email)
                return JsonResponse({
                    'success': False,
                    'message': 'This employee is already registered. Please login instead.'
                }, status=400)

            # Get mobile number
            mobile_number = str(data[0].get('mobile', '')).strip()

            print("mobile_number : ", mobile_number)
            logging.debug("Mobile number: %s", mobile_number)
            if not mobile_number or mobile_number == '0':
                logging.error("Mobile number not found for Employee ID: %s", employee_id)
                return JsonResponse({
                    'success': False,
                    'message': 'Mobile number not found for this Employee ID'
                }, status=400)
            

            

            # Generate and send OTP
            otp = str(random.randint(1000, 9999))
            print("otp built ", otp)
            otp_sent = send_otp(mobile_number, otp)
            print("otp_sent ", otp_sent)

            if not otp_sent:
                logging.error("Failed to send OTP to %s", mobile_number)
                return JsonResponse({
                    'success': False,
                    'message': 'Failed to send OTP. Please check the mobile number or try again later.'
                }, status=500)

            # Store OTP and related data in session
            request.session['signup_otp_data'] = {
                'employee_id': employee_id,
                'otp': otp,
                'otp_timestamp': datetime.now().timestamp(),
                'api_data': data[0],  # Store only the relevant data
                'mobile_number': mobile_number
            }
            request.session.modified = True
            print(request.session['signup_otp_data']['employee_id'])
            print(request.session['signup_otp_data']['mobile_number'])

            logging.debug("OTP for %s: %s sent to %s", employee_id, otp, mobile_number)

            # Mask mobile number for display
            masked_mobile = f"****{mobile_number[-4:]}" if len(mobile_number) > 4 else mobile_number

            return JsonResponse({
                'success': True,
                'message': f'OTP sent to {masked_mobile}'
            })

        except requests.RequestException as e:
            logging.error("Employee API error for ID %s: %s", employee_id, str(e))
            return JsonResponse({
                'success': False,
                'message': 'Failed to validate Employee ID. Please check and try again.'
            }, status=500)
        except Exception as e:
            logging.error("Unexpected error in send_otp for ID %s: %s", employee_id, str(e))
            return JsonResponse({
                'success': False,
                'message': 'An unexpected error occurred. Please try again.'
            }, status=500)

    # Handle form submission for signup
    if request.method == 'POST' and request.POST.get('action') == 'signup':
        
        if form.is_valid():
            otp = request.POST.get('otp')
            logging.debug("Received OTP: %s", otp)
            signup_otp_data = request.session.get('signup_otp_data')

            if not signup_otp_data:
                logging.error("No OTP data found in session")
                messages.error(request, 'Session expired. Please request a new OTP.')
                return render(request, 'profile/signup_new.html', {'form': form})

            # Verify OTP
            if signup_otp_data.get('otp') != otp:
                logging.error("Invalid OTP for Employee ID: %s", signup_otp_data.get('employee_id'))
                messages.error(request, 'Invalid OTP. Please try again.')
                return render(request, 'profile/signup_new.html', {'form': form})

            # Check OTP expiration (5 minutes)
            otp_timestamp = signup_otp_data.get('otp_timestamp')
            if datetime.now().timestamp() - otp_timestamp > 300:  # 5 minutes
                logging.error("OTP expired for Employee ID: %s", signup_otp_data.get('employee_id'))
                messages.error(request, 'OTP has expired. Please request a new OTP.')
                return render(request, 'profile/signup_new.html', {'form': form})

            try:
                # Create user
                api_data = signup_otp_data['api_data']
                print("api data is : ", api_data)
                user, created = User.objects.get_or_create(
                    email=api_data.get('ofc_emailid', '').lower(),
                            defaults={
                                "username": api_data.get('ofc_emailid', '').split('@')[0],
                                "first_name": api_data.get('FirstName', ''),
                                "last_name": api_data.get('LastName', '')
                            }
                )
                email=api_data.get('ofc_emailid', '').lower()
                print("email is :", email)

                if created:
                    # ✅ FIX: use form.cleaned_data instead of undefined variable "data"
                    user.set_password(form.cleaned_data['password1'])
                    user.save()

                

                profile, profile_created = UserProfile.objects.get_or_create(
                            user=user,
                             defaults={
                                "emp_id": request.session['signup_otp_data']['employee_id'],
                                "phone_number": request.session['signup_otp_data']['mobile_number'],
                                "email_verified": True,
                                "designation": api_data.get('Designation', ''),
                                "date_of_joining": api_data.get('DOJ', ''),
                                "client_name": api_data.get('client_name', ''),
                                "process": api_data.get('process', ''),
                                "sub_process": api_data.get('sub_process', ''),
                                "primary_language": api_data.get('primary_language', ''),
                                "secondary_language": api_data.get('secondary_language', '')
                                
                            }
                        )
                
                if not profile_created:
                    if not profile.email_verified:
                        profile.emp_id = request.session['signup_otp_data']['employee_id']
                        profile.phone_number = request.session['signup_otp_data']['mobile_number']
                        profile.designation = api_data.get('Designation', '')
                        profile.email_verified = True
                        profile.date_of_joining=api_data.get('DOJ', '')
                        profile.client_name=api_data.get('client_name', '')
                        profile.process=api_data.get('process', '')
                        profile.sub_process=api_data.get('sub_process', '')
                        profile.primary_language=api_data.get('primary_language', '')
                        profile.secondary_language=api_data.get('secondary_language', '')
                        profile.save()
                    else:
                        messages.info(request, "Account already verified. Please log in.")
                        return redirect('dashboard')

                # Clear session
                del request.session['signup_otp_data']
                request.session.modified = True
                
                # ✅ FIX: Log in the user automatically after successful signup
                user.backend = 'django.contrib.auth.backends.ModelBackend'
                login(request, user)
                messages.success(request, f"Welcome {user.first_name}! Your account has been created successfully.")
          
                return redirect('dashboard')

            except Exception as e:
                logging.error("Error creating user: %s", str(e))
                messages.error(request, 'Failed to create user. Please try again.')
                return render(request, 'profile/signup_new.html', {'form': form})

        else:
            logging.error("Form validation failed: %s", form.errors)
            messages.error(request, 'Please correct the errors in the form.')
            return render(request, 'profile/signup_new.html', {'form': form})

    # Handle GET request (render signup form)
    return render(request, 'profile/signup_new.html', {'form': form})

def custom_login(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    
    # Check if the request is AJAX
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    if request.method == 'POST':
        if is_ajax:
            try:
                data = json.loads(request.body)
                employee_id = data.get('employee_id', '').strip()
                password = data.get('password', '')

                # Detailed logging
                logging.info(f"AJAX login attempt - employee_id: '{employee_id}' (length: {len(employee_id)})")
                logging.info(f"Password provided: {bool(password)} -" + f"{password}")


                # Validate inputs
                if not employee_id or not password:
                    logging.warning("Empty fields detected")
                    return JsonResponse({
                        "success": False,
                        "message": "Please fill the details",
                        "errors": {
                            "employee_id": not employee_id,
                            "password": not password
                        }
                    })

                # Check if employee_id exists in UserProfile.emp_id
                try:
                    profile = UserProfile.objects.get(emp_id__iexact=employee_id)
                    user = profile.user
                    logging.info(f"User found for emp_id: {employee_id}, username: {user.username}")
                    print('user password:', user.password)
                    print('user_user:', user.username)
                    print("914")
                except UserProfile.DoesNotExist:
                    logging.error(f"No UserProfile found for emp_id: '{employee_id}'")
                    return JsonResponse({
                        "success": False,
                        "message": "Employee ID is incorrect",
                        "errors": {"employee_id": True}
                    })

                # Authenticate user
                authenticated_user = authenticate(request, username=employee_id, password=password)
                print('authenticate_user: ', authenticated_user)
                if authenticated_user is not None:
                    login(request, authenticated_user)
                    logging.info(f"Authentication successful for user: {user.username}")
                    return JsonResponse({"success": True, "redirect_url": "/"})
                else:
                    print('auth failed 930')
                    logging.warning(f"Authentication failed for user: {user.username}")
                    return JsonResponse({
                        "success": False,
                        "message": "Password is incorrect",
                        "errors": {"password": True}
                    })

            except json.JSONDecodeError as e:
                logging.error(f"JSONDecodeError: {str(e)}")
                return JsonResponse({"success": False, "message": "Invalid data format"})

        else:
            # Non-AJAX submission
            form = LoginForm(request.POST)
            if form.is_valid():
                employee_id = form.cleaned_data['employee_id']
                password = form.cleaned_data['password']
                logging.info(f"Non-AJAX login attempt - employee_id: '{employee_id}' (length: {len(employee_id)})")
                logging.info(f"Password provided: {bool(password)}")

                # Check if employee_id exists in UserProfile.emp_id
                try:
                    profile = UserProfile.objects.get(emp_id__iexact=employee_id)
                    user = profile.user
                    logging.info(f"User found for emp_id: {employee_id}, username: {user.username}")
                    print("user found 956")
                except UserProfile.DoesNotExist:
                    logging.error(f"No UserProfile found for emp_id: '{employee_id}'")
                    messages.error(request, "Employee ID is incorrect")
                    return render(request, 'profile/login.html', {'form': form})

                # Authenticate user
                authenticated_user = authenticate(request, username=user.username, password=password)
                if authenticated_user is not None:
                    login(request, authenticated_user)
                    logging.info(f"Authentication successful for user: {user.username}")
                    return redirect("dashboard")
                else:
                    print("auth failed 976")
                    logging.warning(f"Authentication failed for user: {user.username}")
                    messages.error(request, "Password is incorrect")
                    return render(request, 'profile/login.html', {'form': form})
            else:
                logging.warning(f"Form validation failed: {form.errors}")
                messages.error(request, "Please fill the details correctly")
                return render(request, 'profile/login.html', {'form': form})

    else:
        form = LoginForm()
    return render(request, 'profile/login.html', {'form': form})

def reset_password(request):
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            old_password = data.get("old_password")
            new_password = data.get("new_password")

            user = request.user  # currently logged-in user
            print("old: ", old_password)
            # 1️⃣ Check old password is correct
            if not check_password(old_password, user.password):
                print("Old password is incorrect")
                return JsonResponse({"success": False, "message": "Old password is incorrect."})

            print("going to set new pass")
            # 2️⃣ Set new password
            user.set_password(new_password)
            user.save()
            print("password")

            return JsonResponse({"success": True, "message": "Password updated successfully!"})

        except Exception as e:
            return JsonResponse({"success": False, "message": f"Error is: {str(e)}"})

    return JsonResponse({"success": False, "message": "Invalid request method."})


def custom_logout(request):
    logout(request)
    return redirect('custom_login')

@login_required()
def base_user(request):
    
    context = {
        'user': request.user,
    }
    print("request.user=", request.user)
    return render(request, 'profile/master.html', context)

def user_profile(request):
    return render(request, 'profile/user_profile.html')


def user2(request):
    return render(request, 'profile/user2.html')